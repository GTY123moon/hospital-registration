"""管理员端：号源（排班）管理模块 —— 成员3。

数据口径（与 docs/sql/create_tables_reg.sql、core/models.py 严格对齐）：
- 以 schedule_slot 为主表；仅当排班要素（日期/时段/医生/科室/号别）发生变化时，
  同步更新该号源下仍有效（预约 / 已取号）的预约单的 visit_date、period、reg_type、
  doctor_id、dept_id，保证「我的预约」与站内消息里的新时段一致；挂号费与就诊序号
  属下单时锁定的快照，不随改排班变化；
- 停诊只把 schedule_slot.status 置 0，不删除号源、不删除预约单（§7.4）；
- 号别 reg_type 由 doctor.is_expert 带出，表单只读，避免与医生档案双写不一致；
- 号源科室 dept_id 由医生所属科室带出，不允许另选，避免冗余字段互相矛盾；
- 剩余号源 remaining_quota = total_quota - booked_qty，本模块新增/编辑时按此口径重算；
- 所有写操作：admin_required + POST + CSRF，并写 operation_log。

待组内确认：停诊后对已有预约单的处置口径（是否通知患者、是否允许管理员批量改约）。
本模块只做“停诊 + 受影响名单清单”，不生成任何自动改约/取消动作。
"""

from decimal import Decimal, InvalidOperation

from django.db import IntegrityError, transaction
from django.db.models import Count, Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_date

from core.log_service import write_log
from core.message_service import (
    AFFECTED_STATUS, notify_schedule_changed, notify_slot_added,
    notify_slot_resumed, notify_slot_stopped,
)
from core.models import Appointment, Department, Doctor, ScheduleSlot, SysUser

from .paging import paginate, qs_with
from .views import _common, _fmt_show, admin_required
from core.schedule_utils import (
    PERIOD_FILTERS, PERIOD_FORM_GROUPS, PERIOD_CHOICES, is_valid_period,
    period_label,
)

PERIODS = ['上午', '下午']
REG_TYPES = ['普通', '专家']
SLOT_STATUS_TEXT = {1: '可约', 0: '停诊'}
SLOT_STATUS_BADGE = {1: 'badge-green', 0: 'badge-red'}

# 占用号源的预约状态口径：除“已取消”外都仍占着这个号（含爽约，爽约不退号）
OCCUPIED_STATUS = ['预约', '已取号', '已就诊', '爽约']

MAX_QUOTA_PER_SLOT = 200


# --------------------------------------------------------------------------
# 公共小工具
# --------------------------------------------------------------------------
def _today():
    return timezone.localdate()


def _slot_snapshot(work_date, period, reg_type, doctor_id, dept_id):
    """给「改排班」通知用的快照：时段文案 + 医生/科室名称。

    只读 sys_user / department 取名，不写任何表。
    """
    doctor_name = (SysUser.objects.filter(user_id=doctor_id)
                   .values_list('name', flat=True).first() or '医生%s' % doctor_id)
    dept_name = (Department.objects.filter(dept_id=dept_id)
                 .values_list('dept_name', flat=True).first() or '未分配科室')
    return {
        'when': '%s %s' % (work_date.strftime('%Y-%m-%d'), period_label(period)),
        'work_date': work_date,
        'period': period,
        'reg_type': reg_type or '普通',
        'doctor_id': int(doctor_id),
        'doctor_name': doctor_name,
        'dept_name': dept_name,
    }


def _dept_name(dept_id):
    """只读 department 取科室名，用于新增排班通知文案。"""
    return (Department.objects.filter(dept_id=dept_id)
            .values_list('dept_name', flat=True).first() or '未分配科室')


def _slot_changed(old, new):
    """日期 / 时段 / 医生 / 科室 / 号别 有变化才算“改排班”，只改号数或挂号费不打扰患者。"""
    return (old['work_date'] != new['work_date']
            or old['period'] != new['period']
            or old['doctor_id'] != new['doctor_id']
            or old['reg_type'] != new['reg_type']
            or old['dept_name'] != new['dept_name'])


