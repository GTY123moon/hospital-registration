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
    notify_schedule_changed       管理员改排班：通知当事医生 + 该号源预约患者
    notify_slot_added             管理员新增号源：通知当事医生
    notify_booking_created        患者预约成功：通知患者本人 + 当事医生
    notify_patient_cancelled      患者自助取消：通知当事医生
    notify_patient_rescheduled    患者自助改约：通知原时段与新时段的医生
    notify_audit_result           医生注册审核结果（通过 / 驳回）：通知该医生
    notify_account_status         管理员停用 / 启用账号：通知本人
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
CATEGORY_ADJUST = '排班调整'
CATEGORY_BOOK = '预约通知'
CATEGORY_AUDIT = '审核通知'
CATEGORY_ACCOUNT = '账号通知'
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


def notify_schedule_changed(slot, appointments, old, new):
    """改排班：通知当事医生与仍有效预约的患者，文案统一写成「原时段 → 新时段」。

    old / new 均为 dict，键为 when（2026-12-31 上午 08:00–12:00）、doctor_id、
    doctor_name、dept_name、reg_type；由调用方在改排班前拍好旧快照、改完后传新值。
    医生被换人时分别通知原医生（已移交）与新医生（新增排班）。
    """
    sent = 0
    old_when, new_when = old['when'], new['when']
    old_doctor_id = old.get('doctor_id')
    new_doctor_id = new.get('doctor_id')
    counted = len(appointments)

    if old_doctor_id and new_doctor_id and old_doctor_id != new_doctor_id:
        if push(old_doctor_id, ROLE_DOCTOR, CATEGORY_ADJUST,
                '排班调整：%s 已移交' % old_when,
                '您 %s 的%s门诊（%s）已由门诊管理员移交给 %s 医生，'
                '新安排为 %s · %s（%s）。原时段 %d 位已预约患者已同步调整。'
                % (old_when, old.get('reg_type') or '普通', old['dept_name'],
                   new.get('doctor_name') or '其他医生', new_when,
                   new.get('doctor_name') or '其他医生', new['dept_name'],
                   counted),
                ref_type='slot', ref_id=slot.slot_id):
            sent += 1
        if push(new_doctor_id, ROLE_DOCTOR, CATEGORY_ADJUST,
                '排班调整：新增 %s' % new_when,
                '原 %s · %s 医生（%s）的%s门诊已移交给您，新安排为 %s · %s（%s），'
                '该时段现有 %d 位患者预约，请按新排班出诊。'
                % (old_when, old.get('doctor_name') or '其他医生',
                   old['dept_name'], old.get('reg_type') or '普通',
                   new_when, new['dept_name'], new.get('reg_type') or '普通',
                   counted),
                ref_type='slot', ref_id=slot.slot_id):
            sent += 1
    elif new_doctor_id:
        if push(new_doctor_id, ROLE_DOCTOR, CATEGORY_ADJUST,
                '排班调整：%s → %s' % (old_when, new_when),
                '您 %s 的%s门诊（%s）已由门诊管理员调整为 %s · %s（%s）。'
                '该时段 %d 位已预约患者已同步收到调整通知。'
                % (old_when, old.get('reg_type') or '普通', old['dept_name'],
                   new_when, new['dept_name'], new.get('reg_type') or '普通',
                   counted),
                ref_type='slot', ref_id=slot.slot_id):
            sent += 1

    for appt in appointments:
        push(
            appt.patient_id, ROLE_PATIENT, CATEGORY_ADJUST,
            '就诊安排调整：%s → %s' % (old_when, new_when),
            '您预约的 %s · %s 医生 %s（预约单号 %s，就诊序号 %s）已调整为 '
            '%s · %s 医生 %s，原预约继续有效，请按新时间到院。'
            % (old['dept_name'], old.get('doctor_name') or '医生', old_when,
               appt.order_no, appt.queue_no if appt.queue_no is not None else '--',
               new['dept_name'], new.get('doctor_name') or '医生', new_when),
            ref_type='appointment', ref_id=appt.appointment_id,
        )
        sent += 1
    return sent


def notify_slot_added(slot, dept_name):
    """新增号源：提醒当事医生有新排班要出诊（新号源还没有患者，患者侧不通知）。"""
    when = _slot_time_text(slot.work_date, slot.period)
    return push(
        slot.doctor_id, ROLE_DOCTOR, CATEGORY_ADJUST,
        '排班调整：新增 %s' % when,
        '门诊管理员为您新增 %s 的%s门诊（%s），放号 %s 个，挂号费 %s 元，'
        '请按新排班出诊。'
        % (when, dept_name, slot.reg_type or '普通', slot.total_quota, slot.fee),
        ref_type='slot', ref_id=slot.slot_id,
    )


