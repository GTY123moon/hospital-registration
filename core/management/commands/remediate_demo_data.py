# -*- coding: utf-8 -*-
"""本地演示库一次性数据治理（默认 dry-run）。

处理项均来自整改前只读审计，且只针对可明确判定的演示数据：
1. 修正患者身份证末位校验码（保留前 17 位、出生日期与性别顺序）；
2. 将重复科室“耳鼻喉科”的别名并入“耳鼻咽喉科”，零引用时删除旧科室；
3. 停用无预约的停用医生残留排班；
4. 修正排班冗余科室与医生当前科室不一致的种子错误（预约快照不动）。

不删除预约、预问诊、日志；不重置主键。加 --apply 才写库。
"""

from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from core.models import Patient, Department, Doctor, ScheduleSlot, Appointment
from core.account_security import correct_id_check_digit


class Command(BaseCommand):
    help = '演示数据库身份证/重复科室/空排班/科室冗余字段治理'

    def add_arguments(self, parser):
        parser.add_argument('--apply', action='store_true')
        parser.add_argument('--fix-slot-dept', action='store_true',
                            help='把排班 dept_id 修正为医生当前科室（预约快照不变）')

    def handle(self, *args, **options):
        apply = options['apply']
        fix_slot_dept = options['fix_slot_dept']
        plan = {'idcard': [], 'dept_alias': [], 'dept_delete': [],
                'disabled_slots': [], 'slot_dept': []}

        # 1. 身份证校验位
        for p in Patient.objects.all():
            fixed = correct_id_check_digit(p.id_card_no)
            if fixed and fixed != p.id_card_no:
                plan['idcard'].append((p.patient_id, p.id_card_no, fixed))

        # 2. 重复科室：耳鼻喉科 -> 耳鼻咽喉科
        std = Department.objects.filter(dept_name='耳鼻咽喉科').first()
        dup = Department.objects.filter(dept_name='耳鼻喉科').first()
        if std and dup:
            alias = (std.alias or '').split(',')
            alias = [x.strip() for x in alias if x.strip()]
            if '耳鼻喉科' not in alias:
                plan['dept_alias'].append((std.dept_id, std.alias, '耳鼻喉科'))
            refs = (
                Doctor.objects.filter(dept_id=dup.dept_id).count()
                + ScheduleSlot.objects.filter(dept_id=dup.dept_id).count()
                + Appointment.objects.filter(dept_id=dup.dept_id).count()
            )
            if refs == 0:
                plan['dept_delete'].append((dup.dept_id, dup.dept_name))
            else:
                self.stdout.write(f'科室 {dup.dept_id} 仍有 {refs} 个引用，不删除')

        # 3. 已停用医生的无预约排班置停诊（按 sys_user.status 判定）
        from core.models import SysUser
        disabled_ids = set(SysUser.objects.filter(
            role_type=2, status=0).values_list('user_id', flat=True))
        for slot in ScheduleSlot.objects.filter(status=1, doctor_id__in=disabled_ids):
            has_appt = Appointment.objects.filter(slot_id=slot.slot_id).exclude(
                status='已取消').exists()
            if not has_appt and slot.booked_qty == 0:
                plan['disabled_slots'].append(
                    (slot.slot_id, slot.doctor_id, slot.work_date, slot.period))

        # 4. 排班科室与医生科室不一致
        if fix_slot_dept:
            for slot in ScheduleSlot.objects.select_related('doctor').all():
                if slot.doctor and slot.dept_id != slot.doctor.dept_id:
                    plan['slot_dept'].append(
                        (slot.slot_id, slot.doctor_id, slot.dept_id,
                         slot.doctor.dept_id, slot.work_date, slot.period))

        self._print_plan(plan)

        if not apply:
            self.stdout.write(self.style.WARNING('DRY-RUN：未写库。确认后追加 --apply。'))
            return

        with transaction.atomic():
            for pid, old, new in plan['idcard']:
                Patient.objects.filter(patient_id=pid).update(id_card_no=new)

            if plan['dept_alias']:
                dept = Department.objects.get(dept_id=std.dept_id)
                alias = [x.strip() for x in (dept.alias or '').split(',') if x.strip()]
                if '耳鼻喉科' not in alias:
                    alias.append('耳鼻喉科')
                    dept.alias = ','.join(alias)
                    dept.save(update_fields=['alias'])

            for did, name in plan['dept_delete']:
                Department.objects.filter(dept_id=did, dept_name=name).delete()

            for sid, *_ in plan['disabled_slots']:
                ScheduleSlot.objects.filter(slot_id=sid).update(status=0)

            if fix_slot_dept:
                for sid, _doc, _old, new_dept, *_ in plan['slot_dept']:
                    ScheduleSlot.objects.filter(slot_id=sid).update(dept_id=new_dept)

        self.stdout.write(self.style.SUCCESS(
            f"APPLIED: 身份证 {len(plan['idcard'])}，别名 {len(plan['dept_alias'])}，"
            f"删科室 {len(plan['dept_delete'])}，停空排班 {len(plan['disabled_slots'])}，"
            f"修排班科室 {len(plan['slot_dept'])}"))

    def _print_plan(self, plan):
        for key, label in [
            ('idcard', '身份证校验位修正'),
            ('dept_alias', '科室别名补充'),
            ('dept_delete', '零引用重复科室删除'),
            ('disabled_slots', '停用医生空排班停诊'),
            ('slot_dept', '排班科室归属修正'),
        ]:
            rows = plan[key]
            self.stdout.write(f'## {label}: {len(rows)}')
            for row in rows[:50]:
                self.stdout.write('  ' + repr(row))
            if len(rows) > 50:
                self.stdout.write(f'  ... 其余 {len(rows)-50} 条')
