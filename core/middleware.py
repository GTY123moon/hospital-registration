# -*- coding: utf-8 -*-
"""停用账号访问闸门：停用的医生 / 患者仍能登录，但只能看站内消息与退出。

背景口径：
- 医生自助注册后 sys_user.status = 0（停用），等管理员审核通过才置 1；
- 管理员在「账号管理」里停用某人时也是 status = 0；
- 为了让被停用、被审核的人能收到并看到站内消息，登录不再拦停用账号，
  改由本中间件把业务页面挡回「消息」页，并在消息页顶部给出提示。

放行范围：
- 两端消息页、退出登录、身份选择页、静态资源；
- 审核未通过（待审核 / 已驳回）的医生整体不拦：工作台本就是审核状态页，
  接诊页面由 doctor.audit_approved_required 弹回工作台并提示审核状态。
- 管理员不在本闸门范围内（管理员停用即不能登录）。
"""

from django.http import HttpResponseRedirect
from django.urls import reverse

from core.models import Doctor, SysUser

ROLE_ADMIN, ROLE_PATIENT, ROLE_DOCTOR = 0, 1, 2

# 任何情况下对停用账号放行的路径（前缀匹配）
ALLOW_PREFIXES = ('/static/', '/media/', '/favicon.ico')
ALLOW_PATHS = (
    '/accounts/messages/',
    '/doctor/messages/',
    '/accounts/logout/',
    '/accounts/role/',
)


def _session_identity(request):
    """从会话取 (user_id, role_type)，与各端登录守卫的判定顺序保持一致。"""
    session = request.session
    role_type = session.get('role_type')

    if role_type == 1 and isinstance(session.get('patient_id'), int):
        return session.get('patient_id'), ROLE_PATIENT

    doctor_id = session.get('staff_doctor_id')
    if doctor_id is None and role_type == 2:
        doctor_id = session.get('staff_id')
    if isinstance(doctor_id, int):
        return doctor_id, ROLE_DOCTOR

    admin_id = session.get('staff_admin_id')
    if admin_id is None and role_type == 0:
        admin_id = session.get('staff_id')
    if isinstance(admin_id, int):
        return admin_id, ROLE_ADMIN

    return None, None


def _audit_state(user_id):
    """医生审核状态；历史医生没有该列值时按「已通过」处理。"""
    doctor = Doctor.objects.filter(doctor_id=user_id).first()
    if doctor is None:
        return '已通过'
    return getattr(doctor, 'audit_status', '已通过') or '已通过'


class DisabledAccountGate:
    """停用账号只放行消息相关页面，其余请求 302 回消息页并带 limited 标记。"""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        gate = self._check(request)
        if gate is not None:
            return gate
        return self.get_response(request)

    def _check(self, request):
        """返回需要拦下的重定向响应；无需拦截时返回 None。"""
        uid, role_type = _session_identity(request)
        if uid is None or role_type == ROLE_ADMIN:
            return None
        user = SysUser.objects.filter(user_id=uid).first()
        if user is None or user.status == 1:
            return None

        # 待审核 / 已驳回的医生：整条链路交给 doctor.audit_approved_required 处理，
        # 让工作台正常显示审核状态，业务页提示「审核通过后才能接诊」
        if role_type == ROLE_DOCTOR and _audit_state(uid) != '已通过':
            return None

        path = request.path
        if path.startswith(ALLOW_PREFIXES) or path in ALLOW_PATHS:
            return None

        target = (reverse('doctor:messages') if role_type == ROLE_DOCTOR
                  else reverse('accounts:messages'))
        return HttpResponseRedirect(target + '?limited=1')
