"""管理员端：预约单管理模块 —— 成员3。

本阶段范围（按分工与“跨模块服务接口未定”的约定）：
- 已实现：预约单列表 + 多条件筛选、预约单详情（含患者档案与操作日志回溯）；
- 已实现：预约单列表 + 多条件筛选、预约单详情（含患者档案与操作日志回溯）；
- 代取消、代改约复用 core.booking_service 的患者端同一事务（状态/日期/号源校验、
  号源回补与扣减、患者操作日志），并额外写管理员审计日志，不另起一套号源口径。
"""

from django.contrib import messages
from django.db.models import Count, Q, Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_date

from core.booking_service import (
    BookingError, cancel_appointment, reschedule_appointment,
)
from core.message_service import (
    notify_appointment_cancelled, notify_appointment_rescheduled,
)
from core.models import (
    Appointment, Department, Doctor, OperationLog, Patient, ScheduleSlot, SysUser,
)
from core.schedule_utils import is_visit_ended, period_label

from .paging import paginate, qs_with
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

# 管理员代操作口径：就诊当天可以取消 / 改约，但当天该时段已结束（上午过 12:00、
# 下午过 17:30）以及早于今天的预约都按过期处理，不可操作。

ACTION_MODE = {'cancel': '代取消', 'change': '代改约'}


def _today():
    return timezone.localdate()


def _operable(appt, today=None):
    """可代操作判定：状态未终结，且就诊日期 + 时段都还没结束（当天未结束可操作）。"""
    return appt.status in ACTIVE_STATUS and not is_visit_ended(
        appt.visit_date, appt.period)


def _expired_note(appt):
    """过期原因文案；未过期返回空串。"""
    today = _today()
    if appt.visit_date < today:
        return '该预约已过期（就诊日期 %s）' % appt.visit_date.strftime('%Y-%m-%d')
    if is_visit_ended(appt.visit_date, appt.period):
        return '该预约的时段已结束（%s %s）' % (
            appt.visit_date.strftime('%Y-%m-%d'), period_label(appt.period))
    return ''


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
    # 状态以页签为唯一入口：all 或 STATUS_LIST 之一；旧的 status 下拉参数仍兼容读取。
    status_tab = request.GET.get('status', '').strip()
    if status_tab not in STATUS_LIST:
        status_tab = 'all'
    date_from_raw = request.GET.get('date_from', '').strip()
    date_to_raw = request.GET.get('date_to', '').strip()
    date_from = parse_date(date_from_raw) if date_from_raw else None
    date_to = parse_date(date_to_raw) if date_to_raw else None
    # 起止日期填反时按先后顺序纠正，避免筛出一张空表让人以为没数据
    date_swapped = False
    if date_from and date_to and date_to < date_from:
        date_from, date_to = date_to, date_from
        date_swapped = True

    # base_qs：关键词 / 科室 / 医生 / 日期等筛选，但不含状态页签。
    # 顶部五张状态卡、总单量与挂号费合计都基于这份完整筛选结果，不受页签与分页影响。
    base_qs = Appointment.objects.select_related('patient', 'doctor', 'dept', 'slot')

    if q:
        # 单号 / 病历号 / 患者姓名 任一命中
        name_ids = list(SysUser.objects.filter(name__icontains=q, role_type=1)
                        .values_list('user_id', flat=True))
        cond = Q(order_no__icontains=q) | Q(patient__medical_no__icontains=q)
        if name_ids:
            cond |= Q(patient_id__in=name_ids)
        base_qs = base_qs.filter(cond)
    if dept_id.isdigit():
        base_qs = base_qs.filter(dept_id=int(dept_id))
    if doctor_id.isdigit():
        base_qs = base_qs.filter(doctor_id=int(doctor_id))
    if date_from:
        base_qs = base_qs.filter(visit_date__gte=date_from)
    if date_to:
        base_qs = base_qs.filter(visit_date__lte=date_to)

    fee_agg = base_qs.aggregate(sum_fee=Sum('fee'))
    total_all = base_qs.count()
    by_status = dict(base_qs.values('status')
                     .annotate(c=Count('appointment_id'))
                     .values_list('status', 'c'))
    status_counts = [(s, by_status.get(s, 0)) for s in STATUS_LIST]

    # 表格数据再叠加当前状态页签
    table_qs = base_qs
    if status_tab in STATUS_LIST:
        table_qs = table_qs.filter(status=status_tab)

    page_obj = paginate(
        request,
        table_qs.order_by('-created_at', '-appointment_id'),
        page_size=15,
        size_choices=(15, 30, 50),
    )
    rows = list(page_obj.object_list)

    names = _names([r.patient_id for r in rows] + [r.doctor_id for r in rows])
    for r in rows:
        r.patient_name = names.get(r.patient_id, '患者%d' % r.patient_id)
        r.order_short = ('%s…%s' % (r.order_no[:7], r.order_no[-6:])
                         if len(r.order_no) > 16 else r.order_no)
        r.doctor_name = names.get(r.doctor_id, '医生%d' % r.doctor_id)
        r.dept_name = r.dept.dept_name if r.dept_id else '未分配科室'
        r.status_badge = STATUS_BADGE.get(r.status, 'badge-gray')
        r.created_text = _fmt_show(r.created_at)
        r.visit_text = r.visit_date.strftime('%Y-%m-%d')
        r.expired_note = _expired_note(r)
        r.expired = bool(r.expired_note)
        r.operable = _operable(r)

    # 页签链接：保留关键词/科室/医生/日期/每页条数，仅替换 status 并回到第一页。
    tab_items = [{
        'key': 'all', 'label': '全部', 'count': total_all,
        'url': '?' + qs_with(request, status=None),
        'active': status_tab == 'all',
    }]
    for s in STATUS_LIST:
        tab_items.append({
            'key': s, 'label': s, 'count': by_status.get(s, 0),
            'url': '?' + qs_with(request, status=s),
            'active': status_tab == s,
        })

    card_mod = {
        '预约': 'au-blue', '已取号': 'au-amber', '已就诊': 'au-green',
        '已取消': 'au-gray', '爽约': 'au-red',
    }
    status_cards = [{
        'key': s, 'label': s, 'count': by_status.get(s, 0),
        'url': '?' + qs_with(request, status=s),
        'active': status_tab == s,
        'mod': card_mod.get(s, ''),
    } for s in STATUS_LIST]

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
        'total': page_obj.paginator.count,
        'total_all': total_all,
        'sum_fee': fee_agg['sum_fee'] or 0,
        'status_counts': status_counts,
        'status_cards': status_cards,
        'tab_items': tab_items,
        'status_tab': status_tab,
        'status_list': STATUS_LIST,
        'departments': list(Department.objects.order_by('dept_id')),
        'doctors': doctors,
        'today': _today(),
        'filter': {
            'q': q, 'dept_id': dept_id, 'doctor_id': doctor_id,
            'date_from': date_from_raw, 'date_to': date_to_raw,
        },
        'has_filter': any([q, dept_id, doctor_id, date_from_raw, date_to_raw]),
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
        'expired_note': _expired_note(appt),
        'expired': bool(_expired_note(appt)),
        'operable': _operable(appt),
        'logs': logs,
    })
    return render(request, 'adminpanel/appointment_detail.html', ctx)


