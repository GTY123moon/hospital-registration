"""公共预约挂号服务，由组长统一维护。

预约与取消的号源扣减 / 恢复逻辑集中在这里，患者端与后续管理员端改约、
取消都复用同一套实现，避免各端重复编写号源数量计算。
"""

from django.db import transaction
from django.db.models import Max
from django.utils import timezone

from core.models import (
    SysUser, Patient, Department,
    ScheduleSlot, Appointment
)
from core.log_service import write_log


class BookingError(Exception):
    """预约业务异常。"""
    pass


@transaction.atomic
def create_appointment(patient_id, slot_id, allow_today=False):
    """创建预约单，并同步扣减号源。

    整个过程在数据库事务内：生成预约单、扣减号源、写日志任一环节失败，
    事务整体回滚，避免出现预约失败却已扣除号源的情况。

    allow_today 仅供患者端“当日挂号”使用：默认 False 时保持原有口径
    （只能预约就诊日期晚于今天的号源），传 True 时额外放行当天号源。
    """

    # 1. 校验患者身份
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

    # 2. 锁定号源，防止并发超额预约
    slot = ScheduleSlot.objects.select_for_update().filter(
        slot_id=slot_id
    ).first()

    if not slot:
        raise BookingError('号源不存在')

    if slot.status != 1:
        raise BookingError('该排班已停诊')

    if slot.work_date <= timezone.localdate() and not (
        allow_today and slot.work_date == timezone.localdate()
    ):
        raise BookingError('该号源不在可预约日期范围内')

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

    # 4. 防止重复预约（已取消的历史记录不占用号源，可重新预约同一号源）
    if Appointment.objects.select_for_update().filter(
        patient_id=patient_id,
        slot_id=slot_id
    ).exclude(
        status='已取消'
    ).exists():
        raise BookingError('您已有该时段的预约记录')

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
def cancel_appointment(patient_id, appointment_id):
    """患者取消本人预约，并同步恢复号源。

    预约记录不删除、只回写状态为「已取消」，保留历史供统计与审计；
    事务内任一环节失败整体回滚，避免重复恢复号源。
    """

    # 1. 校验患者身份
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
    if appointment.status != '预约':
        raise BookingError('当前预约状态不允许取消')

    if appointment.visit_date <= timezone.localdate():
        raise BookingError('就诊当天或过期预约不能在线取消')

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

    # 9. 记录取消预约日志
    write_log(
        patient_id,
        '患者',
        '取消预约',
        target_type='appointment',
        target_id=appointment.appointment_id
    )

    return appointment


@transaction.atomic
def reschedule_appointment(patient_id, appointment_id, new_slot_id):
    """修改预约：取消原预约，创建新预约。

    复用已测过的 cancel_appointment 与 create_appointment；外层事务保证
    新预约创建失败时，旧预约的取消与号源恢复一并回滚，原预约仍然有效。
    """

    # 1. 校验患者身份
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

    if old_appointment.status != '预约':
        raise BookingError('当前预约状态不允许改约')

    if old_appointment.visit_date <= timezone.localdate():
        raise BookingError('就诊当天或过期预约不能改约')

    # 5. 取消旧预约，恢复原号源
    cancel_appointment(
        patient_id=patient_id,
        appointment_id=appointment_id
    )

    # 6. 创建新预约，扣减新号源
    new_appointment = create_appointment(
        patient_id=patient_id,
        slot_id=new_slot_id
    )

    # 7. 写入改约日志
    write_log(
        patient_id,
        '患者',
        '修改预约',
        target_type='appointment',
        target_id=new_appointment.appointment_id
    )

    return new_appointment
