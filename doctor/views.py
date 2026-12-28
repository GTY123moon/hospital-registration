"""医生端视图：工作台、接诊详情与 AI 摘要复核、个人中心。

登录口径：独立会话槽位 staff_doctor_id，未登录一律跳 accounts:staff_login(role='doctor')；
关键动作统一通过 core.log_service.write_log 写入 operation_log；
AI 只产出复核建议，最终结论由医生本人选择并留痕，AI 结果不自动落库为结论。

模块划分（各功能单独成函数，公共取数走 _build_rows / _patient_info / _record_text）：
    workbench           医生工作台：本人待接诊与最近已就诊
    appointment_detail  接诊详情：患者档案 + 预问诊摘要 + AI 建议
    appointment_review  复核结论提交：已采纳 / 已修正 / 已否决
    profile             个人出诊资料维护
"""

from datetime import timedelta
from functools import wraps

from django.contrib import messages
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render, reverse
from django.utils import timezone

from core.ai_config import health as ai_health
from core.ai_provider import is_configured as ai_is_configured
from core.ai_provider import provider_label
from core.log_service import write_log
from core.models import (
    Appointment, Doctor, Patient, PreAssessment, ScheduleSlot, SysUser
)

from . import ai_client

DOCTOR_STATUS_TEXT = {0: '离线', 1: '在线', 2: '忙碌'}
DOCTOR_STATUS_BADGE = {0: 'badge-gray', 1: 'badge-green', 2: 'badge-orange'}

# 预约状态口径：预约、已取号、已就诊、已取消、爽约
PENDING_STATUS = ('预约', '已取号')
APPT_STATUS_BADGE = {
    '预约': 'badge-blue',
    '已取号': 'badge-orange',
    '已就诊': 'badge-green',
    '已取消': 'badge-gray',
    '爽约': 'badge-red',
}
RISK_BADGE = {'高危': 'badge-red', '中低危': 'badge-gray'}
REVIEW_CHOICES = ('已采纳', '已修正', '已否决')

# 复核状态展示口径：已提交的三种结论统一加「已提交·」前缀，
# 和「待复核」（有预问诊但没结论）、「无预问诊」（患者没提交）区分开。
REVIEW_SHORT = {'已采纳': '采纳', '已修正': '修正', '已否决': '否决'}
REVIEW_STATE_BADGE = {'已采纳': 'badge-green', '已修正': 'badge-orange', '已否决': 'badge-red'}

# 出诊安排：星期中文名与号源状态展示
WEEKDAY_CN = ('周一', '周二', '周三', '周四', '周五', '周六', '周日')
SLOT_STATE_BADGE = {'可预约': 'badge-green', '已约满': 'badge-orange', '停诊': 'badge-gray'}


# ---------------------------------------------------------------------
# 会话与守卫
# ---------------------------------------------------------------------
def _doctor_session_id(request):
    """取医生登录槽位：优先 staff_doctor_id，兼容旧共享 staff_id/role_type 会话。"""
    sid = request.session.get('staff_doctor_id')
    if sid is None and request.session.get('role_type') == 2:
        sid = request.session.get('staff_id')
    return sid if isinstance(sid, int) else None


def doctor_required(view_func):
    """医生身份守卫：未登录或非医生角色跳统一职工登录页。"""
    @wraps(view_func)
    def wrapper(request, *args, **kwargs):
        if _doctor_session_id(request) is None:
            return redirect('accounts:staff_login', role='doctor')
        return view_func(request, *args, **kwargs)
    return wrapper


def _current_doctor(request):
    """取当前登录医生档案；档案不存在视为未登录。"""
    staff_id = _doctor_session_id(request)
    if staff_id is None:
        return None
    try:
        return Doctor.objects.get(doctor_id=staff_id)
    except Doctor.DoesNotExist:
        return None


