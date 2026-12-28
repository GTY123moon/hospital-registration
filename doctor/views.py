"""医生端视图：工作台、接诊详情与复核结论、个人中心。

登录口径：独立会话槽位 staff_doctor_id，未登录一律跳 accounts:staff_login(role='doctor')；
关键动作统一通过 core.log_service.write_log 写入 operation_log；
复核结论与参考意见全部由医生本人出具并留痕，不自动生成、不调用 AI 代写。

模块划分（各功能单独成函数，公共取数走 _build_rows）：
    workbench           医生工作台：本人待接诊与最近已就诊
    appointment_detail  接诊详情：患者档案 + 预问诊摘要 + 本人复核表单
    appointment_review  复核结论提交：已采纳 / 已修正 / 已否决
    profile             个人出诊资料维护
"""

from datetime import date, timedelta
from functools import wraps

from django.contrib import messages
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, Q, Sum
from django.shortcuts import get_object_or_404, redirect, render, reverse
from django.utils import timezone

from core.log_service import write_log
from core.models import (
    Appointment, Doctor, Patient, PreAssessment, ScheduleSlot, SysUser
)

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
RISK_BADGE = {'高危': 'badge-red', '中低危': 'badge-blue'}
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


# ---------------------------------------------------------------------
# 列表页公共：分类、筛选、分页
# ---------------------------------------------------------------------
PATIENT_TABS = [
    ('today', '今日预约'),
    ('later', '后续预约'),
    ('done', '已就诊'),
    ('canceled', '已取消'),
    ('noshow', '已爽约'),
    ('all', '全部记录'),
]
REVIEW_TABS = [
    ('pending', '待复核'),
    ('已采纳', '已采纳'),
    ('已修正', '已修正'),
    ('已否决', '已否决'),
    ('all', '全部'),
]
SCHEDULE_RANGES = [('7', '未来 7 天'), ('14', '未来 14 天'), ('30', '未来 30 天')]
PAGE_SIZE = 10


def _page_prefix(get_params):
    """生成分页链接前缀，保留除 page 外的全部筛选条件。"""
    params = get_params.copy()
    params.pop('page', None)
    encoded = params.urlencode()
    return ('?' + encoded + '&') if encoded else '?'


def _period_filter(period):
    """时段筛选：兼容历史「上午/下午」枚举与新的具体时段（如 08:00-08:30）。"""
    if period == 'am':
        return Q(period='上午') | Q(period__regex=r'^(0[89]|1[01]):')
    if period == 'pm':
        return Q(period='下午') | Q(period__regex=r'^(1[2-7]):')
    return Q()


def _parse_date(value):
    value = (value or '').strip()
    if not value:
        return None
    try:
        y, m, d = [int(x) for x in value.split('-')]
        return date(y, m, d)
    except (ValueError, TypeError):
        return None


def _patient_base_qs(doctor):
    return Appointment.objects.filter(
        doctor_id=doctor.doctor_id
    ).select_related('dept')


def _apply_patient_filters(qs, get_params, today):
    """按分类 tab + 搜索/日期/时段/预问诊/状态筛选预约集。"""
    tab = get_params.get('tab', 'today')
    if tab not in dict(PATIENT_TABS):
        tab = 'today'

    explicit_status = get_params.get('status', '').strip()
    if explicit_status in APPT_STATUS_BADGE:
        qs = qs.filter(status=explicit_status)
    elif tab == 'today':
        qs = qs.filter(status__in=PENDING_STATUS, visit_date=today)
    elif tab == 'later':
        qs = qs.filter(status__in=PENDING_STATUS, visit_date__gt=today)
    elif tab == 'done':
        qs = qs.filter(status='已就诊')
    elif tab == 'canceled':
        qs = qs.filter(status='已取消')
    elif tab == 'noshow':
        qs = qs.filter(status='爽约')

    keyword = get_params.get('q', '').strip()
    if keyword:
        patient_ids = list(
            SysUser.objects.filter(name__icontains=keyword)
            .values_list('user_id', flat=True)
        )
        qs = qs.filter(patient_id__in=patient_ids)

    visit_date = _parse_date(get_params.get('date'))
    if visit_date:
        qs = qs.filter(visit_date=visit_date)

    qs = qs.filter(_period_filter(get_params.get('period', '').strip()))

    pre_filter = get_params.get('pre', '').strip()
    if pre_filter == 'none':
        qs = qs.filter(preassessment__isnull=True)
    elif pre_filter == 'pending':
        qs = qs.filter(preassessment__isnull=False).filter(
            Q(preassessment__review_result__isnull=True)
            | Q(preassessment__review_result='')
        )
    elif pre_filter == 'reviewed':
        qs = qs.filter(preassessment__review_result__in=REVIEW_CHOICES)

    return qs, tab


