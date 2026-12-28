# -*- coding: utf-8 -*-
"""挂号时段相关模板过滤器。"""

from django import template

from core.schedule_utils import period_label, period_time

register = template.Library()


@register.filter(name='period_label')
def _period_label(value):
    """上午 -> 上午 08:00–12:00；具体区间原样美化。"""
    return period_label(value)


@register.filter(name='period_time')
def _period_time(value):
    """只返回时间区间：上午 -> 08:00–12:00。"""
    return period_time(value)
