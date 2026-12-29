# -*- coding: utf-8 -*-
"""就诊时段的展示、选项与校验工具。

历史号源的 ``period`` 只存半天（``上午`` / ``下午``），本模块把它映射成
更具体的接诊时间区间用于展示；新排班也允许直接存具体区间
``HH:MM-HH:MM``（例如 ``08:30-09:00``）。

注意：一个号源行仍是一个库存单元（total/remaining），具体时段只是更细的
排班标签，不会把历史半天号源拆成多个半小时库存。
"""

import re

from django.utils import timezone

# 半天门诊的标准接诊区间（仅用于展示）
HALF_DAY_RANGES = {
    '上午': '08:00–12:00',
    '下午': '14:00–17:30',
}

# 号源列表筛选用的粗粒度选项
PERIOD_FILTERS = ['上午', '下午']

_RANGE_RE = re.compile(
    r'^([01]\d|2[0-3]):([0-5]\d)-([01]\d|2[0-3]):([0-5]\d)$'
)


def _half_hour_slots(start_hour, start_minute, end_hour, end_minute):
    """生成左闭右开的半小时时段标签，如 08:00-08:30。"""
    result = []
    total = start_hour * 60 + start_minute
    end_total = end_hour * 60 + end_minute
    while total < end_total:
        nxt = min(total + 30, end_total)
        result.append('%02d:%02d-%02d:%02d' % (
            total // 60, total % 60, nxt // 60, nxt % 60
        ))
        total = nxt
    return result


MORNING_SLOTS = _half_hour_slots(8, 0, 12, 0)
AFTERNOON_SLOTS = _half_hour_slots(14, 0, 17, 30)

# 管理员排班表单分组选项
PERIOD_FORM_GROUPS = [
    ('半天门诊', ['上午', '下午']),
    ('上午具体时段', MORNING_SLOTS),
    ('下午具体时段', AFTERNOON_SLOTS),
]

# 表单全部合法选项（含分组内的半天与半小时）
PERIOD_CHOICES = ['上午', '下午'] + MORNING_SLOTS + AFTERNOON_SLOTS


def is_valid_period(value):
    """period 允许为半天标签或合法的 HH:MM-HH:MM 区间。"""
    if not value:
        return False
    value = str(value).strip()
    if value in HALF_DAY_RANGES:
        return True
    match = _RANGE_RE.match(value)
    if not match:
        return False
    sh, sm, eh, em = (int(x) for x in match.groups())
    return (sh * 60 + sm) < (eh * 60 + em)


def period_time(period):
    """只返回时间区间：上午 -> 08:00–12:00；具体区间原样美化。"""
    if not period:
        return ''
    value = str(period).strip()
    if value in HALF_DAY_RANGES:
        return HALF_DAY_RANGES[value]
    if _RANGE_RE.match(value):
        return value.replace('-', '–')
    return value


def period_label(period):
    """返回带时段名的完整文案：上午 -> 上午 08:00–12:00。"""
    if not period:
        return ''
    value = str(period).strip()
    if value in HALF_DAY_RANGES:
        return '%s %s' % (value, HALF_DAY_RANGES[value])
    if _RANGE_RE.match(value):
        return value.replace('-', '–')
    return value


# 半天门诊的结束时刻（分钟），用于判断当天该时段是否已经结束
HALF_DAY_END_MINUTES = {'上午': 12 * 60, '下午': 17 * 60 + 30}


def period_end_minutes(period):
    """时段结束时间距 00:00 的分钟数；无法识别时返回 None。"""
    if not period:
        return None
    value = str(period).strip()
    if value in HALF_DAY_END_MINUTES:
        return HALF_DAY_END_MINUTES[value]
    match = _RANGE_RE.match(value)
    if match:
        end_hour, end_minute = int(match.group(3)), int(match.group(4))
        return end_hour * 60 + end_minute
    return None


def period_interval(period):
    """把时段转换为当天的 (开始分钟, 结束分钟)；无法识别返回 None。"""
    value = str(period or '').strip()
    if value == '上午':
        return 8 * 60, 12 * 60
    if value == '下午':
        # 与既有挂号截止口径保持一致：14:00 开诊、17:30 结束
        return 14 * 60, 17 * 60 + 30
    match = _RANGE_RE.match(value)
    if match:
        sh, sm, eh, em = (int(x) for x in match.groups())
        return sh * 60 + sm, eh * 60 + em
    return None


def periods_overlap(period_a, period_b):
    """同一日期的两个时段是否重叠。

    可解析为区间时按区间相交判断；无法解析的历史自由文本仅在完全相同时
    视为冲突，避免把上午/下午等不同粗粒度时段误判为重叠。
    """
    a = str(period_a or '').strip()
    b = str(period_b or '').strip()
    if not a or not b:
        return False
    if a == b:
        return True
    ia, ib = period_interval(a), period_interval(b)
    if ia is None or ib is None:
        return False
    return ia[0] < ib[1] and ib[0] < ia[1]


def checkin_window_state(visit_date, period, now=None, early_minutes=30):
    """返回现场取号时间状态：too_early / open / ended / unknown。

    开诊前 early_minutes 分钟允许取号；时段结束后不可再取号。
    日期早于今天直接 ended；未来日期 too_early；无法解析时段时当天按 open。
    """
    current = now or timezone.now()
    if timezone.is_aware(current):
        current = timezone.localtime(current)
    today = current.date()
    if visit_date < today:
        return 'ended'
    if visit_date > today:
        return 'too_early'
    interval = period_interval(period)
    if interval is None:
        return 'open'
    start, end = interval
    cur_min = current.hour * 60 + current.minute
    if cur_min > end:
        return 'ended'
    if cur_min < start - early_minutes:
        return 'too_early'
    return 'open'


def is_visit_ended(visit_date, period, now=None):
    """就诊日期 + 时段是否已经结束。

    早于今天一律算结束；当天按该时段的结束时刻判断（上午 12:00、下午 17:30，
    具体区间取区间终点）；时段无法识别时只按日期判断，不误伤当天单。
    """
    if not visit_date:
        return False
    current = now or timezone.now()
    if timezone.is_aware(current):
        current = timezone.localtime(current)
    today = current.date()
    if visit_date < today:
        return True
    if visit_date > today:
        return False
    end = period_end_minutes(period)
    if end is None:
        return False
    return current.hour * 60 + current.minute >= end
