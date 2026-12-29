# -*- coding: utf-8 -*-
"""医生端「消息」页：查看停诊、恢复出诊等站内通知。

口径：
- 消息由管理端动作生成（core.message_service），本模块只读不写业务数据；
- 打开消息页即把本人的未读消息置为已读，页面仍用「未读」标记区分本次新到的消息；
- 页面结构与医生端其它页保持一致（doc-page / doc-card / doc-tabs）。
"""

from django.shortcuts import render

from core.message_service import list_for, mark_all_read, unread_count
from core.models import SysMessage

from .views import _current_doctor, _doctor_brief, _doctor_session_id, doctor_required

FILTER_TABS = [
    ('all', '全部消息'),
    ('unread', '未读消息'),
]


def _decorate(rows):
    """统一时间文案与未读标记（取的是置已读之前的快照）。"""
    return rows


@doctor_required
def messages(request):
    doctor = _current_doctor(request)
    uid = _doctor_session_id(request)
    filter_key = request.GET.get('filter', '').strip()
    if filter_key not in ('all', 'unread'):
        filter_key = 'all'

    unread_before = unread_count(uid)
    total_count = SysMessage.objects.filter(user_id=uid).count()
    rows = _decorate(list_for(uid, unread_only=(filter_key == 'unread')))

    # 打开即视为已读：先取快照再置位
    mark_all_read(uid)

    counts = {'all': total_count, 'unread': unread_before}
    ctx = {
        'doctor': _doctor_brief(doctor) if doctor else {'name': ''},
        'rows': rows,
        'filter_key': filter_key,
        'tabs': [{'key': k, 'label': label, 'count': counts.get(k, 0)}
                 for k, label in FILTER_TABS],
        'notice_page': True,
        # 被管理员停用（status=0）的账号只能看消息，页头给出说明
        'limited': request.GET.get('limited') == '1',
    }
    return render(request, 'doctor/messages.html', ctx)
