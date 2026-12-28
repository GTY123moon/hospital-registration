"""操作日志写入服务（core）。

关键动作（登录、注册、挂号、改约、取消、账号开通、资料修改、排班调整等）统一在这里
落 operation_log，保证按日志号可回溯；AI 不作为操作人写日志。
"""

from django.utils import timezone

from core.models import OperationLog


def write_log(operator_id, operator_type, action, target_type=None, target_id=None):
    """写一条操作日志。operator_id 为空（未登录匿名）时不记录。"""
    if operator_id is None:
        return None
    return OperationLog.objects.create(
        operator_id=operator_id,
        operator_type=operator_type,
        action=action,
        target_type=target_type,
        target_id=target_id,
        created_at=timezone.now(),
    )
