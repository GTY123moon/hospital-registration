# -*- coding: utf-8 -*-
"""站内消息服务：统一生成医生端 / 患者端「消息」页的通知。

设计口径：
- 消息只读表 sys_message，不改动任何业务表（号源、预约单、日志都不动）；
- 生成动作与业务写操作同处一个事务：通知失败不吞掉主流程异常，
  也不会因为通知成功而让业务回滚；
- 接收人一律按 sys_user.user_id 定位，role_type 仅用于页面口径区分；
- 文案只描述事实（停诊 / 恢复 / 取消 / 改约），不引导患者做系统外操作。

对外入口：
    push                    追加一条消息
    notify_slot_stopped     停诊：通知当事医生 + 该时段全部有效预约患者
    notify_slot_resumed     恢复出诊：同上
    notify_appointment_cancelled  管理员代取消：通知患者
    notify_appointment_rescheduled 管理员代改约：通知患者
    unread_count / recent / list_for / mark_all_read  页面取数与阅读状态
"""

from django.db import transaction
from django.utils import timezone

from core.models import SysMessage
from core.schedule_utils import period_label

CATEGORY_STOP = '停诊通知'
CATEGORY_RESUME = '恢复出诊'
CATEGORY_CANCEL = '取消通知'
CATEGORY_CHANGE = '改约通知'
CATEGORY_SYSTEM = '系统通知'

ROLE_ADMIN, ROLE_PATIENT, ROLE_DOCTOR = 0, 1, 2

# 占用号源且仍需要“到院”的预约状态：取消不退号，爽约已到诊日，均不再打扰
AFFECTED_STATUS = ('预约', '已取号')


def _slot_time_text(work_date, period):
    """2026-12-30 上午 -> 2026-12-30 上午 08:00–12:00"""
    return '%s %s' % (work_date.strftime('%Y-%m-%d'), period_label(period))


def push(user_id, role_type, category, title, content,
         ref_type=None, ref_id=None):
    """追加一条站内消息，返回消息对象（失败由调用方事务处理）。"""
    if not user_id:
        return None
    return SysMessage.objects.create(
        user_id=int(user_id),
        role_type=role_type,
        category=category,
        title=title[:100],
        content=content[:500],
        ref_type=ref_type,
        ref_id=ref_id,
        is_read=0,
        created_at=timezone.now(),
    )


def notify_slot_stopped(slot, doctor_name, dept_name, appointments):
    """停诊通知：医生一条（含受影响人数），每位有效预约患者一条。

    appointments 为已带 patient_id / order_no / queue_no 的预约单列表，
    由调用方先查好，避免服务层重复查询。
    """
    when = _slot_time_text(slot.work_date, slot.period)
    count = len(appointments)
    doctor_msg = push(
        slot.doctor_id, ROLE_DOCTOR, CATEGORY_STOP,
        '出诊安排停诊：%s' % when,
        '您 %s 的%s门诊（%s）已由门诊管理员停诊，该时段共有 %d 位患者预约。'
        '号源已关闭，请勿再按原安排出诊；如有需要请联系门诊办公室重新排班。'
        % (when, slot.reg_type or '普通', dept_name, count),
        ref_type='slot', ref_id=slot.slot_id,
    )
    for appt in appointments:
        push(
            appt.patient_id, ROLE_PATIENT, CATEGORY_STOP,
            '预约停诊：%s' % when,
            '您预约的 %s · %s 医生 %s（预约单号 %s，就诊序号 %s）已停诊。'
            '该号源已关闭，请到「预约挂号」重新选择号源，或到「我的预约」查看该单状态。'
            % (dept_name, doctor_name, when, appt.order_no,
               appt.queue_no if appt.queue_no is not None else '--'),
            ref_type='appointment', ref_id=appt.appointment_id,
        )
    return count + (1 if doctor_msg else 0)


