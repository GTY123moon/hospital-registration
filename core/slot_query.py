"""可预约号源查询口径（core）。

供患者端挂号、AI 医生—时段推荐复用，避免各处各写一份过滤条件导致
“停诊 / 已过期 / 已满”的号源被当成可约候选。

统一口径（与 schedule_slot 字段定义一致）：
- schedule_slot.status = 1（0 为停诊）；
- schedule_slot.remaining_quota > 0（余量为 0 即已满，不可约）；
- schedule_slot.work_date >= 今天（过期时段不再放出）；
- 号源所属科室 department.status = 1（科室停诊则其号源一律不可约）。

待组内确认的边界：就诊当天、且该时段已经开始（如当天下午再挂上午的号）是否仍可约。
本函数默认保留当天全天，由调用方按需要再收窄；若最终口径改为“按时段判断”，
只需在此处加一条参数，不要让每个调用点各自实现。
"""

from django.utils import timezone

from core.models import ScheduleSlot


def available_slots(dept_id=None, doctor_id=None, date_from=None, date_to=None,
                    reg_type=None):
    """返回可预约的号源 QuerySet（已按统一口径过滤，可直接继续排序或切片）。"""
    qs = (ScheduleSlot.objects
          .select_related('doctor', 'dept')
          .filter(status=1,
                  remaining_quota__gt=0,
                  work_date__gte=timezone.localdate(),
                  dept__status=1))
    if dept_id:
        qs = qs.filter(dept_id=dept_id)
    if doctor_id:
        qs = qs.filter(doctor_id=doctor_id)
    if date_from:
        qs = qs.filter(work_date__gte=date_from)
    if date_to:
        qs = qs.filter(work_date__lte=date_to)
    if reg_type in ('普通', '专家'):
        qs = qs.filter(reg_type=reg_type)
    return qs