def _doctor_options(approved_only=False, include_id=None):
    """医生下拉数据：doctor + 姓名 + 科室 + 号别，供列表筛选与表单选择。

    approved_only=True 时只列注册审核「已通过」的医生：自助注册待审核/已驳回的
    医生不能排班，避免未审核就放出号源；include_id 用于编辑历史号源时兜底保留本人。
    """
    doctors = Doctor.objects.all()
    if approved_only:
        from django.db.models import Q
        doctors = doctors.filter(Q(audit_status='已通过') | Q(doctor_id=include_id))
    doctors = list(doctors.order_by('dept_id', 'doctor_id'))
    names = dict(SysUser.objects.filter(
        user_id__in=[d.doctor_id for d in doctors]).values_list('user_id', 'name'))
    depts = dict(Department.objects.values_list('dept_id', 'dept_name'))
    return [{
        'doctor_id': d.doctor_id,
        'name': names.get(d.doctor_id, '医生%d' % d.doctor_id),
        'dept_id': d.dept_id,
        'dept_name': depts.get(d.dept_id, '未分配科室'),
        'title': d.title or '医生',
        'reg_type': '专家' if d.is_expert == 1 else '普通',
    } for d in doctors]


def _occupied_counts(slot_ids):
    """按 slot 统计实际占用的预约单数量（除已取消外），用于与 booked_qty 对账。"""
    if not slot_ids:
        return {}
    rows = (Appointment.objects
            .filter(slot_id__in=slot_ids, status__in=OCCUPIED_STATUS)
            .values('slot_id')
            .annotate(c=Count('appointment_id')))
    return {r['slot_id']: r['c'] for r in rows}


def _decorate(rows):
    """给号源行补充展示字段：医生姓名、状态文案、是否可编辑、与预约单的对账结果。"""
    today = _today()
    counts = _occupied_counts([r.slot_id for r in rows])
    names = dict(SysUser.objects.filter(
        user_id__in=[r.doctor_id for r in rows]).values_list('user_id', 'name'))
    for r in rows:
        r.doctor_name = names.get(r.doctor_id, '医生%d' % r.doctor_id)
        r.dept_name = r.dept.dept_name if r.dept_id else '未分配科室'
        r.reg_type_text = '专家' if r.reg_type == '专家' else '普通'
        if r.status == 0:
            r.state_text, r.state_badge = '停诊', 'badge-red'
        elif r.work_date < today:
            r.state_text, r.state_badge = '已过期', 'badge-gray'
        elif r.remaining_quota <= 0:
            r.state_text, r.state_badge = '已满', 'badge-orange'
        else:
            r.state_text, r.state_badge = '可约', 'badge-green'
        r.editable = r.work_date >= today
        # 对账：booked_qty 是患者端事务维护的计数字段，与实际预约单数可能短时不一致
        r.actual_occupied = counts.get(r.slot_id, 0)
        r.mismatch = (r.actual_occupied != r.booked_qty)
        r.created_text = _fmt_show(r.created_at)


