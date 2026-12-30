"""公共预约挂号服务，由组长统一维护。

预约与取消的号源扣减 / 恢复逻辑集中在这里，患者端与后续管理员端改约、
取消都复用同一套实现，避免各端重复编写号源数量计算。
"""

from django.db import IntegrityError, transaction
from django.db.models import Max
from django.utils import timezone

from core.models import (
    SysUser, Patient, Department,
    ScheduleSlot, Appointment
)
from core.log_service import write_log
from core.schedule_utils import is_visit_ended, period_label, periods_overlap


class BookingError(Exception):
    """预约业务异常。"""
    pass


# 仍占用患者就诊时间的预约状态；已就诊、已取消、爽约均为终态，
# 不再阻止患者后续重新挂号（号源占用/历史统计口径另行维护）。
ACTIVE_BOOKING_STATUSES = ('预约', '已取号')


def find_time_conflict(patient_id, visit_date, period,
                       exclude_appointment_id=None, exclude_slot_id=None):
    """查找同一患者同一天时间重叠的未结束预约（跨科室/医生/号别）。

    已取消、已就诊、爽约等终态预约不参与冲突；返回冲突预约，没有则 None。
    """
    candidates = Appointment.objects.filter(
        patient_id=patient_id,
        visit_date=visit_date,
        status__in=ACTIVE_BOOKING_STATUSES,
    )
    if exclude_appointment_id:
        candidates = candidates.exclude(appointment_id=exclude_appointment_id)
    for appt in candidates:
        if exclude_slot_id and appt.slot_id == exclude_slot_id:
            continue
        if periods_overlap(appt.period, period):
            return appt
    return None


def assert_no_time_conflict(patient_id, visit_date, period,
                            exclude_appointment_id=None, exclude_slot_id=None):
    conflict = find_time_conflict(
        patient_id, visit_date, period,
        exclude_appointment_id=exclude_appointment_id,
        exclude_slot_id=exclude_slot_id,
    )
    if conflict:
        raise BookingError(
            '您在 %s %s 已有时间重叠的预约（单号 %s），不能重复挂号'
            % (visit_date.strftime('%Y-%m-%d'), period_label(period),
               conflict.order_no)
        )