# ---------------------------------------------------------------------
# 公共取数与格式化
# ---------------------------------------------------------------------
def _fmt_time(dt):
    if not dt:
        return ''
    if timezone.is_aware(dt):
        dt = timezone.localtime(dt)
    return dt.strftime('%Y-%m-%d %H:%M')


def _user_name(user_id):
    if not user_id:
        return '待分配'
    user = SysUser.objects.filter(user_id=user_id).first()
    return user.name if user else '待分配'


def _doctor_brief(doctor):
    """模板用的医生摘要（姓名、职称、擅长、在岗状态）。"""
    work_status = getattr(doctor, 'work_status', 0)
    return {
        'name': _user_name(doctor.doctor_id),
        'title': doctor.title or '医师',
        'skill': doctor.skill or '',
        'work_status': work_status,
        'status_text': DOCTOR_STATUS_TEXT.get(work_status, '离线'),
        'status_badge': DOCTOR_STATUS_BADGE.get(work_status, 'badge-gray'),
        'online': work_status in (1, 2),
    }


def _build_rows(appts, today):
    """把预约单批量组装成模板可直接渲染的行。

    姓名、患者档案、预问诊各批量查一次，避免逐条查询造成 N+1。
    """
    appts = list(appts)
    if not appts:
        return []

    pids = {a.patient_id for a in appts}
    names = {u.user_id: u.name for u in SysUser.objects.filter(user_id__in=pids)}
    patients = {p.patient_id: p for p in Patient.objects.filter(patient_id__in=pids)}
    pres = {p.appointment_id: p for p in
            PreAssessment.objects.filter(appointment_id__in=[a.appointment_id for a in appts])}

    rows = []
    for appt in appts:
        pat = patients.get(appt.patient_id)
        pre = pres.get(appt.appointment_id)
        gender_age = ''
        if pat:
            bits = [pat.gender or '', f'{pat.age} 岁' if pat.age is not None else '']
            gender_age = ' · '.join([b for b in bits if b])

        # 复核状态：已提交（采纳/修正/否决）与待复核、无预问诊三种情形分开展示
        review_result = (pre.review_result if pre else None) or None
        if review_result:
            review_state = '已提交·' + REVIEW_SHORT.get(review_result, review_result)
            review_state_badge = REVIEW_STATE_BADGE.get(review_result, 'badge-green')
        elif pre:
            review_state = '待复核'
            review_state_badge = 'badge-blue'
        else:
            review_state = '无预问诊'
            review_state_badge = 'badge-gray'

        rows.append({
            'id': appt.appointment_id,
            'order_no': appt.order_no,
            'name': names.get(appt.patient_id, '未知患者'),
            'gender_age': gender_age,
            'visit_date': appt.visit_date,
            'period': appt.period,
            'reg_type': appt.reg_type,
            'queue_no': appt.queue_no,
            'fee': appt.fee,
            'status': appt.status,
            'status_badge': APPT_STATUS_BADGE.get(appt.status, 'badge-gray'),
            'chief': (pre.chief_complaint if pre else '') or '',
            'risk_level': pre.risk_level if pre else '',
            'risk_badge': RISK_BADGE.get(pre.risk_level, 'badge-gray') if pre else '',
            'review_result': review_result,
            'review_state': review_state,
            'review_state_badge': review_state_badge,
            'has_pre': pre is not None,
            'is_today': appt.visit_date == today,
        })
    return rows


