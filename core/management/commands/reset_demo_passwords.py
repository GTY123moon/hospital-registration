# -*- coding: utf-8 -*-
"""仅用于本地/演示库：把演示账号重置为统一初始密码并生成独立盐哈希。

安全闸门：
- 必须显式传 --confirm-local-demo；
- 数据库名必须是 hospital_registration；
- 默认要求 settings.DEBUG=True；生产环境需额外设置
  ALLOW_DEMO_PASSWORD_RESET=1 且明确知道后果（仍不建议在线上执行）。
不会在启动时自动运行，也不是万能密码；用户改密后以新哈希为准。
"""

import os

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from core.models import SysUser
from core.account_security import hash_password, validate_password_strength


class Command(BaseCommand):
    help = '把演示库账号重置为统一初始密码（默认 demo123456）'

    def add_arguments(self, parser):
        parser.add_argument('--confirm-local-demo', action='store_true',
                            help='确认当前是本地演示环境')
        parser.add_argument('--password', default='demo123456',
                            help='初始演示密码，默认 demo123456')
        parser.add_argument('--role', type=int, choices=[0, 1, 2],
                            help='只重置指定角色：0管理员/1患者/2医生；默认全部')

    def handle(self, *args, **options):
        if not options['confirm_local_demo']:
            raise CommandError('缺少 --confirm-local-demo，已取消（不会自动重置）。')

        db_name = settings.DATABASES['default'].get('NAME')
        if db_name != 'hospital_registration':
            raise CommandError(f'当前数据库为 {db_name!r}，不是 hospital_registration，已取消。')

        if not settings.DEBUG and os.environ.get('ALLOW_DEMO_PASSWORD_RESET') != '1':
            raise CommandError(
                'DEBUG=False 且未设置 ALLOW_DEMO_PASSWORD_RESET=1；'
                '为避免误重置生产密码，已取消。')

        password = options['password']
        err = validate_password_strength(password)
        if err:
            raise CommandError('演示密码不符合强度要求：' + err)

        qs = SysUser.objects.all().order_by('user_id')
        if options['role'] is not None:
            qs = qs.filter(role_type=options['role'])

        total = qs.count()
        for user in qs.iterator():
            # 每次调用 make_password 都使用独立随机盐。
            user.password = hash_password(password)
            user.save(update_fields=['password'])

        self.stdout.write(self.style.SUCCESS(
            f'已重置 {total} 个账号的密码哈希；初始密码：{password}。'
            '用户自行修改后该初始密码立即失效。'))
