# -*- coding: utf-8 -*-
"""模板上下文：向医生端 / 患者端页面注入站内消息角标与弹窗数据。

只读会话与 sys_message，不做任何写操作；管理员端不受影响（返回 0）。
"""

from django.urls import reverse

from core.message_service import recent, unread_count


def _current_receiver(request):
    """按登录槽位定位消息接收人（sys_user.user_id）。

    判定顺序与各端自己的登录守卫保持一致：
    患者看 role_type=1 + patient_id，医生看 staff_doctor_id（兼容旧 staff_id + role_type=2），
    管理员端不注入消息。同一浏览器先后登录过多种角色时，残留的管理员槽位
    不会把医生 / 患者端的消息角标误判为“无消息”。
    """
    session = request.session
    role_type = session.get('role_type')

    if role_type == 1 and session.get('patient_id') is not None:
        return session.get('patient_id'), 'accounts:messages'

    doctor_id = session.get('staff_doctor_id')
    if doctor_id is None and role_type == 2:
        doctor_id = session.get('staff_id')
    if doctor_id is not None:
        return doctor_id, 'doctor:messages'

    return None, None


def notices(request):
    uid, url_name = _current_receiver(request)
    if not uid:
        return {'notice_unread': 0, 'notice_preview': [], 'notice_uid': None,
                'notice_url': '', 'notice_latest_id': 0}
    count = unread_count(uid)
    preview = recent(uid, limit=3) if count else []
    return {
        'notice_unread': count,
        'notice_preview': preview,
        'notice_uid': uid,
        'notice_url': reverse(url_name) if url_name else '',
        'notice_latest_id': preview[0].message_id if preview else 0,
    }