@transaction.atomic
def create_appointment(patient_id, slot_id, allow_today=False, admin_mode=False):
    """创建预约单，并同步扣减号源。

    整个过程在数据库事务内：生成预约单、扣减号源、写日志任一环节失败，
    事务整体回滚，避免出现预约失败却已扣除号源的情况。

    allow_today 仅供患者端“当日挂号”使用：默认 False 时保持原有口径
    （只能预约就诊日期晚于今天的号源），传 True 时额外放行当天号源。

    admin_mode=True 供管理员代改约使用：患者账号即使被停用也能落到新号源，
    且允许改到「就诊当天」的号源；已过期（早于今天或当天时段已结束）的号源仍然拒绝。
    """

    # 1. 校验患者身份
    if admin_mode:
        # 管理员代操作：只要求档案存在，患者账号停用不影响
        user = SysUser.objects.filter(user_id=patient_id, role_type=1).first()
    else:
        user = SysUser.objects.filter(
            user_id=patient_id,
            role_type=1,
            status=1
        ).first()

    if not user:
        raise BookingError('患者账号无效或已停用')

    if not Patient.objects.filter(
        patient_id=patient_id
    ).exists():
        raise BookingError('患者档案不存在')

    # 同一患者串行化挂号，防止并发挂不同号源绕过时间冲突校验。
    SysUser.objects.select_for_update().filter(user_id=patient_id).exists()

    # 2. 锁定号源，防止并发超额预约
    slot = ScheduleSlot.objects.select_for_update().filter(
        slot_id=slot_id
    ).first()

    if not slot:
        raise BookingError('号源不存在')

    if slot.status != 1:
        raise BookingError('该排班已停诊')

    today = timezone.localdate()
    if slot.work_date < today:
        raise BookingError('该号源已过期（%s），不能预约'
                           % slot.work_date.strftime('%Y-%m-%d'))
    if slot.work_date == today and not (allow_today or admin_mode):
        raise BookingError('该号源不在可预约日期范围内')
    # 当天但该时段已经结束（上午过 12:00、下午过 17:30）视为过期，管理员/当日挂号都不放行
    if (allow_today or admin_mode) and is_visit_ended(slot.work_date,
                                                     slot.period):
        raise BookingError('该号源的时段已结束（%s %s），不能预约'
                           % (slot.work_date.strftime('%Y-%m-%d'),
                              period_label(slot.period)))

    if slot.remaining_quota <= 0:
        raise BookingError('该号源已约满')

    # 3. 校验科室及医生状态
    if not Department.objects.filter(
        dept_id=slot.dept_id,
        status=1
    ).exists():
        raise BookingError('该科室已停用')

    if not SysUser.objects.filter(
        user_id=slot.doctor_id,
        role_type=2,
        status=1
    ).exists():
        raise BookingError('该医生账号不可用')

    if slot.doctor.dept_id != slot.dept_id:
        raise BookingError('医生与排班科室不一致')

    # 4. 防止重复预约（仅预约/已取号占用当前号源，终态历史单不阻止重新挂号）
    if Appointment.objects.select_for_update().filter(
        patient_id=patient_id,
        slot_id=slot_id,
        status__in=ACTIVE_BOOKING_STATUSES,
    ).exists():
        raise BookingError('您已有该时段的预约记录')

    # 4.2 同一天重叠时段冲突（即使科室、医生或号别不同也拦截）
    assert_no_time_conflict(
        patient_id, slot.work_date, slot.period,
        exclude_slot_id=slot.slot_id,
    )

    # 5. 生成挂号单号和就诊序号
    now = timezone.now()
    # 单号 = 前缀 REG + 患者账号 + 挂号年月日时分秒，便于直接识别账号与挂号时间
    order_no = 'REG%s%s' % (user.phone, now.strftime('%Y%m%d%H%M%S'))

    # 已取消预约退出排队，不参与就诊序号计算，保证当前有效排队序号连续不跳号
    max_queue = Appointment.objects.filter(
        slot_id=slot_id
    ).exclude(
        status='已取消'
    ).aggregate(
        max_no=Max('queue_no')
    )['max_no'] or 0

    # 6. 创建预约记录
    order_no_base = order_no
    appointment = None
    for attempt in range(5):
        if attempt:
            # 同一患者同一秒内多次下单（改约、失败重试、并发点击）会撞
            # uk_appt_order，追加两位序号后缀重试，单号前缀口径保持不变。
            order_no = '%s%02d' % (order_no_base, attempt)
        try:
            with transaction.atomic():
                appointment = Appointment.objects.create(
                    order_no=order_no,
                    patient_id=patient_id,
                    doctor_id=slot.doctor_id,
                    dept_id=slot.dept_id,
                    slot_id=slot.slot_id,
                    visit_date=slot.work_date,
                    period=slot.period,
                    reg_type=slot.reg_type,
                    queue_no=max_queue + 1,
                    fee=slot.fee,
                    status='预约',
                    created_at=now
                )
            break
        except IntegrityError as exc:
            message = str(exc)
            # 并发挂号时，服务层预检查与数据库唯一索引之间仍可能竞态。
            if 'uk_appt_patient_active_slot' in message:
                raise BookingError('您已有该时段的有效预约记录，请勿重复挂号') from exc
            if 'uk_appt_order' in message and attempt < 4:
                continue
            raise

    # 7. 更新号源数量
    slot.booked_qty += 1
    slot.remaining_quota -= 1
    slot.save(update_fields=[
        'booked_qty',
        'remaining_quota'
    ])

    # 8. 记录操作日志
    write_log(
        patient_id,
        '患者',
        '预约挂号',
        target_type='appointment',
        target_id=appointment.appointment_id
    )

    return appointment


@transaction.atomic
def cancel_appointment(patient_id, appointment_id, admin_actor=None):
    """取消预约并同步恢复号源。

    预约记录不删除、只回写状态为「已取消」，保留历史供统计与审计；
    事务内任一环节失败整体回滚，避免重复恢复号源。

    admin_actor 为管理员 user_id 时进入「代取消」口径：
    - 患者账号停用也能操作（不再校验 sys_user.status）；
    - 「预约 / 已取号」两种状态都能取消，就诊当天也能取消；
    - 早于今天、或当天但该时段已结束（上午过 12:00 / 下午过 17:30）的预约仍然拒绝；
    - 操作日志记到管理员名下（管理员代取消预约）。
    """

    # 1. 校验患者身份
    if not admin_actor:
        if not SysUser.objects.filter(
            user_id=patient_id,
            role_type=1,
            status=1
        ).exists():
            raise BookingError('患者账号无效或已停用')

    # 2. 查询患者本人的预约
    record = Appointment.objects.filter(
        appointment_id=appointment_id,
        patient_id=patient_id
    ).first()

    if not record:
        raise BookingError('预约记录不存在或无权操作')

    # 3. 优先锁定号源，与创建预约保持一致的加锁顺序
    slot = ScheduleSlot.objects.select_for_update().filter(
        slot_id=record.slot_id
    ).first()

    if not slot:
        raise BookingError('对应号源不存在')

    # 4. 锁定预约记录
    appointment = Appointment.objects.select_for_update().filter(
        appointment_id=appointment_id,
        patient_id=patient_id
    ).first()

    if not appointment:
        raise BookingError('预约记录不存在')

    if appointment.slot_id != slot.slot_id:
        raise BookingError('预约信息已发生变化，请刷新后重试')

    # 5. 校验预约状态和日期
    allowed_status = ('预约', '已取号') if admin_actor else ('预约',)
    if appointment.status not in allowed_status:
        raise BookingError('当前预约状态不允许取消')

    today = timezone.localdate()
    if appointment.visit_date < today:
        raise BookingError('该预约已过期（就诊日期 %s），不能取消'
                           % appointment.visit_date.strftime('%Y-%m-%d'))
    if appointment.visit_date == today and not admin_actor:
        raise BookingError('就诊当天或过期预约不能在线取消')
    if admin_actor and is_visit_ended(appointment.visit_date, appointment.period):
        raise BookingError('该预约的时段已结束（%s %s），不能取消'
                           % (appointment.visit_date.strftime('%Y-%m-%d'),
                              period_label(appointment.period)))

    # 6. 校验号源数量
    if (
        slot.booked_qty <= 0
        or slot.remaining_quota >= slot.total_quota
        or slot.booked_qty + slot.remaining_quota != slot.total_quota
    ):
        raise BookingError('号源数量异常，请联系管理员')

    # 7. 更新预约状态
    appointment.status = '已取消'
    appointment.cancel_time = timezone.now()
    appointment.save(update_fields=[
        'status',
        'cancel_time'
    ])

    # 8. 恢复号源数量
    slot.booked_qty -= 1
    slot.remaining_quota += 1
    slot.save(update_fields=[
        'booked_qty',
        'remaining_quota'
    ])

    # 9. 记录取消预约日志（管理员代操作时记到管理员名下）
    if admin_actor:
        write_log(
            admin_actor,
            '管理员',
            '管理员代取消预约',
            target_type='appointment',
            target_id=appointment.appointment_id
        )
    else:
        write_log(
            patient_id,
            '患者',
            '取消预约',
            target_type='appointment',
            target_id=appointment.appointment_id
        )

    return appointment