# --------------------------------------------------------------------------
# 代取消 / 代改约（页面框架，POST 暂不开放）
# --------------------------------------------------------------------------
def _change_candidates(appt):
    """改约候选：同科室、可约、时段未结束、有余量，且排除当前号源。"""
    slots = list(ScheduleSlot.objects
                 .filter(dept_id=appt.dept_id, status=1,
                         work_date__gte=_today(), remaining_quota__gt=0)
                 .exclude(slot_id=appt.slot_id)
                 .select_related('doctor')
                 .order_by('work_date', 'period', 'doctor_id')[:200])
    # 当天已结束的时段（上午过 12:00 / 下午过 17:30）不能作为改约目标
    slots = [s for s in slots
             if not is_visit_ended(s.work_date, s.period)][:100]
    names = _names([s.doctor_id for s in slots])
    for s in slots:
        s.doctor_name = names.get(s.doctor_id, '医生%d' % s.doctor_id)
    return slots


@admin_required
def appointment_action(request, appointment_id, mode):
    """mode: 'cancel' | 'change'。

    写操作复用患者端同一套事务服务（状态/日期/号源校验与号源回补扣减口径完全一致），
    管理员不绕过业务规则；成功后额外写一条管理员代操作审计日志。
    """
    if mode not in ACTION_MODE:
        mode = 'cancel'

    appt = get_object_or_404(
        Appointment.objects.select_related('patient', 'doctor', 'dept', 'slot'),
        pk=appointment_id)
    names = _names([appt.patient_id, appt.doctor_id])
    admin_id = request.admin_profile.admin_id
    detail_url = reverse('adminpanel:appointment_detail', args=[appt.appointment_id])

    if request.method == 'POST':
        if appt.status not in ACTIVE_STATUS:
            messages.error(request, '当前状态为「%s」，不允许%s。'
                           % (appt.status, ACTION_MODE[mode]))
            return redirect(detail_url)

        note = _expired_note(appt)
        if note:
            messages.error(request, '%s，不能再%s。' % (note, ACTION_MODE[mode]))
            return redirect(detail_url)

        try:
            if mode == 'cancel':
                # admin_actor 开启「代取消」口径：不受就诊当天限制、已取号也可取消，
                # 但已结束的时段（含当天）与过期预约仍会被服务层拒绝；日志记到管理员名下
                cancel_appointment(appt.patient_id, appt.appointment_id,
                                   admin_actor=admin_id)
                notify_appointment_cancelled(
                    appt,
                    appt.dept.dept_name if appt.dept_id else '未分配科室',
                    names.get(appt.doctor_id, '医生%d' % appt.doctor_id))
                messages.success(request, '预约已取消，号源已回补，已向患者推送站内消息。')
                return redirect(detail_url)

            new_slot_raw = request.POST.get('slot_id', '').strip()
            if not new_slot_raw.isdigit():
                raise BookingError('请选择一个目标号源。')
            new_appt = reschedule_appointment(
                appt.patient_id, appt.appointment_id, int(new_slot_raw),
                admin_actor=admin_id)
            notify_appointment_rescheduled(
                appt, new_appt,
                appt.dept.dept_name if appt.dept_id else '未分配科室',
                names.get(appt.doctor_id, '医生%d' % appt.doctor_id))
            messages.success(
                request, '改约成功，新预约单号为 %s，已向患者推送站内消息。' % new_appt.order_no)
            return redirect('adminpanel:appointment_detail', new_appt.appointment_id)
        except BookingError as exc:
            # 服务层校验失败（如状态不允许、预约已过期、号源异常等）
            messages.error(request, str(exc))
            back = ('adminpanel:appointment_change' if mode == 'change'
                    else 'adminpanel:appointment_cancel')
            return redirect(back, appointment_id=appt.appointment_id)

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
        'expired_note': _expired_note(appt),
        'expired': bool(_expired_note(appt)),
        'operable': _operable(appt),
        'target_slots': _change_candidates(appt) if mode == 'change' else [],
    })
    return render(request, 'adminpanel/appointment_action.html', ctx)