# --------------------------------------------------------------------------
# 号源列表
# --------------------------------------------------------------------------
@admin_required
def schedule_list(request):
    today = _today()
    dept_id = request.GET.get('dept_id', '').strip()
    doctor_id = request.GET.get('doctor_id', '').strip()
    period = request.GET.get('period', '').strip()
    reg_type = request.GET.get('reg_type', '').strip()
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

    qs = ScheduleSlot.objects.select_related('doctor', 'dept').all()
    if dept_id.isdigit():
        qs = qs.filter(dept_id=int(dept_id))
    if doctor_id.isdigit():
        qs = qs.filter(doctor_id=int(doctor_id))
    if period and is_valid_period(period):
        qs = qs.filter(period=period)
    if reg_type in REG_TYPES:
        qs = qs.filter(reg_type=reg_type)
    if status in ('0', '1'):
        qs = qs.filter(status=int(status))
    if date_from:
        qs = qs.filter(work_date__gte=date_from)
    if date_to:
        qs = qs.filter(work_date__lte=date_to)

    # 分「今天及以后 / 已过期 / 全部」三个视图，默认只看今天及以后（管理员日常关心未来排班）
    scope = request.GET.get('scope', '').strip()
    if scope not in ('future', 'past', 'all'):
        scope = 'future'
    # 分类计数均基于当前筛选条件（科室/医生/日期等），但不受 scope 与分页影响
    count_all = qs.count()
    count_future = qs.filter(work_date__gte=today).count()
    count_past = qs.filter(work_date__lt=today).count()
    if scope == 'future':
        qs = qs.filter(work_date__gte=today).order_by('work_date', 'doctor_id', 'period')
    elif scope == 'past':
        qs = qs.filter(work_date__lt=today).order_by('-work_date', 'doctor_id', 'period')
    else:
        qs = qs.order_by('-work_date', 'doctor_id', 'period')

    agg = qs.aggregate(total=Sum('total_quota'), booked=Sum('booked_qty'),
                       remaining=Sum('remaining_quota'))
    total = qs.count()
    page_obj = paginate(request, qs, page_size=15, size_choices=(15, 30, 50))
    rows = list(page_obj.object_list)
    _decorate(rows)

    # 筛选下拉：半天选项 + 库中已存在的具体时段。
    period_filter_options = list(PERIOD_FILTERS)
    for value in (
        ScheduleSlot.objects.exclude(period__in=PERIOD_FILTERS)
        .values_list('period', flat=True).distinct()
    ):
        if value and value not in period_filter_options:
            period_filter_options.append(value)

    ctx = _common(request, 'schedule')
    ctx.update({
        'rows': rows,
        'page_obj': page_obj,
        'scope': scope,
        'count_future': count_future,
        'count_past': count_past,
        'count_all': count_all,
        'tab_future': qs_with(request, scope='future'),
        'tab_past': qs_with(request, scope='past'),
        'tab_all': qs_with(request, scope='all'),
        'total': total,
        'sum_total': agg['total'] or 0,
        'sum_booked': agg['booked'] or 0,
        'sum_remaining': agg['remaining'] or 0,
        'departments': list(Department.objects.order_by('dept_id')),
        'doctors': _doctor_options(),
        'periods': period_filter_options,
        'reg_types': REG_TYPES,
        'today': today,
        'filter': {
            'dept_id': dept_id, 'doctor_id': doctor_id, 'period': period,
            'reg_type': reg_type, 'status': status,
            'date_from': date_from_raw, 'date_to': date_to_raw,
        },
        'has_filter': any([dept_id, doctor_id, period, reg_type, status,
                           date_from_raw, date_to_raw]),
        'bad_date': bool((date_from_raw and not date_from) or (date_to_raw and not date_to)),
        'date_swapped': date_swapped,
        'ok': request.GET.get('ok', ''),
        'err': request.GET.get('err', ''),
    })
    return render(request, 'adminpanel/schedule_list.html', ctx)


