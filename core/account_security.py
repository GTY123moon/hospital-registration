# -*- coding: utf-8 -*-
"""账号、密码与身份证的统一后端校验。

患者/医生/管理员注册、资料修改、管理员编辑账号、自助改密都复用这里的规则，
避免不同入口口径不一致。本系统只做课设模拟实名信息的格式与唯一性校验，
不接入公安实名认证接口。
"""

import re
from datetime import datetime

from django.contrib.auth.hashers import check_password, make_password


ROLE_ACCOUNT_PREFIX = {0: '3', 1: '1', 2: '2'}
ROLE_NAMES = {0: '管理员', 1: '患者', 2: '医生'}
ACCOUNT_RE = re.compile(r'^\d{8}$')
ID_CARD_RE = re.compile(r'^\d{17}[\dXx]$')
_ID_WEIGHTS = [7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2]
_ID_CHECK_MAP = '10X98765432'


def account_pattern(role_type):
    prefix = ROLE_ACCOUNT_PREFIX.get(int(role_type))
    if not prefix:
        return None
    return re.compile(r'^%s\d{7}$' % prefix)


def validate_account(role_type, account):
    """返回错误消息；合法返回 None。账号必须是对应角色号段的 8 位数字。"""
    account = (account or '').strip()
    if not account:
        return '账号不能为空'
    if not ACCOUNT_RE.match(account):
        return '账号必须是 8 位纯数字'
    pattern = account_pattern(role_type)
    if pattern is None:
        return '账号角色不合法'
    if not pattern.match(account):
        return '%s账号必须以 %s 开头且为 8 位数字' % (
            ROLE_NAMES.get(int(role_type), '该角色'),
            ROLE_ACCOUNT_PREFIX[int(role_type)],
        )
    return None


def validate_password_strength(password):
    """密码至少 8 位，且同时包含英文字母和数字。"""
    if password is None or password == '':
        return '密码不能为空'
    if len(password) < 8:
        return '密码长度至少为 8 位'
    if not re.search(r'[A-Za-z]', password):
        return '密码必须包含英文字母'
    if not re.search(r'\d', password):
        return '密码必须包含数字'
    return None


def hash_password(raw):
    """生成带独立盐的 Django PBKDF2 哈希。"""
    return make_password(raw)


def verify_password(raw, stored):
    """统一密码校验；只接受 Django 哈希，不再做明文比较。"""
    if not raw or not stored:
        return False
    try:
        return check_password(raw, stored)
    except (ValueError, TypeError):
        return False


def validate_id_card(id_card):
    """校验 18 位身份证的格式、出生日期与 GB11643 校验位。

    返回 (是否合法, 错误消息, 大写规范化号码)。
    """
    value = (id_card or '').strip().upper()
    if not value:
        return False, '身份证号不能为空', value
    if not ID_CARD_RE.match(value):
        return False, '身份证号必须为 18 位（末位可为 X）', value
    try:
        birth = datetime(int(value[6:10]), int(value[10:12]), int(value[12:14]))
    except ValueError:
        return False, '身份证中的出生日期无效', value
    if birth.date() > datetime.now().date():
        return False, '身份证中的出生日期不能晚于今天', value
    check = _ID_CHECK_MAP[sum(int(value[i]) * _ID_WEIGHTS[i] for i in range(17)) % 11]
    if check != value[17]:
        return False, '身份证校验位不正确', value
    return True, None, value


def correct_id_check_digit(id_card):
    """保留前 17 位，仅重算末位校验码；无法解析时返回 None。"""
    value = (id_card or '').strip().upper()
    if not re.match(r'^\d{17}', value):
        return None
    try:
        datetime(int(value[6:10]), int(value[10:12]), int(value[12:14]))
    except ValueError:
        return None
    check = _ID_CHECK_MAP[sum(int(value[i]) * _ID_WEIGHTS[i] for i in range(17)) % 11]
    return value[:17] + check
