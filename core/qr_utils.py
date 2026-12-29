# -*- coding: utf-8 -*-
"""预约二维码生成：二维码内容为手机可访问的签名取号 URL。"""

import base64
import io
from urllib.parse import urlparse, urlunparse

from django.conf import settings
from django.urls import reverse

from core.checkin_service import make_checkin_token


def checkin_path(token):
    return reverse('accounts:checkin', kwargs={'token': token})


def build_checkin_url(appointment, request=None):
    token = make_checkin_token(appointment)
    path = checkin_path(token)
    base = getattr(settings, 'CHECKIN_BASE_URL', '') or ''
    if base:
        return base.rstrip('/') + path
    if request is not None:
        absolute = request.build_absolute_uri(path)
        host = request.get_host().split(':')[0].lower()
        lan_ip = getattr(settings, 'LOCAL_LAN_IP', '') or ''
        if host in ('127.0.0.1', 'localhost', '[::1]') and lan_ip:
            parsed = urlparse(absolute)
            netloc = lan_ip
            if parsed.port:
                netloc = '%s:%s' % (lan_ip, parsed.port)
            return urlunparse(parsed._replace(netloc=netloc))
        return absolute
    return path


def qrcode_data_uri(url):
    """生成白底黑码 PNG 的 data URI，可直接放入 <img src>。"""
    import qrcode
    from qrcode.constants import ERROR_CORRECT_M

    qr = qrcode.QRCode(
        version=None,
        error_correction=ERROR_CORRECT_M,
        box_size=10,
        border=2,
    )
    qr.add_data(url)
    qr.make(fit=True)
    image = qr.make_image(fill_color='#111827', back_color='white')
    buffer = io.BytesIO()
    image.save(buffer, format='PNG')
    encoded = base64.b64encode(buffer.getvalue()).decode('ascii')
    return 'data:image/png;base64,' + encoded