# --------------------------------------------------------------------------
# 新增 / 编辑排班
# --------------------------------------------------------------------------
def _read_slot_form(post, slot=None):
    """校验排班表单，返回 (数据, 错误列表)。号别与科室均不由表单决定。"""
    errors = []
    today = _today()

    dept_raw = post.get('dept_id', '').strip()
    doctor_raw = post.get('doctor_id', '').strip()
    date_raw = post.get('work_date', '').strip()
    period = post.get('period', '').strip()
    total_raw = post.get('total_quota', '').strip()
    fee_raw = post.get('fee', '').strip()

    doctor = None
    dept = None
    if not doctor_raw.isdigit():
        errors.append('请选择出诊医生')
    else:
        doctor = Doctor.objects.filter(doctor_id=int(doctor_raw)).first()
        if not doctor:
            errors.append('所选医生不存在')
        else:
            audit_state = getattr(doctor, 'audit_status', '已通过') or '已通过'
            if audit_state != '已通过':
                errors.append(
                    '医生「%s」注册审核状态为「%s」，通过审核后才能安排排班'
                    % (SysUser.objects.filter(pk=doctor.doctor_id).values_list(
                        'name', flat=True).first() or doctor.doctor_id, audit_state))
            dept = Department.objects.filter(dept_id=doctor.dept_id).first()
            if not dept:
                errors.append('该医生尚未分配科室，请先在账号管理中补全')
            elif dept.status != 1:
                errors.append('医生所属科室「%s」当前为停诊状态，不能新增号源' % dept.dept_name)
            if dept_raw.isdigit() and int(dept_raw) != doctor.dept_id:
                errors.append('医生与科室不匹配：号源科室必须与医生所属科室一致')

    try:
        work_date = parse_date(date_raw) if date_raw else None
    except ValueError:
        # parse_date 对 "2026-13-40" 这类格式合法但日期非法的输入会抛 ValueError，
        # 这里必须转成表单校验错误，否则会变成 500 而不是提示重新选择日期。
        work_date = None
    if not work_date:
        errors.append('请选择出诊日期（格式 YYYY-MM-DD）')
    elif work_date < today:
        errors.append('出诊日期不能早于今天')

    if not is_valid_period(period):
        errors.append('时段只能是上午、下午或合法的具体区间（如 08:30-09:00）')

    total = None
    if not total_raw.isdigit():
        errors.append('总号源必须是正整数')
    else:
        total = int(total_raw)
        if total <= 0:
            errors.append('总号源必须大于 0')
        elif total > MAX_QUOTA_PER_SLOT:
            errors.append('单时段总号源不能超过 %d 个，请核对' % MAX_QUOTA_PER_SLOT)

    fee = None
    try:
        fee = Decimal(fee_raw or '0')
    except InvalidOperation:
        errors.append('挂号费必须是数字，例如 20 或 20.00')
    else:
        if fee < 0:
            errors.append('挂号费不能为负数')
        elif fee > Decimal('9999.99'):
            errors.append('挂号费超出上限（9999.99）')
        else:
            fee = fee.quantize(Decimal('0.01'))

    booked = slot.booked_qty if slot else 0
    if total is not None and total > 0 and total < booked:
        errors.append('总号源不能小于已占用号源（当前已占用 %d 个）' % booked)

    if doctor and work_date and is_valid_period(period):
        dup = ScheduleSlot.objects.filter(
            doctor_id=doctor.doctor_id, work_date=work_date, period=period)
        if slot:
            dup = dup.exclude(slot_id=slot.slot_id)
        if dup.exists():
            errors.append('该医生 %s %s 已有号源记录：同一医生同一天同一时段只能配置一条号源'
                          % (work_date, period))

    data = {
        'doctor_id': doctor.doctor_id if doctor else None,
        'dept_id': dept.dept_id if dept else None,
        'reg_type': ('专家' if doctor.is_expert == 1 else '普通') if doctor else None,
        'work_date': work_date,
        'period': period,
        'total_quota': total,
        'fee': fee,
    }
    return data, errors


def _form_defaults(request):
    """新增页默认值：优先用 GET 预填（从列表点“按此医生新增”时用）。"""
    return {
        'dept_id': request.GET.get('dept_id', '').strip(),
        'doctor_id': request.GET.get('doctor_id', '').strip(),
        'work_date': (request.GET.get('work_date', '') or '').strip()
                     or (_today().strftime('%Y-%m-%d')),
        'period': request.GET.get('period', '').strip() or '上午',
        'total_quota': '20',
        'fee': '20.00',
    }


@admin_required
def schedule_create(request):
    errors = []
    form = _form_defaults(request)
    reg_type_hint = ''

    if request.method == 'POST':
        form = {
            'dept_id': request.POST.get('dept_id', '').strip(),
            'doctor_id': request.POST.get('doctor_id', '').strip(),
            'work_date': request.POST.get('work_date', '').strip(),
            'period': request.POST.get('period', '').strip(),
            'total_quota': request.POST.get('total_quota', '').strip(),
            'fee': request.POST.get('fee', '').strip(),
        }
        data, errors = _read_slot_form(request.POST)
        if form['doctor_id'].isdigit():
            d = Doctor.objects.filter(doctor_id=int(form['doctor_id'])).first()
            reg_type_hint = '专家' if (d and d.is_expert == 1) else '普通'
        if not errors:
            try:
                with transaction.atomic():
                    slot = ScheduleSlot.objects.create(
                        doctor_id=data['doctor_id'],
                        dept_id=data['dept_id'],
                        work_date=data['work_date'],
                        period=data['period'],
                        reg_type=data['reg_type'],
                        total_quota=data['total_quota'],
                        booked_qty=0,
                        remaining_quota=data['total_quota'],
                        fee=data['fee'],
                        status=1,
                        created_at=timezone.now(),
                    )
                    write_log(request.admin_profile.admin_id, '管理员', '新增排班',
                              'slot', slot.slot_id)
                    # 站内消息：提醒当事医生按新排班出诊
                    notify_slot_added(slot, _dept_name(slot.dept_id))
            except IntegrityError as exc:
                errors.append('新增失败：与已有号源冲突或违反数据库约束（%s）' % exc)
            else:
                return redirect(reverse('adminpanel:schedule_list') + '?ok=created')

    ctx = _common(request, 'schedule')
    ctx.update({
        'mode': 'create',
        'form': form,
        'errors': errors,
        'departments': list(Department.objects.order_by('dept_id')),
        'doctors': _doctor_options(approved_only=True),
        'periods': PERIODS,
        'period_groups': PERIOD_FORM_GROUPS,
        'period_choices': PERIOD_CHOICES,
        'reg_type_hint': reg_type_hint,
        'editable': True,
        'slot': None,
    })
    return render(request, 'adminpanel/schedule_form.html', ctx)