def notify_booking_created(appt, dept_name, doctor_name, patient_name):
    """预约成功：患者收到确认与到院提示，当事医生收到新预约提醒。"""
    when = _slot_time_text(appt.visit_date, appt.period)
    queue_no = appt.queue_no if appt.queue_no is not None else '--'
    sent = 0
    if push(appt.patient_id, ROLE_PATIENT, CATEGORY_BOOK,
            '预约成功：%s' % when,
            '您已成功预约 %s · %s 医生 %s 的号源（预约单号 %s，就诊序号 %s，'
            '挂号费 %s 元），请携带身份证按预约时段到院。'
            '如需取消或改约，请在就诊日前到「我的预约」操作。'
            % (dept_name, doctor_name, when, appt.order_no, queue_no, appt.fee),
            ref_type='appointment', ref_id=appt.appointment_id):
        sent += 1
    if push(appt.doctor_id, ROLE_DOCTOR, CATEGORY_BOOK,
            '新预约：%s' % when,
            '患者 %s 已预约您 %s 的%s门诊（预约单号 %s，就诊序号 %s）。'
            % (patient_name, when, dept_name, appt.order_no, queue_no),
            ref_type='appointment', ref_id=appt.appointment_id):
        sent += 1
    return sent


def notify_patient_cancelled(appt, dept_name, doctor_name, patient_name):
    """患者自助取消：通知当事医生号源已释放（医生端由此知道有人退号）。"""
    when = _slot_time_text(appt.visit_date, appt.period)
    return push(
        appt.doctor_id, ROLE_DOCTOR, CATEGORY_CANCEL,
        '患者取消预约：%s' % when,
        '患者 %s 已取消 %s 的预约（预约单号 %s，就诊序号 %s），'
        '该号源已释放回号池。' % (patient_name, when, appt.order_no,
                                appt.queue_no if appt.queue_no is not None else '--'),
        ref_type='appointment', ref_id=appt.appointment_id,
    )


def notify_patient_rescheduled(old_appt, new_appt, patient_name,
                               old_dept_name, old_doctor_name,
                               new_dept_name, new_doctor_name):
    """患者自助改约：原时段的医生收到「号已释放」，新时段的医生收到「新增预约」。"""
    old_when = _slot_time_text(old_appt.visit_date, old_appt.period)
    new_when = _slot_time_text(new_appt.visit_date, new_appt.period)
    sent = 0
    if push(old_appt.doctor_id, ROLE_DOCTOR, CATEGORY_CHANGE,
            '患者改约：原 %s 已释放' % old_when,
            '患者 %s 已把 %s 的预约（原预约单号 %s，就诊序号 %s）改到 %s · %s 医生 %s，'
            '原号源已释放回号池。'
            % (patient_name, old_when, old_appt.order_no,
               old_appt.queue_no if old_appt.queue_no is not None else '--',
               new_dept_name, new_doctor_name, new_when),
            ref_type='appointment', ref_id=old_appt.appointment_id):
        sent += 1
    if new_appt.doctor_id != old_appt.doctor_id:
        if push(new_appt.doctor_id, ROLE_DOCTOR, CATEGORY_CHANGE,
                '患者改约到您的号源：%s' % new_when,
                '患者 %s 已改约到您 %s 的号源（新预约单号 %s，就诊序号 %s），'
                '原预约 %s · %s 医生 %s 已释放。'
                % (patient_name, new_when, new_appt.order_no,
                   new_appt.queue_no if new_appt.queue_no is not None else '--',
                   old_dept_name, old_doctor_name, old_when),
                ref_type='appointment', ref_id=new_appt.appointment_id):
            sent += 1
    return sent


def notify_audit_result(doctor_id, approved, note='', dept_name=''):
    """医生注册审核结果：通过＝账号启用可排班接诊；驳回＝写清理由、账号仍停用。"""
    if approved:
        extra = '所属科室：%s。' % dept_name if dept_name else ''
        return push(doctor_id, ROLE_DOCTOR, CATEGORY_AUDIT,
                    '审核通知：注册审核已通过，账号已启用',
                    '您的医师注册审核已通过，账号状态已由停用改为启用，'
                    '可以正常排班与接诊。%s' % extra,
                    ref_type='doctor', ref_id=doctor_id)
    return push(doctor_id, ROLE_DOCTOR, CATEGORY_AUDIT,
                '审核通知：注册审核未通过',
                '您的医师注册审核未通过，理由：%s。账号仍为停用状态，'
                '请按理由修改资料后联系门诊管理员重新提交审核。'
                % (note or '未填写理由'),
                ref_type='doctor', ref_id=doctor_id)


def notify_account_status(user_id, role_type, enabled, operator='门诊管理员'):
    """管理员停用 / 启用账号：通知本人，停用期间仍可登录查看消息。"""
    if enabled:
        return push(user_id, role_type, CATEGORY_ACCOUNT,
                    '账号通知：账号已启用',
                    '%s已启用您的账号，现在可以正常登录并办理业务。' % operator,
                    ref_type='sys_user', ref_id=user_id)
    return push(user_id, role_type, CATEGORY_ACCOUNT,
                '账号通知：账号已停用',
                '%s已停用您的账号。停用期间您仍可登录本系统查看消息，'
                '但无法办理预约、接诊等业务，如需恢复请联系管理员。' % operator,
                ref_type='sys_user', ref_id=user_id)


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
