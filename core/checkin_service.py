# -*- coding: utf-8 -*-
"""患者扫码自助取号领域服务。

二维码 token 使用 Django 签名，不暴露可猜测的自增预约 ID；取号只允许 POST
确认，GET 仅展示信息。取号不重新分配序号、不再次扣减号源、不产生费用。
"""

from django.core import signing
from django.db import transaction
from django.utils import timezone

from core.models import Appointment, ScheduleSlot
from core.log_service import write_log
from core.schedule_utils import checkin_window_state, is_visit_ended


CHECKIN_SALT = 'hospital.self-checkin.v1'


class CheckinError(Exception):
    """取号业务异常，code 供手机端展示对应提示。"""

    def __init__(self, message, code='invalid'):
        super().__init__(message)
        self.code = code


def make_checkin_token(appointment):
    """生成绑定预约 ID 与单号的签名令牌；改约/取消后状态校验仍会失效。"""
    return signing.dumps(
        {'aid': appointment.appointment_id, 'ord': appointment.order_no},
        salt=CHECKIN_SALT,
    )


def parse_checkin_token(token):
    try:
        data = signing.loads(token, salt=CHECKIN_SALT, max_age=60 * 60 * 24 * 30)
    except signing.SignatureExpired:
        raise CheckinError('二维码已过期，请在“我的预约”中重新打开二维码。', 'expired')
    except signing.BadSignature:
        raise CheckinError('二维码无效或已失效。', 'invalid')
    if not isinstance(data, dict) or 'aid' not in data:
        raise CheckinError('二维码内容无效。', 'invalid')
    return data


def get_appointment_by_token(token):
    data = parse_checkin_token(token)
    appointment = Appointment.objects.select_related(
        'patient', 'doctor', 'dept', 'slot'
    ).filter(appointment_id=data['aid']).first()
    if not appointment or appointment.order_no != data.get('ord'):
        raise CheckinError('预约不存在或二维码已随改约失效。', 'invalid')
    return appointment


def _ensure_can_checkin(appointment, now=None):
    """返回当前可展示状态；不可取号时抛 CheckinError。已取号走幂等返回。"""
    now = now or timezone.now()

    if appointment.status == '已取号':
        return 'already'
    if appointment.status == '已取消':
        raise CheckinError('该预约已取消，无法取号。', 'cancelled')
    if appointment.status == '已就诊':
        raise CheckinError('该预约已完成就诊，无需再次取号。', 'finished')
    if appointment.status == '爽约':
        raise CheckinError('该预约已按爽约处理，无法取号。', 'noshow')
    if appointment.status != '预约':
        raise CheckinError('当前预约状态不允许取号。', 'invalid_status')

    slot = appointment.slot
    if slot is None or slot.status != 1:
        raise CheckinError('对应排班已停诊，无法自助取号，请联系门诊服务台。', 'stopped')

    window = checkin_window_state(appointment.visit_date, appointment.period, now=now)
    if window == 'too_early':
        raise CheckinError('尚未到取号时间，请在就诊时段开始前 30 分钟内扫码取号。', 'too_early')
    if window == 'ended' or is_visit_ended(appointment.visit_date, appointment.period, now=now):
        raise CheckinError('预约时段已结束，无法自助取号；如需帮助请联系门诊服务台。', 'expired')

    # 已有另一笔已取号且尚未结束的现场就诊时，不能办理下一次取号。
    busy = Appointment.objects.filter(
        patient_id=appointment.patient_id,
        status='已取号',
    ).exclude(appointment_id=appointment.appointment_id)
    for other in busy:
        if not is_visit_ended(other.visit_date, other.period, now=now):
            raise CheckinError(
                '您还有一笔尚未完成的现场就诊（%s %s），完成接诊后再取下一个号。'
                % (other.visit_date.strftime('%m月%d日'), other.period),
                'busy',
            )
    return 'open'


@transaction.atomic
def confirm_checkin(token):
    """确认取号。返回 (appointment, changed)；重复扫码时 changed=False。"""
    appointment = get_appointment_by_token(token)

    # 锁定预约与号源行，保证并发点击/重复扫码不重复写状态。
    locked_slot = ScheduleSlot.objects.select_for_update().filter(
        slot_id=appointment.slot_id
    ).first()
    locked = Appointment.objects.select_for_update().filter(
        appointment_id=appointment.appointment_id
    ).first()
    if locked is None or locked_slot is None:
        raise CheckinError('预约或号源不存在。', 'invalid')

    # 刷新关联状态（可能在打开页面后被取消/改约）。
    locked.refresh_from_db(fields=['status', 'checkin_time', 'order_no', 'slot_id'])
    appointment = locked
    appointment.slot = locked_slot

    state = _ensure_can_checkin(appointment)
    if state == 'already':
        return appointment, False

    appointment.status = '已取号'
    appointment.checkin_time = timezone.now()
    appointment.save(update_fields=['status', 'checkin_time'])

    write_log(
        appointment.patient_id,
        '患者',
        '自助取号',
        target_type='appointment',
        target_id=appointment.appointment_id,
    )
    return appointment, True
