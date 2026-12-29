# -*- coding: utf-8 -*-
"""把患者/医生身份证演示号重排为 1/2 开头的 18 位顺序号。

规则（按共享主键 user_id 升序，即登录账号顺序）：
- 患者：1 + 17 位顺序号，例如 100000000000000001；
- 医生：2 + 17 位顺序号，例如 200000000000000001。

默认只预览；加 --apply 才写库。医生表需先执行：
docs/sql/alter_doctor_id_card_20261229.sql
"""
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction

from core.models import Doctor, Patient, SysUser


def sequential_id_card(prefix, sequence):
    """生成 18 位演示身份证：1 位前缀 + 17 位顺序号。"""
    if prefix not in (1, 2):
        raise ValueError('身份证前缀只支持 1（患者）或 2（医生）')
    if sequence < 1 or sequence > 99999999999999999:
        raise ValueError('顺序号超出 18 位身份证容量')
    return '%d%017d' % (prefix, sequence)


class Command(BaseCommand):
    help = '按账号顺序生成患者 1 开头、医生 2 开头的 18 位演示身份证号。'

    def add_arguments(self, parser):
        parser.add_argument(
            '--apply', action='store_true',
            help='真正写入数据库；默认仅预览前 10 条和统计。',
        )

    def _doctor_column_exists(self):
        with connection.cursor() as cur:
            cur.execute(
                """
                SELECT 1
                FROM information_schema.COLUMNS
                WHERE TABLE_SCHEMA = DATABASE()
                  AND TABLE_NAME = 'doctor'
                  AND COLUMN_NAME = 'id_card_no'
                LIMIT 1
                """
            )
            return cur.fetchone() is not None

    def _ordered_rows(self, model):
        """按登录账号升序返回 (档案ID, 原身份证)；账号缺失时退回主键排序。"""
        rows = list(model.objects.values_list('pk', 'id_card_no'))
        user_ids = [owner_id for owner_id, _ in rows]
        phones = dict(
            SysUser.objects.filter(user_id__in=user_ids)
            .values_list('user_id', 'phone')
        )
        return sorted(
            rows,
            key=lambda row: (phones.get(row[0]) or '', row[0]),
        )

    def _plan(self, model, prefix):
        rows = self._ordered_rows(model)
        changes = []
        for index, (owner_id, old_value) in enumerate(rows, start=1):
            new_value = sequential_id_card(prefix, index)
            if old_value != new_value:
                changes.append((owner_id, old_value, new_value))
        return rows, changes

    def handle(self, *args, **options):
        apply = options['apply']
        if not self._doctor_column_exists():
            raise CommandError(
                'doctor.id_card_no 字段不存在，请先执行 '
                'docs/sql/alter_doctor_id_card_20261229.sql'
            )

        patient_rows, patient_changes = self._plan(Patient, 1)
        doctor_rows, doctor_changes = self._plan(Doctor, 2)

        self.stdout.write('患者 %d 人，需更新 %d 条'
                          % (len(patient_rows), len(patient_changes)))
        for owner_id, old, new in patient_changes[:10]:
            self.stdout.write('  patient_id=%s: %s -> %s' % (owner_id, old, new))

        self.stdout.write('医生 %d 人，需更新 %d 条'
                          % (len(doctor_rows), len(doctor_changes)))
        for owner_id, old, new in doctor_changes[:10]:
            self.stdout.write('  doctor_id=%s: %s -> %s' % (owner_id, old, new))

        if not apply:
            self.stdout.write(self.style.WARNING(
                '当前为预览模式，未写库。确认后追加 --apply 执行。'
            ))
            return

        with transaction.atomic():
            for index, (owner_id, _old) in enumerate(patient_rows, start=1):
                Patient.objects.filter(pk=owner_id).update(
                    id_card_no=sequential_id_card(1, index)
                )
            for index, (owner_id, _old) in enumerate(doctor_rows, start=1):
                Doctor.objects.filter(pk=owner_id).update(
                    id_card_no=sequential_id_card(2, index)
                )

        self.stdout.write(self.style.SUCCESS(
            '已更新患者 %d 人、医生 %d 人。'
            % (len(patient_rows), len(doctor_rows))
        ))