@admin_required
def schedule_edit(request, slot_id):
    slot = get_object_or_404(ScheduleSlot.objects.select_related('doctor', 'dept'), pk=slot_id)
    editable = slot.work_date >= _today()
    errors = []

    form = {
        'dept_id': str(slot.dept_id),
        'doctor_id': str(slot.doctor_id),
        'work_date': slot.work_date.strftime('%Y-%m-%d'),
        'period': slot.period,
        'total_quota': str(slot.total_quota),
        'fee': str(slot.fee),
    }

    if request.method == 'POST':
        form = {
            'dept_id': request.POST.get('dept_id', '').strip(),
            'doctor_id': request.POST.get('doctor_id', '').strip(),
            'work_date': request.POST.get('work_date', '').strip(),
            'period': request.POST.get('period', '').strip(),
            'total_quota': request.POST.get('total_quota', '').strip(),
            'fee': request.POST.get('fee', '').strip(),
        }
        if not editable:
            errors.append('该号源出诊日期已过（%s），只允许查看，不能再编辑'
                          % slot.work_date.strftime('%Y-%m-%d'))
        else:
            data, errors = _read_slot_form(request.POST, slot=slot)
            if not errors:
                booked = slot.booked_qty
                remaining = data['total_quota'] - booked
                # 改排班前的旧快照 + 新快照：日期/时段/医生/科室有变化才通知
                old_snap = _slot_snapshot(slot.work_date, slot.period, slot.reg_type,
                                          slot.doctor_id, slot.dept_id)
                new_snap = _slot_snapshot(data['work_date'], data['period'],
                                          data['reg_type'], data['doctor_id'],
                                          data['dept_id'])
                changed = _slot_changed(old_snap, new_snap)
                notify_targets = []
                if changed:
                    notify_targets = list(Appointment.objects.filter(
                        slot_id=slot.slot_id, status__in=AFFECTED_STATUS))
                try:
                    with transaction.atomic():
                        ScheduleSlot.objects.filter(slot_id=slot.slot_id).update(
                            doctor_id=data['doctor_id'],
                            dept_id=data['dept_id'],
                            work_date=data['work_date'],
                            period=data['period'],
                            reg_type=data['reg_type'],
                            total_quota=data['total_quota'],
                            remaining_quota=remaining,
                            fee=data['fee'],
                        )
                        if changed:
                            # 同步该号源下仍有效的预约单，避免「我的预约」还显示旧时段
                            Appointment.objects.filter(
                                slot_id=slot.slot_id, status__in=AFFECTED_STATUS,
                            ).update(
                                visit_date=data['work_date'],
                                period=data['period'],
                                reg_type=data['reg_type'],
                                doctor_id=data['doctor_id'],
                                dept_id=data['dept_id'],
                            )
                        write_log(request.admin_profile.admin_id, '管理员', '修改排班',
                                  'slot', slot.slot_id)
                        if changed:
                            # 站内消息：当事医生 + 该号源仍在有效占用的患者
                            notify_schedule_changed(slot, notify_targets,
                                                    old_snap, new_snap)
                except IntegrityError as exc:
                    errors.append('保存失败：与已有号源冲突或违反数据库约束（%s）' % exc)
                else:
                    return redirect(reverse('adminpanel:schedule_list') + '?ok=updated')

    ctx = _common(request, 'schedule')
    ctx.update({
        'mode': 'edit',
        'slot': slot,
        'form': form,
        'errors': errors,
        'departments': list(Department.objects.order_by('dept_id')),
        'doctors': _doctor_options(approved_only=True, include_id=slot.doctor_id),
        'periods': PERIODS,
        'period_groups': PERIOD_FORM_GROUPS,
        'period_choices': PERIOD_CHOICES,
        'reg_type_hint': slot.reg_type,
        'editable': editable,
        'booked_qty': slot.booked_qty,
        'remaining_quota': slot.remaining_quota,
    })
    return render(request, 'adminpanel/schedule_form.html', ctx)