def _tab_counts(doctor, today):
    """预约患者各分类数量（按医生全量统计，不随筛选条件变化）。"""
    base = _patient_base_qs(doctor)
    return {
        'today': base.filter(status__in=PENDING_STATUS, visit_date=today).count(),
        'later': base.filter(status__in=PENDING_STATUS, visit_date__gt=today).count(),
        'done': base.filter(status='已就诊').count(),
        'canceled': base.filter(status='已取消').count(),
        'noshow': base.filter(status='爽约').count(),
        'all': base.count(),
    }


# ---------------------------------------------------------------------
# 工作台（只放摘要、今日任务与近期排班，不堆全部业务数据）
# ---------------------------------------------------------------------
@doctor_required
def workbench(request):
    doctor = _current_doctor(request)
    if not doctor:
        return redirect('accounts:staff_login', role='doctor')

    today = timezone.localdate()
    active_base = _patient_base_qs(doctor).exclude(status__in=('已取消', '爽约'))
    pending_appts = list(
        active_base.filter(status__in=PENDING_STATUS)
        .order_by('visit_date', 'period', 'queue_no')
    )

    rows = _build_rows(pending_appts, today)
    today_rows = [r for r in rows if r['is_today']]
    later_rows = [r for r in rows if not r['is_today']]

    review_todos = [r for r in rows if r['has_pre'] and not r['review_result']][:5]
    risk_todos = [r for r in rows if r['risk_level'] == '高危'][:5]

    recent_schedule = _schedule_rows(doctor.doctor_id, today, days=14, limit=3)

    context = {
        'nav': 'workbench',
        'active_menu': 'workbench',
        'doctor': _doctor_brief(doctor),
        'today_rows': today_rows,
        'later_count': len(later_rows),
        'review_todos': review_todos,
        'risk_todos': risk_todos,
        'recent_schedule': recent_schedule,
        'stats': {
            'today_pending': len(today_rows),
            'later_count': len(later_rows),
            'unreviewed': len([r for r in rows if r['has_pre'] and not r['review_result']]),
            'high_risk': len([r for r in rows if r['risk_level'] == '高危']),
        },
    }
    return render(request, 'doctor/workbench.html', context)


# ---------------------------------------------------------------------
# 预约患者（分类标签 + 筛选 + 分页表格）
# ---------------------------------------------------------------------
@doctor_required
def patients(request):
    doctor = _current_doctor(request)
    if not doctor:
        return redirect('accounts:staff_login', role='doctor')

    today = timezone.localdate()
    qs, tab = _apply_patient_filters(_patient_base_qs(doctor), request.GET, today)

    if tab in ('today', 'later') and not request.GET.get('status'):
        qs = qs.order_by('visit_date', 'period', 'queue_no')
    else:
        qs = qs.order_by('-visit_date', '-appointment_id')

    page_obj = Paginator(qs, PAGE_SIZE).get_page(request.GET.get('page'))
    rows = _build_rows(list(page_obj.object_list), today)
    counts = _tab_counts(doctor, today)

    context = {
        'nav': 'patients',
        'active_menu': 'patients',
        'doctor': _doctor_brief(doctor),
        'rows': rows,
        'page_obj': page_obj,
        'tab': tab,
        'tabs': [(key, label, counts[key]) for key, label in PATIENT_TABS],
        'counts': counts,
        'prefix': _page_prefix(request.GET),
        'status_choices': [('', '全部状态')] + list(APPT_STATUS_BADGE.items()),
        'period_choices': [('', '全部时段'), ('am', '上午'), ('pm', '下午')],
        'pre_choices': [('', '预问诊不限'), ('none', '未提交'),
                        ('pending', '待复核'), ('reviewed', '已复核')],
        'filters': request.GET,
    }
    return render(request, 'doctor/patients.html', context)


