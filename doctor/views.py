"""医生端视图：工作台、接诊详情与接诊意见、个人中心。

登录口径：独立会话槽位 staff_doctor_id，未登录一律跳 accounts:staff_login(role='doctor')；
关键动作统一通过 core.log_service.write_log 写入 operation_log；
接诊意见由医生本人根据实际情况独立填写并留痕，不要求对 AI 摘要做采纳/修正/否决评价。

模块划分（各功能单独成函数，公共取数走 _build_rows）：
    workbench           医生工作台：本人待接诊与最近已就诊
    appointment_detail  接诊详情：患者档案 + 可读化预问诊资料 + 接诊意见表单
    appointment_review  保存接诊意见（复用 review_comment 字段，不改预约就诊状态）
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
from core.pre_assessment_format import (
    display_pre_assessment, has_doctor_comment,
)
from core.account_security import validate_account
from core.account_service import change_own_password, AccountError
from core.schedule_utils import is_visit_ended

DOCTOR_STATUS_TEXT = {0: '离线', 1: '在线', 2: '忙碌'}
DOCTOR_STATUS_BADGE = {0: 'badge-gray', 1: 'badge-green', 2: 'badge-orange'}

# 预约状态口径：预约、已取号、已就诊、已取消、爽约
PENDING_STATUS = ('预约', '已取号')
# 旧口径允许“预约/已取号”直接完成；最终版要求先扫码取号，因此：
# 已就诊仅允许「已取号」，爽约仅允许仍为「预约」且时段确实结束。
VISIT_MARKABLE_STATUS = PENDING_STATUS
DONE_ALLOWED_STATUS = ('已取号',)
NOSHOW_ALLOWED_STATUS = ('预约',)
APPT_STATUS_BADGE = {
    '预约': 'badge-blue',
    '已取号': 'badge-orange',
    '已就诊': 'badge-green',
    '已取消': 'badge-gray',
    '爽约': 'badge-red',
}
RISK_BADGE = {'高危': 'badge-red', '中低危': 'badge-blue'}

# 接诊意见页签：待填写 / 已填写 / 全部。
# 旧版“已采纳/已修正/已否决”仅作为 review_result 历史库内值保留，不再作为操作或筛选项。
OPINION_TABS = [
    ('pending', '待填写意见'),
    ('filled', '已填写意见'),
    ('all', '全部记录'),
]

# 出诊安排：星期中文名与号源状态展示
WEEKDAY_CN = ('周一', '周二', '周三', '周四', '周五', '周六', '周日')
SLOT_STATE_BADGE = {'可预约': 'badge-green', '已约满': 'badge-orange', '停诊': 'badge-gray'}

# 注册审核口径：只有「已通过」的医生才可被排班、才可接诊
AUDIT_PENDING = '待审核'
AUDIT_PASSED = '已通过'
AUDIT_REJECTED = '已驳回'
AUDIT_BADGE = {'待审核': 'badge-orange', '已通过': 'badge-green', '已驳回': 'badge-red'}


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
# 注册审核（自助注册的医生在管理员审核通过前不能接诊、不能被排班）
# ---------------------------------------------------------------------
def _audit_state(doctor):
    """取医生注册审核状态；历史数据没有该列值时按「已通过」处理。"""
    return getattr(doctor, 'audit_status', AUDIT_PASSED) or AUDIT_PASSED


def _audit_brief(doctor):
    """模板用的审核摘要：状态、徽章、驳回理由、是否已通过。"""
    state = _audit_state(doctor)
    return {
        'state': state,
        'badge': AUDIT_BADGE.get(state, 'badge-gray'),
        'note': getattr(doctor, 'audit_note', '') or '',
        'passed': state == AUDIT_PASSED,
        'pending': state == AUDIT_PENDING,
        'rejected': state == AUDIT_REJECTED,
    }


def audit_approved_required(view_func):
    """审核守卫：待审核/已驳回的医生只能停在审核状态页，进不了接诊业务。"""
    @wraps(view_func)
    def wrapper(request, *args, **kwargs):
        doctor = _current_doctor(request)
        if doctor and _audit_state(doctor) != AUDIT_PASSED:
            brief = _audit_brief(doctor)
            messages.warning(
                request,
                '账号%s，管理员审核通过后才能排班与接诊。' % brief['state'])
            return redirect('doctor:dashboard')
        return view_func(request, *args, **kwargs)
    return wrapper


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

        # 接诊意见状态：以医生是否填写意见文本为准；旧 review_result 仅留库，不再驱动页面分类
        comment = (pre.review_comment or '').strip() if pre else ''
        if comment:
            review_state = '已填写意见'
            review_state_badge = 'badge-green'
        elif pre:
            review_state = '待填写意见'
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
            'status_text': {
                '预约': '待取号',
                '已取号': '待接诊',
                '已就诊': '已完成',
            }.get(appt.status, appt.status),
            'waiting_reception': appt.status == '已取号',
            'status_badge': APPT_STATUS_BADGE.get(appt.status, 'badge-gray'),
            'chief': (pre.chief_complaint if pre else '') or '',
            'risk_level': pre.risk_level if pre else '',
            'risk_badge': RISK_BADGE.get(pre.risk_level, 'badge-gray') if pre else '',
            'opinion_saved': bool(comment),
            'review_comment': comment,
            'review_state': review_state,
            'review_state_badge': review_state_badge,
            'has_pre': pre is not None,
            'is_today': appt.visit_date == today,
            'can_mark_done': appt.status in DONE_ALLOWED_STATUS,
            # 未取号且就诊时段结束后才允许爽约；已取号患者不能直接判爽约。
            'can_mark_noshow': (
                appt.status in NOSHOW_ALLOWED_STATUS
                and is_visit_ended(appt.visit_date, appt.period)
            ),
            'is_overdue': (
                appt.status in PENDING_STATUS
                and is_visit_ended(appt.visit_date, appt.period)
            ),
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
REVIEW_TABS = OPINION_TABS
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
    elif pre_filter in ('pending', 'filled', 'reviewed'):
        # 新口径按“是否填写接诊意见文本”过滤；reviewed 为旧链接参数，等价于已填写。
        commented = (
            Q(preassessment__review_comment__isnull=False)
            & ~Q(preassessment__review_comment='')
        )
        if pre_filter == 'pending':
            qs = qs.filter(preassessment__isnull=False).exclude(commented)
        else:
            qs = qs.filter(commented)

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
# 注册复核：被驳回的医生可自行重新提交，回到「待审核」排队
# ---------------------------------------------------------------------
@doctor_required
def audit_reapply(request):
    """提交复核：仅「已驳回」的医生可用，提交后重新进入待审核。

    只改 doctor.audit_status（已驳回 → 待审核）并写操作日志；
    sys_user.status 仍保持停用，等管理员重新审核通过才启用。
    """
    if request.method != 'POST':
        return redirect('doctor:dashboard')
    doctor = _current_doctor(request)
    if not doctor:
        return redirect('accounts:staff_login', role='doctor')
    if _audit_state(doctor) != AUDIT_REJECTED:
        messages.info(request, '当前审核状态为「%s」，无需重复提交复核。'
                      % _audit_state(doctor))
        return redirect('doctor:dashboard')

    Doctor.objects.filter(doctor_id=doctor.doctor_id).update(audit_status=AUDIT_PENDING)
    write_log(doctor.doctor_id, '医生', '提交复核',
              target_type='doctor', target_id=doctor.doctor_id)
    messages.success(request, '复核申请已提交，已重新排队等待管理员审核。')
    return redirect('doctor:dashboard')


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

    review_todos = [r for r in rows if r['has_pre'] and not r['opinion_saved']][:5]
    risk_todos = [r for r in rows if r['risk_level'] == '高危'][:5]

    recent_schedule = _schedule_rows(doctor.doctor_id, today, days=14, limit=3)

    context = {
        'nav': 'workbench',
        'active_menu': 'workbench',
        'doctor': _doctor_brief(doctor),
        'audit': _audit_brief(doctor),
        'today_rows': today_rows,
        'later_count': len(later_rows),
        'review_todos': review_todos,
        'risk_todos': risk_todos,
        'recent_schedule': recent_schedule,
        'stats': {
            'today_pending': len(today_rows),
            'later_count': len(later_rows),
            'unreviewed': len([r for r in rows if r['has_pre'] and not r['opinion_saved']]),
            'high_risk': len([r for r in rows if r['risk_level'] == '高危']),
        },
    }
    return render(request, 'doctor/workbench.html', context)


# ---------------------------------------------------------------------
# 预约患者（分类标签 + 筛选 + 分页表格）
# ---------------------------------------------------------------------
@doctor_required
@audit_approved_required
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
                        ('pending', '待填写意见'), ('filled', '已填写意见')],
        'filters': request.GET,
    }
    return render(request, 'doctor/patients.html', context)


# ---------------------------------------------------------------------
# 预问诊记录列表（待填写 / 已填写 / 全部）
# ---------------------------------------------------------------------
@doctor_required
@audit_approved_required
def review_list(request):
    doctor = _current_doctor(request)
    if not doctor:
        return redirect('accounts:staff_login', role='doctor')

    today = timezone.localdate()
    tab = request.GET.get('tab', 'pending')
    # 旧版 ?tab=已采纳/已修正/已否决 书签统一收敛到“已填写意见”或“待填写”，避免 404/空白。
    if tab in ('filled', 'reviewed', '已采纳', '已修正', '已否决'):
        tab = 'filled'
    elif tab not in ('pending', 'all'):
        tab = 'pending'

    commented = (
        Q(preassessment__review_comment__isnull=False)
        & ~Q(preassessment__review_comment='')
    )

    qs = Appointment.objects.filter(
        doctor_id=doctor.doctor_id,
        preassessment__isnull=False,
    ).select_related('dept', 'preassessment')

    if tab == 'pending':
        qs = qs.filter(preassessment__isnull=False).exclude(commented)
    elif tab == 'filled':
        qs = qs.filter(commented)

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
        'pending': base.exclude(commented).count(),
        'filled': base.filter(commented).count(),
        'all': base.count(),
    }

    context = {
        'nav': 'reviews',
        'active_menu': 'reviews',
        'doctor': _doctor_brief(doctor),
        'rows': rows,
        'page_obj': page_obj,
        'tab': tab,
        'tabs': [(key, label, counts[key]) for key, label in OPINION_TABS],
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
    raw_start = request.GET.get('start_date')
    raw_end = request.GET.get('end_date')
    has_dates = bool(raw_start or raw_end)

    start = _parse_date(raw_start) or today
    end = _parse_date(raw_end)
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
        'audit': _audit_brief(doctor),
        'rows': rows,
        # 日期框只回填用户真正填过的值；没填就留空，显示「年/月/日」占位
        'start_date': start.strftime('%Y-%m-%d') if raw_start else '',
        'end_date': end.strftime('%Y-%m-%d') if raw_end else '',
        'range_value': request.GET.get('range', '30'),
        'custom_range': has_dates,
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
@audit_approved_required
def appointment_detail(request, appointment_id):
    """接诊详情：患者档案 + 可读化预问诊资料 + 本人接诊意见表单。

    只有本医生的预约单可看（queryset 带 doctor_id，越权直接 404）；
    接诊意见由医生本人填写，不要求评价 AI 摘要，也不改变预约就诊状态。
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
        'pre_display': display_pre_assessment(pre),
        'pre_time': _fmt_time(pre.created_at) if pre else '',
        'risk_badge': RISK_BADGE.get(pre.risk_level, 'badge-gray') if pre else '',
        'opinion_saved': has_doctor_comment(pre),
        'can_mark_done': appt.status in DONE_ALLOWED_STATUS,
        'can_mark_noshow': (
            appt.status in NOSHOW_ALLOWED_STATUS
            and is_visit_ended(appt.visit_date, appt.period)
        ),
        'noshow_block_reason': (
            '已取号患者不能直接标记爽约；如患者未到场，请按门诊异常接诊流程处理。'
            if appt.status == '已取号' else ''
        ),
        # 提交成功后由详情页弹“已保存”弹窗；意见内容一并带入弹窗
        'saved': request.GET.get('saved') == '1',
        'saved_comment': (pre.review_comment or '') if (pre and request.GET.get('saved') == '1') else '',
    }
    return render(request, 'doctor/appointment_detail.html', context)


