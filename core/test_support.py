# -*- coding: utf-8 -*-
"""测试公共支撑：建表、清库、构造患者/医生/号源等测试数据的工厂。

业务表均为 managed=False，测试库不会自动建表，因此统一从
docs/sql/create_tables_reg.sql 建表（幂等，CREATE TABLE IF NOT EXISTS）。

约定：
- 所有测试使用虚构数据（手机号 100xxxxx / 200xxxxx，身份证号 120102...），
  不使用任何真实患者信息；
- 只作用于 Django 测试库（test_hospital_registration），不触碰共享演示库。
"""

import re
from pathlib import Path

from django.conf import settings
from django.db import connection
from django.test import TransactionTestCase
from django.utils import timezone

# 清库顺序：先子表后主表（外键约束下安全）
BUSINESS_TABLES = (
    'sys_message', 'operation_log', 'pre_assessment', 'appointment',
    'schedule_slot', 'doctor', 'patient', 'admin', 'sys_user', 'department',
)


class RegDBTestCase(TransactionTestCase):
    """MySQL 真库测试基类：建表 + 每例清库 + 数据工厂。"""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        sql_file = Path(settings.BASE_DIR) / 'docs' / 'sql' / 'create_tables_reg.sql'
        text = sql_file.read_text(encoding='utf-8')
        stmts = re.findall(r'CREATE TABLE.*?;', text, re.S)
        with connection.cursor() as cur:
            cur.execute('SET FOREIGN_KEY_CHECKS = 0')
            for stmt in stmts:
                stmt = re.sub(r'^CREATE TABLE', 'CREATE TABLE IF NOT EXISTS',
                              stmt, count=1)
                cur.execute(stmt)
            cur.execute('SET FOREIGN_KEY_CHECKS = 1')

    def setUp(self):
        super().setUp()
        self.clean_tables()

    # ------------------------------------------------------------------
    # 库操作
    # ------------------------------------------------------------------
    def clean_tables(self):
        with connection.cursor() as cur:
            cur.execute('SET FOREIGN_KEY_CHECKS = 0')
            for table in BUSINESS_TABLES:
                cur.execute('DELETE FROM %s' % table)
            cur.execute('SET FOREIGN_KEY_CHECKS = 1')

    def exec_sql(self, sql, params=None):
        with connection.cursor() as cur:
            cur.execute(sql, params or [])

    # ------------------------------------------------------------------
    # 数据工厂（默认值可直接用，参数按需覆盖）
    # ------------------------------------------------------------------
    def make_dept(self, dept_id=1, dept_name='消化内科', status=1, **kw):
        from core.models import Department
        return Department.objects.create(
            dept_id=dept_id,
            dept_name=dept_name,
            alias=kw.get('alias', ''),
            description=kw.get('description', ''),
            disease_keywords=kw.get('disease_keywords', ''),
            status=status,
            created_at=timezone.now(),
        )

    def make_user(self, user_id, name, phone, role_type, status=1, password='x'):
        from core.models import SysUser
        return SysUser.objects.create(
            user_id=user_id, name=name, phone=phone, password=password,
            role_type=role_type, status=status,
        )

    def make_doctor(self, doctor_id=201, dept_id=1, audit_status='已通过',
                    is_expert=0, name='陈医生', phone=None, status=1,
                    work_status=1, skill='反酸,腹胀,胃痛', title='主治医师'):
        from core.models import Doctor
        self.make_user(doctor_id, name, phone or '200%05d' % (doctor_id % 100000),
                       role_type=2, status=status)
        return Doctor.objects.create(
            doctor_id=doctor_id, id_card_no='12010219800101%04d' % (doctor_id % 10000),
            dept_id=dept_id, title=title, skill=skill, work_status=work_status,
            gender='男', is_expert=is_expert, audit_status=audit_status,
        )

    def make_patient(self, patient_id=101, name='王芳', phone=None, status=1,
                     id_card_no=None, gender='女', age=28):
        from core.models import Patient
        self.make_user(patient_id, name,
                       phone or '100%05d' % (patient_id % 100000),
                       role_type=1, status=status)
        return Patient.objects.create(
            patient_id=patient_id,
            id_card_no=id_card_no or '12010219900101%03d' % (patient_id % 1000),
            gender=gender, age=age, allergy='无', address='天津',
            medical_history='无',
            medical_no='M%05d' % (patient_id % 100000),
            created_at=timezone.now(),
        )

    def make_slot(self, slot_id=601, doctor_id=201, dept_id=1, work_date=None,
                  period='上午', total_quota=10, booked_qty=0, fee=50,
                  status=1, reg_type='普通'):
        from core.models import ScheduleSlot
        return ScheduleSlot.objects.create(
            slot_id=slot_id, doctor_id=doctor_id, dept_id=dept_id,
            work_date=work_date or (timezone.localdate()
                                    + __import__('datetime').timedelta(days=1)),
            period=period, reg_type=reg_type, total_quota=total_quota,
            booked_qty=booked_qty,
            remaining_quota=total_quota - booked_qty,
            fee=fee, status=status, created_at=timezone.now(),
        )

    def make_appointment(self, appointment_id=None, patient_id=101,
                         doctor_id=201, dept_id=1, slot_id=601, status='预约',
                         visit_date=None, period='上午', queue_no=1):
        from core.models import Appointment
        import datetime
        visit_date = visit_date or (timezone.localdate()
                                    + datetime.timedelta(days=1))
        order_no = 'REG%s' % (('%s' % (appointment_id or 1)).zfill(6))
        return Appointment.objects.create(
            appointment_id=appointment_id, order_no=order_no,
            patient_id=patient_id, doctor_id=doctor_id, dept_id=dept_id,
            slot_id=slot_id, visit_date=visit_date, period=period,
            reg_type='普通', queue_no=queue_no, fee=50, status=status,
            created_at=timezone.now(),
        )

    # ------------------------------------------------------------------
    # 断言辅助
    # ------------------------------------------------------------------
    def assert_quota_consistent(self, slot_id):
        """号源数量恒等式：total = booked + remaining，且 booked >= 0。"""
        from core.models import ScheduleSlot
        slot = ScheduleSlot.objects.get(slot_id=slot_id)
        self.assertEqual(
            slot.total_quota, slot.booked_qty + slot.remaining_quota,
            '号源数量不一致：total=%s booked=%s remaining=%s'
            % (slot.total_quota, slot.booked_qty, slot.remaining_quota))
        self.assertGreaterEqual(slot.booked_qty, 0)
        self.assertGreaterEqual(slot.remaining_quota, 0)

    def countable(self, model, **filters):
        return model.objects.filter(**filters).count()