# ---------------------------------------------------------------------
# 预问诊复核列表
# ---------------------------------------------------------------------
@doctor_required
def review_list(request):
    doctor = _current_doctor(request)
    if not doctor:
        return redirect('accounts:staff_login', role='doctor')

    today = timezone.localdate()
    tab = request.GET.get('tab', 'pending')
    if tab not in dict(REVIEW_TABS):
        tab = 'pending'

    qs = Appointment.objects.filter(
        doctor_id=doctor.doctor_id,
        preassessment__isnull=False,
    ).select_related('dept', 'preassessment')

    if tab == 'pending':
        qs = qs.filter(
            Q(preassessment__review_result__isnull=True)
            | Q(preassessment__review_result='')
        )
    elif tab in REVIEW_CHOICES:
        qs = qs.filter(preassessment__review_result=tab)

    keyword = request.GET.get('q', '').strip()
    if keyword:
        patient_ids = list(
            SysUser.objects.filter(name__icontains=keyword)
            .values_list('user_id', flat=True)
        )
        qs = qs.filter(patient_id__in=patient_ids)

    qs = qs.order_by('-preassessment__created_at')
    page_obj = Paginator(qs, PAGE_SIZE).get_page(request.GET.get('page'))
    appts = list(page_obj.object_list)
    rows = _build_rows(appts, today)

    pre_map = {
        p.appointment_id: p
        for p in PreAssessment.objects.filter(
            appointment_id__in=[r['id'] for r in rows]
        )
    }
    for row in rows:
        pre = pre_map.get(row['id'])
        row['submitted_at'] = _fmt_time(pre.created_at) if pre else ''
        summary = (pre.ai_summary if pre else '') or ''
        row['ai_summary_short'] = summary[:60]

    base = Appointment.objects.filter(
        doctor_id=doctor.doctor_id, preassessment__isnull=False)
    counts = {
        'pending': base.filter(
            Q(preassessment__review_result__isnull=True)
            | Q(preassessment__review_result='')
        ).count(),
        '已采纳': base.filter(preassessment__review_result='已采纳').count(),
        '已修正': base.filter(preassessment__review_result='已修正').count(),
        '已否决': base.filter(preassessment__review_result='已否决').count(),
        'all': base.count(),
    }

    context = {
        'nav': 'reviews',
        'active_menu': 'reviews',
        'doctor': _doctor_brief(doctor),
        'rows': rows,
        'page_obj': page_obj,
        'tab': tab,
        'tabs': [(key, label, counts[key]) for key, label in REVIEW_TABS],
        'counts': counts,
        'prefix': _page_prefix(request.GET),
        'keyword': keyword,
    }
    return render(request, 'doctor/reviews.html', context)


