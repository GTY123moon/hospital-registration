# -*- coding: utf-8 -*-
"""手机扫码自助取号页面（无需登录管理员/患者会话）。

token 是该笔预约的签名授权凭证；GET 只展示，不修改数据库，POST 才取号。
"""

from django.shortcuts import render

from core.checkin_service import (
    CheckinError, get_appointment_by_token, confirm_checkin,
    _ensure_can_checkin,
)
from core.schedule_utils import period_label
from core.models import SysUser


def _mask_name(name):
    name = (name or '').strip()
    if len(name) <= 1:
        return name
    return name[0] + '*' * (len(name) - 1)


def _appt_context(appointment):
    if appointment is None:
        return {}
    patient_name = SysUser.objects.filter(user_id=appointment.patient_id).values_list('name', flat=True).first()
    doctor_name = SysUser.objects.filter(user_id=appointment.doctor_id).values_list('name', flat=True).first()
    return {
        'masked_name': _mask_name(patient_name or ''),
        'dept_name': appointment.dept.dept_name if appointment.dept_id else '',
        'doctor_name': doctor_name or '',
        'visit_date': appointment.visit_date,
        'period_text': period_label(appointment.period),
        'reg_type': appointment.reg_type,
        'queue_no': appointment.queue_no,
        'status': appointment.status,
        'order_no': appointment.order_no,
    }


def checkin_page(request, token):
    context = {'token': token, 'mode': 'confirm', 'error_message': ''}

    if request.method == 'POST':
        try:
            appointment, changed = confirm_checkin(token)
        except CheckinError as exc:
            context.update(mode='error', error_message=str(exc), error_code=exc.code)
            try:
                appointment = get_appointment_by_token(token)
            except CheckinError:
                appointment = None
        else:
            context.update(mode='success', changed=changed)
    else:
        appointment = None
        try:
            appointment = get_appointment_by_token(token)
            if appointment.status == '已取号':
                context['mode'] = 'already'
            else:
                _ensure_can_checkin(appointment)
                context['mode'] = 'confirm'
        except CheckinError as exc:
            context.update(mode='error', error_message=str(exc), error_code=exc.code)

    context.update(_appt_context(appointment))
    return render(request, 'accounts/checkin.html', context)