@transaction.atomic
def reschedule_appointment(patient_id, appointment_id, new_slot_id, admin_actor=None):
    """修改预约：取消原预约，创建新预约。

    复用已测过的 cancel_appointment 与 create_appointment；外层事务保证
    新预约创建失败时，旧预约的取消与号源恢复一并回滚，原预约仍然有效。

    admin_actor 为管理员 user_id 时进入「代改约」口径：就诊当天可改、已取号可改、
    患者账号停用可改；早于今天、或当天但该时段已结束的预约拒绝，日志记到管理员名下。
    """

    # 1. 校验患者身份
    if not admin_actor:
        if not SysUser.objects.filter(
            user_id=patient_id,
            role_type=1,
            status=1
        ).exists():
            raise BookingError('患者账号无效或已停用')

    # 2. 查询原预约
    old_record = Appointment.objects.filter(
        appointment_id=appointment_id,
        patient_id=patient_id
    ).first()

    if not old_record:
        raise BookingError('原预约不存在或无权操作')

    old_slot_id = old_record.slot_id
    if old_slot_id == new_slot_id:
        raise BookingError('请选择不同的预约号源')

    # 3. 按固定顺序锁定新旧号源
    slot_ids = sorted([old_slot_id, new_slot_id])
    slots = list(
        ScheduleSlot.objects.select_for_update().filter(
            slot_id__in=slot_ids
        ).order_by('slot_id')
    )

    if len(slots) != 2:
        raise BookingError('原号源或新号源不存在')

    # 4. 锁定原预约，重新校验
    old_appointment = (
        Appointment.objects.select_for_update().filter(
            appointment_id=appointment_id,
            patient_id=patient_id
        ).first()
    )

    if not old_appointment:
        raise BookingError('原预约不存在')

    if old_appointment.slot_id != old_slot_id:
        raise BookingError('预约信息已变化，请刷新后重试')

    allowed_status = ('预约', '已取号') if admin_actor else ('预约',)
    if old_appointment.status not in allowed_status:
        raise BookingError('当前预约状态不允许改约')

    today = timezone.localdate()
    if old_appointment.visit_date < today:
        raise BookingError('该预约已过期（就诊日期 %s），不能改约'
                           % old_appointment.visit_date.strftime('%Y-%m-%d'))
    if old_appointment.visit_date == today and not admin_actor:
        raise BookingError('就诊当天或过期预约不能改约')
    if admin_actor and is_visit_ended(old_appointment.visit_date,
                                      old_appointment.period):
        raise BookingError('该预约的时段已结束（%s %s），不能改约'
                           % (old_appointment.visit_date.strftime('%Y-%m-%d'),
                              period_label(old_appointment.period)))

    # 5. 取消旧预约，恢复原号源
    cancel_appointment(
        patient_id=patient_id,
        appointment_id=appointment_id,
        admin_actor=admin_actor
    )

    # 6. 创建新预约，扣减新号源
    new_appointment = create_appointment(
        patient_id=patient_id,
        slot_id=new_slot_id,
        admin_mode=bool(admin_actor)
    )

    # 7. 写入改约日志（管理员代操作时记到管理员名下）
    if admin_actor:
        write_log(
            admin_actor,
            '管理员',
            '管理员代改约',
            target_type='appointment',
            target_id=new_appointment.appointment_id
        )
    else:
        write_log(
            patient_id,
            '患者',
            '修改预约',
            target_type='appointment',
            target_id=new_appointment.appointment_id
        )

    return new_appointment