# ---------------------------------------------------------------------
# 我的排班（只读：排班由管理员维护）
# ---------------------------------------------------------------------
@doctor_required
def schedule(request):
    doctor = _current_doctor(request)
    if not doctor:
        return redirect('accounts:staff_login', role='doctor')

    today = timezone.localdate()
    start = _parse_date(request.GET.get('start_date')) or today
    end = _parse_date(request.GET.get('end_date'))
    if end is None:
        days = request.GET.get('range', '30')
        days = int(days) if days in ('7', '14', '30') else 30
        end = start + timedelta(days=days - 1)
    if end < start:
        end = start

    period = request.GET.get('period', '').strip()
    state = request.GET.get('state', '').strip()

    slots_qs = ScheduleSlot.objects.filter(
        doctor_id=doctor.doctor_id,
        work_date__gte=start,
        work_date__lte=end,
    )

    agg = slots_qs.aggregate(
        slot_count=Count('slot_id'),
        total_quota=Sum('total_quota'),
        booked=Sum('booked_qty'),
        remaining=Sum('remaining_quota'),
    )

    filtered = slots_qs.filter(_period_filter(period))
    if state == 'available':
        filtered = filtered.filter(status=1, remaining_quota__gt=0)
    elif state == 'full':
        filtered = filtered.filter(status=1, remaining_quota__lte=0)
    elif state == 'stopped':
        # status=1 为可约/开放，其余（0 等）视为停诊；Django 无 __ne 查找
        filtered = filtered.exclude(status=1)

    filtered = filtered.order_by('work_date', 'period')

    rows = []
    for slot in filtered:
        if slot.status != 1:
            state_text, badge = '停诊', SLOT_STATE_BADGE['停诊']
        elif slot.remaining_quota <= 0:
            state_text, badge = '已约满', SLOT_STATE_BADGE['已约满']
        else:
            state_text, badge = '可预约', SLOT_STATE_BADGE['可预约']
        rows.append({
            'slot_id': slot.slot_id,
            'work_date': slot.work_date,
            'date_text': '%d月%d日' % (slot.work_date.month, slot.work_date.day),
            'weekday': WEEKDAY_CN[slot.work_date.weekday()],
            'period': slot.period,
            'reg_type': slot.reg_type,
            'total': slot.total_quota,
            'booked': slot.booked_qty,
            'remaining': slot.remaining_quota,
            'fee': slot.fee,
            'state': state_text,
            'state_badge': badge,
            'is_today': slot.work_date == today,
        })

    context = {
        'nav': 'schedule',
        'active_menu': 'schedule',
        'doctor': _doctor_brief(doctor),
        'rows': rows,
        'start_date': start.strftime('%Y-%m-%d'),
        'end_date': end.strftime('%Y-%m-%d'),
        'range_value': request.GET.get('range', '30'),
        'custom_range': bool(request.GET.get('start_date') or request.GET.get('end_date')),
        'period_value': period,
        'state_value': state,
        'ranges': SCHEDULE_RANGES,
        'period_choices': [('', '全部时段'), ('am', '上午'), ('pm', '下午')],
        'state_choices': [('', '全部状态'), ('available', '可预约'),
                          ('full', '已约满'), ('stopped', '停诊')],
        'stats': {
            'slot_count': agg['slot_count'] or 0,
            'total_quota': agg['total_quota'] or 0,
            'booked': agg['booked'] or 0,
            'remaining': agg['remaining'] or 0,
        },
    }
    return render(request, 'doctor/schedule.html', context)


# ---------------------------------------------------------------------
# 接诊详情
# ---------------------------------------------------------------------
@doctor_required
def appointment_detail(request, appointment_id):
    """接诊详情：患者档案 + 预问诊结构化病史 + 本人复核表单。

    只有本医生的预约单可看；复核结论与参考意见全部由医生本人填写。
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

    next_url = request.GET.get('next', '').strip()
    if not (next_url.startswith('/doctor/') and '//' not in next_url):
        next_url = reverse('doctor:patients')
    active_menu = 'reviews' if request.GET.get('from') == 'reviews' else 'patients'

    context = {
        'nav': active_menu,
        'active_menu': active_menu,
        'next_url': next_url,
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
    """提交本人复核结论：已采纳 / 已修正 / 已否决，并写操作日志。

    结论与参考意见都由医生本人填写，不调用 AI；已修正、已否决必须填参考意见，
    保证留痕可回溯；重复提交覆盖上一次结论。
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
        messages.error(request, '选择「已修正」或「已否决」时必须填写参考意见，便于留痕。')
        return redirect(detail_url)
    if len(comment) > 1000:
        messages.error(request, '参考意见不要超过 1000 字。')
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