def _schedule_rows(doctor_id, today, days=30, limit=20):
    """本人未来出诊安排：按日期与时段排序，停诊与约满也列出，便于提前处理。

    只取今天及以后、指定天数内的号源；条数做上限，避免排班很多时页面过长。
    """
    slots = ScheduleSlot.objects.filter(
        doctor_id=doctor_id,
        work_date__gte=today,
        work_date__lte=today + timedelta(days=days),
    ).order_by('work_date', 'period')[:limit]

    rows = []
    for slot in slots:
        if slot.status != 1:
            state, badge = '停诊', SLOT_STATE_BADGE['停诊']
        elif slot.remaining_quota <= 0:
            state, badge = '已约满', SLOT_STATE_BADGE['已约满']
        else:
            state, badge = '可预约', SLOT_STATE_BADGE['可预约']
        rows.append({
            'slot_id': slot.slot_id,
            'work_date': slot.work_date,
            'date_text': '%d 月 %d 日' % (slot.work_date.month, slot.work_date.day),
            'weekday': WEEKDAY_CN[slot.work_date.weekday()],
            'period': slot.period,
            'reg_type': slot.reg_type,
            'total': slot.total_quota,
            'booked': slot.booked_qty,
            'remaining': slot.remaining_quota,
            'fee': slot.fee,
            'state': state,
            'state_badge': badge,
            'is_today': slot.work_date == today,
        })
    return rows


def _patient_info(user, pat):
    """给 AI 的患者信息串（不含身份证等敏感字段）。"""
    bits = [user.name if user else '未知患者']
    if pat:
        if pat.gender:
            bits.append(pat.gender)
        if pat.age is not None:
            bits.append(f'{pat.age} 岁')
        bits.append(f'过敏史：{pat.allergy or "否认"}')
        bits.append(f'既往史：{pat.medical_history or "无特殊"}')
    return '，'.join(bits)


def _record_text(pre):
    """给 AI 的主诉与采集内容串。"""
    return '主诉：%s\n现病史：%s\n过敏史：%s\n既往史：%s' % (
        pre.chief_complaint or '—', pre.present_illness or '—',
        pre.allergy_history or '—', pre.past_history or '—')


# ---------------------------------------------------------------------
# 工作台
# ---------------------------------------------------------------------
@doctor_required
def workbench(request):
    """医生工作台：本人待接诊（今日 + 后续）与最近已就诊。

    只显示本医生的预约单；已取消、爽约不进列表，避免干扰接诊队列。
    """
    doctor = _current_doctor(request)
    if not doctor:
        return redirect('accounts:staff_login', role='doctor')

    today = timezone.localdate()
    base = (Appointment.objects.filter(doctor_id=doctor.doctor_id)
            .exclude(status__in=('已取消', '爽约')))
    pending = list(base.filter(status__in=PENDING_STATUS)
                   .order_by('visit_date', 'period', 'queue_no'))
    done = list(base.filter(status='已就诊').order_by('-visit_date', 'period')[:8])

    rows = _build_rows(pending + done, today)
    today_rows = [r for r in rows if r['status'] in PENDING_STATUS and r['is_today']]
    later_rows = [r for r in rows if r['status'] in PENDING_STATUS and not r['is_today']]
    done_rows = [r for r in rows if r['status'] == '已就诊']
    waiting = today_rows + later_rows

    # 本人出诊安排：未来 30 天内的号源时段，含停诊与约满，便于提前发现排班问题
    schedule_rows = _schedule_rows(doctor.doctor_id, today)
    schedule_stats = {
        'slots': len(schedule_rows),
        'today_slots': len([s for s in schedule_rows if s['is_today']]),
        'remaining': sum(s['remaining'] for s in schedule_rows if s['state'] != '停诊'),
    }

    ai_info = ai_health()
    context = {
        'nav': 'workbench',
        'doctor': _doctor_brief(doctor),
        'today_rows': today_rows,
        'later_rows': later_rows,
        'done_rows': done_rows,
        'schedule_rows': schedule_rows,
        'schedule_stats': schedule_stats,
        'stats': {
            'today_pending': len(today_rows),
            'all_pending': len(waiting),
            'high_risk': len([r for r in waiting if r['risk_level'] == '高危']),
            'unreviewed': len([r for r in waiting if r['has_pre'] and not r['review_result']]),
        },
        'ai_ready': ai_info['configured'],
        'ai_label': '%s · %s' % (ai_info['provider'], ai_info['model'] or '模型未指定'),
    }
    return render(request, 'doctor/workbench.html', context)