# --------------------------------------------------------------------------
# 停诊 / 恢复出诊
# --------------------------------------------------------------------------
@admin_required
def schedule_stop(request, slot_id):
    """停诊：确认页 + 只改 status=0。绝不删除号源与预约单。"""
    slot = get_object_or_404(ScheduleSlot.objects.select_related('doctor', 'dept'), pk=slot_id)
    if slot.work_date < _today():
        # 过期号源不再对外放出，停诊没有意义，直接回列表
        return redirect(reverse('adminpanel:schedule_list') + '?err=expired')
    affected = list(Appointment.objects
                    .filter(slot_id=slot.slot_id, status__in=['预约', '已取号'])
                    .order_by('queue_no', 'appointment_id')[:50])
    affected_count = Appointment.objects.filter(
        slot_id=slot.slot_id, status__in=['预约', '已取号']).count()

    names = dict(SysUser.objects.filter(
        user_id__in=[a.patient_id for a in affected]).values_list('user_id', 'name'))
    for a in affected:
        a.patient_name = names.get(a.patient_id, '患者%d' % a.patient_id)

    if request.method == 'POST':
        if slot.status == 0:
            return redirect(reverse('adminpanel:schedule_list') + '?err=already_stopped')
        doctor_name = (SysUser.objects.filter(user_id=slot.doctor_id)
                       .values_list('name', flat=True).first()
                       or '医生%d' % slot.doctor_id)
        dept_name = slot.dept.dept_name if slot.dept_id else '未分配科室'
        # 站内消息通知对象：该时段仍在有效占用状态的预约单（预约 / 已取号）
        notify_targets = list(Appointment.objects.filter(
            slot_id=slot.slot_id, status__in=['预约', '已取号']))
        with transaction.atomic():
            ScheduleSlot.objects.filter(slot_id=slot.slot_id).update(status=0)
            write_log(request.admin_profile.admin_id, '管理员', '停诊',
                      'slot', slot.slot_id)
            notify_slot_stopped(slot, doctor_name, dept_name, notify_targets)
        return redirect(reverse('adminpanel:schedule_list') + '?ok=stopped')

    ctx = _common(request, 'schedule')
    ctx.update({
        'slot': slot,
        'affected': affected,
        'affected_count': affected_count,
        'doctor_name': (SysUser.objects.filter(user_id=slot.doctor_id)
                        .values_list('name', flat=True).first() or '医生%d' % slot.doctor_id),
        'dept_name': slot.dept.dept_name if slot.dept_id else '未分配科室',
        'date_text': slot.work_date.strftime('%Y-%m-%d'),
    })
    return render(request, 'adminpanel/schedule_stop.html', ctx)


@admin_required
def schedule_resume(request, slot_id):
    """恢复出诊：只改 status=1；已过期号源不允许恢复（避免把过期号重新放出来）。"""
    slot = get_object_or_404(ScheduleSlot, pk=slot_id)
    if request.method != 'POST':
        return redirect(reverse('adminpanel:schedule_list'))
    if slot.work_date < _today():
        return redirect(reverse('adminpanel:schedule_list') + '?err=expired')
    if slot.status == 1:
        return redirect(reverse('adminpanel:schedule_list') + '?err=already_open')
    doctor_name = (SysUser.objects.filter(user_id=slot.doctor_id)
                   .values_list('name', flat=True).first()
                   or '医生%d' % slot.doctor_id)
    dept_name = (Department.objects.filter(dept_id=slot.dept_id)
                 .values_list('dept_name', flat=True).first() or '未分配科室')
    notify_targets = list(Appointment.objects.filter(
        slot_id=slot.slot_id, status__in=['预约', '已取号']))
    with transaction.atomic():
        ScheduleSlot.objects.filter(slot_id=slot.slot_id).update(status=1)
        write_log(request.admin_profile.admin_id, '管理员', '恢复出诊', 'slot', slot.slot_id)
        notify_slot_resumed(slot, doctor_name, dept_name, notify_targets)
    return redirect(reverse('adminpanel:schedule_list') + '?ok=resumed')