def notify_slot_resumed(slot, doctor_name, dept_name, appointments):
    """恢复出诊：医生与已预约患者各收到一条恢复提醒。"""
    when = _slot_time_text(slot.work_date, slot.period)
    count = len(appointments)
    doctor_msg = push(
        slot.doctor_id, ROLE_DOCTOR, CATEGORY_RESUME,
        '恢复出诊：%s' % when,
        '您 %s 的%s门诊（%s）已恢复出诊，该时段现有 %d 位患者预约，'
        '请按原排班安排出诊。' % (when, slot.reg_type or '普通', dept_name, count),
        ref_type='slot', ref_id=slot.slot_id,
    )
    for appt in appointments:
        push(
            appt.patient_id, ROLE_PATIENT, CATEGORY_RESUME,
            '恢复出诊：%s' % when,
            '您预约的 %s · %s 医生 %s（预约单号 %s）已恢复出诊，'
            '请按原就诊时间到院。' % (dept_name, doctor_name, when, appt.order_no),
            ref_type='appointment', ref_id=appt.appointment_id,
        )
    return count + (1 if doctor_msg else 0)


def notify_appointment_cancelled(appt, dept_name, doctor_name, operator='门诊管理员'):
    """管理员代取消：通知患者号源已释放。"""
    when = _slot_time_text(appt.visit_date, appt.period)
    return push(
        appt.patient_id, ROLE_PATIENT, CATEGORY_CANCEL,
        '预约已取消：%s' % when,
        '您的预约单 %s（%s · %s 医生 %s）已由%s取消，该号源已释放回号池。'
        '如需就诊，请重新预约其他号源。'
        % (appt.order_no, dept_name, doctor_name, when, operator),
        ref_type='appointment', ref_id=appt.appointment_id,
    )


def notify_appointment_rescheduled(old_appt, new_appt, dept_name, doctor_name,
                                   operator='门诊管理员'):
    """管理员代改约：通知患者新旧就诊安排。"""
    old_when = _slot_time_text(old_appt.visit_date, old_appt.period)
    new_when = _slot_time_text(new_appt.visit_date, new_appt.period)
    return push(
        new_appt.patient_id, ROLE_PATIENT, CATEGORY_CHANGE,
        '预约已改约：%s' % new_when,
        '您的预约已由%s调整为 %s · %s 医生 %s，新预约单号 %s。'
        '原预约单 %s（%s）已释放。'
        % (operator, dept_name, doctor_name, new_when,
           new_appt.order_no, old_appt.order_no, old_when),
        ref_type='appointment', ref_id=new_appt.appointment_id,
    )


# --------------------------------------------------------------------------
# 页面取数
# --------------------------------------------------------------------------
def unread_count(user_id):
    if not user_id:
        return 0
    return SysMessage.objects.filter(user_id=user_id, is_read=0).count()


def _with_time_text(rows):
    """统一把 UTC 存储的 created_at 转成本地时间文案，模板直接取 time_text。"""
    for r in rows:
        dt = r.created_at
        if timezone.is_aware(dt):
            dt = timezone.localtime(dt)
        r.time_text = dt.strftime('%Y-%m-%d %H:%M')
        r.is_unread = (r.is_read == 0)
    return rows


def recent(user_id, limit=3):
    """弹窗预览用：最近若干条未读消息（已带 time_text / is_unread）。"""
    if not user_id:
        return []
    return _with_time_text(list(SysMessage.objects
                                .filter(user_id=user_id, is_read=0)
                                .order_by('-message_id')[:limit]))


def list_for(user_id, unread_only=False, limit=200):
    if not user_id:
        return []
    qs = SysMessage.objects.filter(user_id=user_id)
    if unread_only:
        qs = qs.filter(is_read=0)
    return _with_time_text(list(qs.order_by('-message_id')[:limit]))


def mark_all_read(user_id):
    if not user_id:
        return 0
    return SysMessage.objects.filter(user_id=user_id, is_read=0).update(is_read=1)


@transaction.atomic
def notify_in_transaction(**kwargs):
    """在业务事务内调用时使用，保证消息与业务同进同退。"""
    return push(**kwargs)