# ---------------------------------------------------------------------
# 保存接诊意见（沿用 review_comment 字段；不再写 review_result）
# ---------------------------------------------------------------------
@doctor_required
@audit_approved_required
def appointment_review(request, appointment_id):
    """保存医生本人接诊意见并写操作日志。

    新口径没有采纳/修正/否决，也不强制选择任何复核状态；只保存意见文本。
    为保留历史留痕，已有 review_result 不在此覆盖或清空；新记录该字段保持 NULL，
    不会为了通过旧枚举约束而写入“已采纳”。保存意见不等于患者已就诊，不改 appointment.status。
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
        messages.error(request, '该预约暂无预问诊记录，无法保存接诊意见。')
        return redirect(detail_url)

    comment = request.POST.get('review_comment', '').strip()
    if not comment:
        messages.error(request, '请填写接诊意见后再保存。')
        return redirect(detail_url)
    if len(comment) > 1000:
        messages.error(request, '接诊意见不要超过 1000 字。')
        return redirect(detail_url)

    with transaction.atomic():
        # 只更新意见列，显式不动 review_result，避免覆盖历史复核分类。
        pre.review_comment = comment
        pre.save(update_fields=['review_comment'])
    write_log(doctor.doctor_id, '医生', '保存接诊意见',
              target_type='pre_assessment', target_id=pre.pre_id)

    return redirect(detail_url + '?saved=1')


# ---------------------------------------------------------------------
# 标记就诊结果（已就诊 / 爽约）：医生本人推进待接诊预约的终态
# ---------------------------------------------------------------------
def _mark_appointment_status(request, appointment_id, new_status,
                             allowed_statuses, require_period_ended=False):
    """把本人名下预约推进到指定终态（已就诊 / 爽约）。

    已就诊：仅允许已取号；爽约：仅允许仍处于预约且就诊时段已结束。
    已取号但未接诊的患者不能直接按爽约处理。不改号源计数。
    """
    doctor = _current_doctor(request)
    if not doctor:
        return redirect('accounts:staff_login', role='doctor')

    appt = get_object_or_404(
        Appointment, appointment_id=appointment_id, doctor_id=doctor.doctor_id)

    next_url = request.GET.get('next', '').strip()
    if not (next_url.startswith('/doctor/') and '//' not in next_url):
        next_url = reverse('doctor:patients')

    if request.method != 'POST':
        return redirect(next_url)

    if appt.status not in allowed_statuses:
        if new_status == '已就诊' and appt.status == '预约':
            msg = '患者尚未扫码取号，不能确认已就诊；请先完成现场取号。'
        elif new_status == '爽约' and appt.status == '已取号':
            msg = '该患者已取号，不能直接标记爽约；请按门诊异常接诊流程处理。'
        else:
            msg = '该预约当前状态为「%s」，不允许此操作。' % appt.status
        messages.error(request, msg)
        return redirect(next_url)

    if require_period_ended and not is_visit_ended(appt.visit_date, appt.period):
        messages.error(request, '就诊时段尚未结束，不能提前标记爽约。')
        return redirect(next_url)

    action = '标记已就诊' if new_status == '已就诊' else '标记爽约'
    with transaction.atomic():
        # 带上状态条件更新，防止并发下把已被取消 / 已处理的单子覆盖掉
        changed = Appointment.objects.filter(
            appointment_id=appt.appointment_id,
            doctor_id=doctor.doctor_id,
            status__in=allowed_statuses,
        ).update(status=new_status)
        if not changed:
            messages.error(request, '该预约状态已变化，请刷新后重试。')
            return redirect(next_url)
        write_log(doctor.doctor_id, '医生', action,
                  target_type='appointment', target_id=appt.appointment_id)

    messages.success(
        request, '预约 %s 已标记为%s。' % (appt.order_no, new_status))
    return redirect(next_url)


@doctor_required
@audit_approved_required
def appointment_mark_done(request, appointment_id):
    """标记已就诊：已取号 → 已就诊。"""
    return _mark_appointment_status(
        request, appointment_id, '已就诊', DONE_ALLOWED_STATUS)


@doctor_required
@audit_approved_required
def appointment_mark_noshow(request, appointment_id):
    """标记爽约：未取号且就诊时段已结束 → 爽约。"""
    return _mark_appointment_status(
        request, appointment_id, '爽约', NOSHOW_ALLOWED_STATUS,
        require_period_ended=True)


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
        account_error = validate_account(2, phone)
        if account_error:
            errors.append(account_error)
        elif SysUser.objects.filter(phone=phone).exclude(user_id=doctor.doctor_id).exists():
            errors.append('该账号已被其他用户使用')
        if gender and gender not in ('男', '女', '其他'):
            gender = None

        if errors:
            return render(request, 'doctor/profile.html', {
                'nav': 'profile',
                'form': request.POST, 'errors': errors,
                'doctor': {'name': name, 'title': title or '',
                           'skill': skill or '', 'gender': gender or '',
                           'id_card_no': doctor.id_card_no or ''},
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
        'id_card': doctor.id_card_no or '',
        'title': doctor.title or '',
        'skill': doctor.skill or '',
    }
    return render(request, 'doctor/profile.html', {
        'nav': 'profile',
        'form': form,
        'doctor': {
            'name': form['name'], 'title': form['title'], 'skill': form['skill'],
            'id_card_no': form['id_card'],
        },
        'dept_name': dept_name,
        'expert_text': expert_text,
        'audit': _audit_brief(doctor),
        'saved': request.GET.get('saved') == '1',
    })


@doctor_required
def change_password(request):
    """医生本人修改密码，成功后清空会话并重新登录。"""
    doctor = _current_doctor(request)
    if not doctor:
        return redirect('accounts:staff_login', role='doctor')
    user = SysUser.objects.filter(user_id=doctor.doctor_id).first()
    error = None

    if request.method == 'POST':
        try:
            change_own_password(
                user,
                request.POST.get('old_password', ''),
                request.POST.get('new_password', ''),
                request.POST.get('confirm_password', ''),
            )
        except AccountError as exc:
            error = str(exc)
        else:
            request.session.flush()
            return redirect(reverse('accounts:staff_login', args=['doctor'])
                            + '?password_changed=1')

    return render(request, 'doctor/change_password.html', {
        'nav': 'profile',
        'error': error,
    })
