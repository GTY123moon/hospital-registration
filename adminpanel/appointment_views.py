"""管理员端：预约单管理模块 —— 成员3。

本阶段范围（按分工与“跨模块服务接口未定”的约定）：
- 已实现：预约单列表 + 多条件筛选、预约单详情（含患者档案与操作日志回溯）；
- 只搭框架：代取消、代改约两个动作页面（含业务影响预览与规则说明），
  POST 一律不落库，避免与患者端各自实现一套事务逻辑导致号源计数不一致。

为什么暂不实现写入：
取消/改约必须与患者端共用同一套事务口径（同一事务内改单据状态 + 回补/扣减
schedule_slot.remaining_quota 与 booked_qty + 写 operation_log）；该服务层由组长统一
落地后，本模块只调用、不复制。在服务层就位前开放写入，必然产生两套口径。
"""

from django.db.models import Count, Q, Sum
from django.shortcuts import get_object_or_404, render
from django.utils import timezone
from django.utils.dateparse import parse_date

from core.models import (
    Appointment, Department, Doctor, OperationLog, Patient, ScheduleSlot, SysUser,
)

from .paging import paginate
from .views import _common, _fmt_show, admin_required

STATUS_LIST = ['预约', '已取号', '已就诊', '已取消', '爽约']
STATUS_BADGE = {
    '预约': 'badge-blue',
    '已取号': 'badge-orange',
    '已就诊': 'badge-green',
    '已取消': 'badge-gray',
    '爽约': 'badge-red',
}
# 可执行“取消 / 改约”的状态：只有尚未就诊、也未被取消的单子
ACTIVE_STATUS = ['预约', '已取号']

ACTION_MODE = {'cancel': '代取消', 'change': '代改约'}


def _today():
    return timezone.localdate()


def _names(ids):
    ids = [i for i in ids if i]
    if not ids:
        return {}
    return dict(SysUser.objects.filter(user_id__in=ids)
                .values_list('user_id', 'name'))


# --------------------------------------------------------------------------
# 预约单列表
# --------------------------------------------------------------------------
@admin_required
def appointment_list(request):
    q = request.GET.get('q', '').strip()
    dept_id = request.GET.get('dept_id', '').strip()
    doctor_id = request.GET.get('doctor_id', '').strip()
    status = request.GET.get('status', '').strip()
    date_from_raw = request.GET.get('date_from', '').strip()
    date_to_raw = request.GET.get('date_to', '').strip()
    date_from = parse_date(date_from_raw) if date_from_raw else None
    date_to = parse_date(date_to_raw) if date_to_raw else None
    # 起止日期填反时按先后顺序纠正，避免筛出一张空表让人以为没数据
    date_swapped = False
    if date_from and date_to and date_to < date_from:
        date_from, date_to = date_to, date_from
        date_swapped = True

    qs = Appointment.objects.select_related('patient', 'doctor', 'dept', 'slot')

    if q:
        # 单号 / 病历号 / 患者姓名 任一命中
        name_ids = list(SysUser.objects.filter(name__icontains=q, role_type=1)
                        .values_list('user_id', flat=True))
        cond = Q(order_no__icontains=q) | Q(patient__medical_no__icontains=q)
        if name_ids:
            cond |= Q(patient_id__in=name_ids)
        qs = qs.filter(cond)
    if dept_id.isdigit():
        qs = qs.filter(dept_id=int(dept_id))
    if doctor_id.isdigit():
        qs = qs.filter(doctor_id=int(doctor_id))
    if status in STATUS_LIST:
        qs = qs.filter(status=status)
    if date_from:
        qs = qs.filter(visit_date__gte=date_from)
    if date_to:
        qs = qs.filter(visit_date__lte=date_to)

    agg = qs.aggregate(sum_fee=Sum('fee'))
    total = qs.count()
    page_obj = paginate(request, qs.order_by('-created_at', '-appointment_id'))
    rows = list(page_obj.object_list)

    names = _names([r.patient_id for r in rows] + [r.doctor_id for r in rows])
    for r in rows:
        r.patient_name = names.get(r.patient_id, '患者%d' % r.patient_id)
        r.order_short = '%s…%s' % (r.order_no[:7], r.order_no[-6:]) if len(r.order_no) > 16 else r.order_no
        r.doctor_name = names.get(r.doctor_id, '医生%d' % r.doctor_id)
        r.dept_name = r.dept.dept_name if r.dept_id else '未分配科室'
        r.status_badge = STATUS_BADGE.get(r.status, 'badge-gray')
        r.created_text = _fmt_show(r.created_at)
        r.visit_text = r.visit_date.strftime('%Y-%m-%d')
        r.operable = r.status in ACTIVE_STATUS

    by_status = dict(qs.values('status')
                     .annotate(c=Count('appointment_id'))
                     .values_list('status', 'c'))
    status_counts = [(s, by_status.get(s, 0)) for s in STATUS_LIST]
    doctor_rows = list(Doctor.objects.order_by('dept_id', 'doctor_id'))
    dnames = _names([d.doctor_id for d in doctor_rows])
    dept_names = dict(Department.objects.values_list('dept_id', 'dept_name'))
    doctors = [{'doctor_id': d.doctor_id, 'dept_id': d.dept_id,
                'dept_name': dept_names.get(d.dept_id, '未分配科室'),
                'name': dnames.get(d.doctor_id, '医生%d' % d.doctor_id)}
               for d in doctor_rows]

    ctx = _common(request, 'appointment')
    ctx.update({
        'rows': rows,
        'page_obj': page_obj,
        'total': total,
        'sum_fee': agg['sum_fee'] or 0,
        'by_status': by_status,
        'status_counts': status_counts,
        'status_list': STATUS_LIST,
        'departments': list(Department.objects.order_by('dept_id')),
        'doctors': doctors,
        'today': _today(),
        'filter': {
            'q': q, 'dept_id': dept_id, 'doctor_id': doctor_id, 'status': status,
            'date_from': date_from_raw, 'date_to': date_to_raw,
        },
        'has_filter': any([q, dept_id, doctor_id, status, date_from_raw, date_to_raw]),
        'bad_date': bool((date_from_raw and not date_from)
                         or (date_to_raw and not date_to)),
        'date_swapped': date_swapped,
    })
    return render(request, 'adminpanel/appointment_list.html', ctx)


