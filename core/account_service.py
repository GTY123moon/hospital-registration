# -*- coding: utf-8 -*-
"""账号自助操作公共服务：本人修改密码。"""

from core.account_security import (
    verify_password, validate_password_strength, hash_password, ROLE_NAMES,
)
from core.log_service import write_log


class AccountError(Exception):
    """账号操作业务异常。"""


def change_own_password(user, old_password, new_password, confirm_password):
    """校验原密码、新密码强度与确认密码，保存哈希并写日志（不记录密码）。

    成功后调用方应清空会话并引导重新登录。
    """
    if not user or not getattr(user, 'user_id', None):
        raise AccountError('登录状态已失效，请重新登录')

    if not verify_password(old_password, user.password):
        raise AccountError('原密码不正确')

    strength_error = validate_password_strength(new_password)
    if strength_error:
        raise AccountError(strength_error)

    if new_password != confirm_password:
        raise AccountError('两次输入的新密码不一致')

    if verify_password(new_password, user.password):
        raise AccountError('新密码不能与原密码相同')

    user.password = hash_password(new_password)
    user.save(update_fields=['password'])

    role_cn = ROLE_NAMES.get(user.role_type, '用户')
    write_log(
        user.user_id, role_cn, '修改密码',
        target_type='sys_user', target_id=user.user_id,
    )
    return True