# ---------------------------------------------------------------------
# 接诊详情
# ---------------------------------------------------------------------
@doctor_required
def appointment_detail(request, appointment_id):
    """接诊详情：患者档案 + 预问诊结构化病史 + AI 复核建议。

    只有本医生的预约单可看；带 ?ai=1 时按需调 AI，未配 Key 或失败只提示不报错。
    """
    doctor = _current_doctor(request)
    if not doctor:
        return redirect('accounts:staff_login', role='doctor')

    appt = get_object_or_404(
        Appointment.objects.select_related('dept'),
        appointment_id=appointment_id, doctor_id=doctor.doctor_id)
    pre = PreAssessment.objects.filter(appointment_id=appt.appointment_id).first()
    pat = Patient.objects.filter(patient_id=appt.patient_id).first()
    user = SysUser.objects.filter(user_id=appt.patient_id).first()

    ai_suggest = None
    ai_note = ''
    if request.GET.get('ai') == '1':
        if not pre:
            ai_note = '该预约没有预问诊记录，没有可交给 AI 复核的内容。'
        elif not ai_is_configured():
            info = ai_health()
            ai_note = ('本机未配置 AI Key（%s · %s），已降级为人工判断，'
                       '摘要与风险分级仍按已有记录展示。'
                       % (info['provider'], info['model'] or '模型未指定'))
        else:
            ai_suggest = ai_client.review_suggestion(
                patient_info=_patient_info(user, pat),
                record_content=_record_text(pre),
                ai_summary=pre.ai_summary or '',
                risk_level=pre.risk_level or '中低危',
                matched_keyword=pre.matched_dept or '',
            )
            if ai_suggest:
                write_log(doctor.doctor_id, '医生', '请求AI复核建议',
                          target_type='pre_assessment', target_id=pre.pre_id)
            else:
                ai_note = 'AI 调用超时或返回异常，请人工判断。'

    context = {
        'nav': 'workbench',
        'doctor': _doctor_brief(doctor),
        'appt': appt,
        'appt_badge': APPT_STATUS_BADGE.get(appt.status, 'badge-gray'),
        'dept_name': appt.dept.dept_name if appt.dept_id else '—',
        'patient': pat,
        'patient_name': user.name if user else '未知患者',
        'pre': pre,
        'pre_time': _fmt_time(pre.created_at) if pre else '',
        'risk_badge': RISK_BADGE.get(pre.risk_level, 'badge-gray') if pre else '',
        'review_choices': REVIEW_CHOICES,
        'ai_suggest': ai_suggest,
        'ai_note': ai_note,
        'ai_ready': ai_is_configured(),
        'ai_provider': provider_label(),
        # 提交成功后由详情页弹「已提交」弹窗，关闭即回工作台；结论与意见一并带入弹窗
        'saved': request.GET.get('saved') == '1',
        'saved_result': (pre.review_result or '') if request.GET.get('saved') == '1' else '',
        'saved_result_badge': REVIEW_STATE_BADGE.get(
            (pre.review_result or '') if request.GET.get('saved') == '1' else '', 'badge-green'),
        'saved_comment': (pre.review_comment or '') if request.GET.get('saved') == '1' else '',
    }
    return render(request, 'doctor/appointment_detail.html', context)