# --------------------------------------------------------------------------
# 预约单详情
# --------------------------------------------------------------------------
@admin_required
def appointment_detail(request, appointment_id):
    appt = get_object_or_404(
        Appointment.objects.select_related('patient', 'doctor', 'dept', 'slot'),
        pk=appointment_id)

    patient = Patient.objects.filter(patient_id=appt.patient_id).first()
    names = _names([appt.patient_id, appt.doctor_id])
    doctor = Doctor.objects.filter(doctor_id=appt.doctor_id).first()

    logs = list(OperationLog.objects
                .filter(target_type='appointment', target_id=appt.appointment_id)
                .order_by('-log_id')[:20])
    log_names = _names([l.operator_id for l in logs])
    for l in logs:
        l.operator_name = log_names.get(l.operator_id, '未知')
        l.time_text = _fmt_show(l.created_at)

    ctx = _common(request, 'appointment')
    ctx.update({
        'appt': appt,
        'slot': appt.slot,
        'patient': patient,
        'patient_name': names.get(appt.patient_id, '患者%d' % appt.patient_id),
        'doctor_name': names.get(appt.doctor_id, '医生%d' % appt.doctor_id),
        'doctor_title': (doctor.title if doctor else '') or '医生',
        'dept_name': appt.dept.dept_name if appt.dept_id else '未分配科室',
        'status_badge': STATUS_BADGE.get(appt.status, 'badge-gray'),
        'created_text': _fmt_show(appt.created_at),
        'cancel_text': _fmt_show(appt.cancel_time),
        'visit_text': appt.visit_date.strftime('%Y-%m-%d'),
        'operable': appt.status in ACTIVE_STATUS,
        'logs': logs,
    })
    return render(request, 'adminpanel/appointment_detail.html', ctx)


# --------------------------------------------------------------------------
# 代取消 / 代改约（页面框架，POST 暂不开放）
# --------------------------------------------------------------------------
def _change_candidates(appt):
    """改约候选：同科室、可约、未过期、有余量，且排除当前号源。"""
    slots = list(ScheduleSlot.objects
                 .filter(dept_id=appt.dept_id, status=1,
                         work_date__gte=_today(), remaining_quota__gt=0)
                 .exclude(slot_id=appt.slot_id)
                 .select_related('doctor')
                 .order_by('work_date', 'period', 'doctor_id')[:100])
    names = _names([s.doctor_id for s in slots])
    for s in slots:
        s.doctor_name = names.get(s.doctor_id, '医生%d' % s.doctor_id)
    return slots


@admin_required
def appointment_action(request, appointment_id, mode):
    """mode: 'cancel' | 'change'。本阶段只渲染页面与业务影响预览。"""
    if mode not in ACTION_MODE:
        mode = 'cancel'

    appt = get_object_or_404(
        Appointment.objects.select_related('patient', 'doctor', 'dept', 'slot'),
        pk=appointment_id)
    names = _names([appt.patient_id, appt.doctor_id])

    blocked = None
    if request.method == 'POST':
        blocked = ('本操作尚未开放：代取消 / 代改约必须与患者端共用同一套事务服务'
                   '（同事务内改单据状态 + 回补与扣减 schedule_slot.remaining_quota 与 '
                   'booked_qty + 写 operation_log）。待组长确认服务层接口后，由本页调用同一服务再打开提交。')

    ctx = _common(request, 'appointment')
    ctx.update({
        'mode': mode,
        'mode_text': ACTION_MODE[mode],
        'appt': appt,
        'patient_name': names.get(appt.patient_id, '患者%d' % appt.patient_id),
        'doctor_name': names.get(appt.doctor_id, '医生%d' % appt.doctor_id),
        'dept_name': appt.dept.dept_name if appt.dept_id else '未分配科室',
        'status_badge': STATUS_BADGE.get(appt.status, 'badge-gray'),
        'visit_text': appt.visit_date.strftime('%Y-%m-%d'),
        'operable': appt.status in ACTIVE_STATUS,
        'blocked': blocked,
        'target_slots': _change_candidates(appt) if mode == 'change' else [],
    })
    return render(request, 'adminpanel/appointment_action.html', ctx)
