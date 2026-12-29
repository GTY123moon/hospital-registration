# -*- coding: utf-8 -*-
"""统一三角色 8 位数字账号（1/2/3 号段），并让 admin.account 与登录账号一致。

只改 sys_user.phone / admin.account 登录字段，不重建人员、不改主键、
不改历史预约单号。默认 dry-run，加 --apply 才写库。
"""

from django.core.management.base import BaseCommand
from django.db import transaction

from core.models import SysUser, Admin
from core.account_security import validate_account, ROLE_ACCOUNT_PREFIX


class Command(BaseCommand):
    help = '规范化患者/医生/管理员登录账号（默认只预览）'

    def add_arguments(self, parser):
        parser.add_argument('--apply', action='store_true', help='实际写入修改')

    def handle(self, *args, **options):
        apply = options['apply']
        mapping = []
        used = set(SysUser.objects.exclude(phone__isnull=True).values_list('phone', flat=True))

        with transaction.atomic():
            for user in SysUser.objects.order_by('user_id'):
                err = validate_account(user.role_type, user.phone)
                if not err:
                    continue
                prefix = ROLE_ACCOUNT_PREFIX.get(user.role_type)
                if not prefix:
                    self.stderr.write(f'user_id={user.user_id} 未知角色 {user.role_type}，跳过')
                    continue
                new_phone = self._next_free(prefix, used)
                mapping.append((user.user_id, user.name, user.role_type, user.phone, new_phone, err))
                used.add(new_phone)
                if apply:
                    user.phone = new_phone
                    user.save(update_fields=['phone'])

            # admin.account 不是实际登录字段；统一镜像 sys_user.phone，消除双账号来源。
            admin_sync = []
            for admin in Admin.objects.select_related():
                user = SysUser.objects.filter(user_id=admin.admin_id).first()
                if user and admin.account != user.phone:
                    admin_sync.append((admin.admin_id, admin.account, user.phone))
                    if apply:
                        admin.account = user.phone
                        admin.save(update_fields=['account'])

            if not apply:
                transaction.set_rollback(True)

        self.stdout.write(self.style.SUCCESS(
            ('[APPLY] ' if apply else '[DRY-RUN] ') + f'需改号 {len(mapping)} 个，admin.account 同步 {len(admin_sync)} 个'))
        for uid, name, role, old, new, err in mapping:
            self.stdout.write(f'  user_id={uid} {name} role={role}: {old} -> {new}（{err}）')
        for aid, old, new in admin_sync:
            self.stdout.write(f'  admin_id={aid} account: {old} -> {new}')
        if not apply:
            self.stdout.write('确认无误后追加 --apply 执行。')

    @staticmethod
    def _next_free(prefix, used):
        # 现有规范号通常是 prefix+7 位顺序号；从 0000001 起找最小空位。
        for seq in range(1, 10_000_000):
            candidate = f'{prefix}{seq:07d}'
            if candidate not in used:
                return candidate
        raise RuntimeError('没有可用账号')