# ---------------------------------------------------------------------
# 复核结论提交
# ---------------------------------------------------------------------
@doctor_required
def appointment_review(request, appointment_id):
    """提交 AI 摘要复核结论：已采纳 / 已修正 / 已否决，并写操作日志。

    已修正、已否决必须填复核意见，保证留痕可回溯；重复提交覆盖上一次结论。
    """
    doctor = _current_doctor(request)
    if not doctor:
        return redirect('accounts:staff_login', role='doctor')

    appt = get_object_or_404(
        Appointment, appointment_id=appointment_id, doctor_id=doctor.doctor_id)
    detail_url = reverse('doctor:appointment_detail', args=[appt.appointment_id])

    if request.method != 'POST':
        return redirect(detail_url)

    pre = PreAssessment.objects.filter(appointment_id=appt.appointment_id).first()
    if not pre:
        messages.error(request, '该预约没有预问诊记录，无法复核。')
        return redirect(detail_url)

    result = request.POST.get('review_result', '').strip()
    comment = request.POST.get('review_comment', '').strip()

    if result not in REVIEW_CHOICES:
        messages.error(request, '请选择复核结论：已采纳 / 已修正 / 已否决。')
        return redirect(detail_url)
    if result in ('已修正', '已否决') and not comment:
        messages.error(request, '选择「已修正」或「已否决」时必须填写复核意见，便于留痕。')
        return redirect(detail_url)
    if len(comment) > 1000:
        messages.error(request, '复核意见不要超过 1000 字。')
        return redirect(detail_url)

    with transaction.atomic():
        pre.review_result = result
        pre.review_comment = comment or None
        pre.save(update_fields=['review_result', 'review_comment'])
    write_log(doctor.doctor_id, '医生', '复核AI摘要',
              target_type='pre_assessment', target_id=pre.pre_id)

    # 成功后不再用顶栏 messages 提示（会和内联横幅重复），改为详情页弹窗：关闭即回工作台
    return redirect(detail_url + '?saved=1')


# ---------------------------------------------------------------------
# 个人出诊资料
# ---------------------------------------------------------------------
@doctor_required
def profile(request):
    """医生个人中心：维护姓名、性别、职称、擅长方向（科室由管理员维护）。"""
    doctor = _current_doctor(request)
    if not doctor:
        return redirect('accounts:staff_login', role='doctor')
    user = SysUser.objects.filter(user_id=doctor.doctor_id).first()

    dept_name = doctor.dept.dept_name if doctor.dept_id else '—'
    expert_text = '专家' if doctor.is_expert == 1 else '普通'

    if request.method == 'POST':
        name = request.POST.get('name', '').strip()
        phone = request.POST.get('phone', '').strip()
        gender = request.POST.get('gender', '').strip() or None
        title = request.POST.get('title', '').strip() or None
        skill = request.POST.get('skill', '').strip() or None

        errors = []
        if not name:
            errors.append('姓名不能为空')
        if not phone or len(phone) != 8:
            errors.append('请输入 8 位手机号')
        elif SysUser.objects.filter(phone=phone).exclude(user_id=doctor.doctor_id).exists():
            errors.append('该手机号已被其他账号使用')
        if gender and gender not in ('男', '女', '其他'):
            gender = None

        if errors:
            return render(request, 'doctor/profile.html', {
                'nav': 'profile',
                'form': request.POST, 'errors': errors,
                'doctor': {'name': name, 'title': title or '',
                           'skill': skill or '', 'gender': gender or ''},
                'dept_name': dept_name,
                'expert_text': expert_text,
            })

        with transaction.atomic():
            if user:
                user.name = name
                user.phone = phone
                user.save(update_fields=['name', 'phone'])
            Doctor.objects.filter(doctor_id=doctor.doctor_id).update(
                gender=gender, title=title, skill=skill)
        write_log(doctor.doctor_id, '医生', '修改个人资料',
                  target_type='doctor', target_id=doctor.doctor_id)
        return redirect(reverse('doctor:profile') + '?saved=1')

    form = {
        'name': user.name if user else '',
        'phone': user.phone if user else '',
        'gender': doctor.gender or '',
        'title': doctor.title or '',
        'skill': doctor.skill or '',
    }
    return render(request, 'doctor/profile.html', {
        'nav': 'profile',
        'form': form,
        'doctor': {'name': form['name'], 'title': form['title'], 'skill': form['skill']},
        'dept_name': dept_name,
        'expert_text': expert_text,
        'saved': request.GET.get('saved') == '1',
    })
