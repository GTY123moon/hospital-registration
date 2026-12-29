# -*- coding: utf-8 -*-
"""当日挂号 / 管理员当天代改约的时段判定测试。

覆盖：患者端 allow_today 只放行当天「时段未结束」的号源；管理员 admin_mode
同口径；默认口径仍然拒绝当天号源；未来号源不受时段判断影响。

业务表 managed=False，测试库不会自动建表，沿用 core/tests.py、core/test_notice.py
的做法，从 docs/sql/create_tables_reg.sql 手动建表。
"""

import datetime
import re
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.db import connection
from django.test import TransactionTestCase
from django.utils import timezone

from core.booking_service import BookingError, create_appointment


class TodayPeriodBookingTests(TransactionTestCase):
    """当天号源的可约判定。"""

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
        from core.models import (Appointment, Department, Doctor, Patient,
                                 ScheduleSlot, SysUser)
        with connection.cursor() as cur:
            cur.execute('SET FOREIGN_KEY_CHECKS = 0')
            for t in ('sys_message', 'operation_log', 'pre_assessment',
                      'appointment', 'schedule_slot', 'doctor', 'patient',
                      'admin', 'sys_user', 'department'):
                cur.execute('DELETE FROM %s' % t)
            cur.execute('SET FOREIGN_KEY_CHECKS = 1')

        Department.objects.create(
            dept_id=1, dept_name='消化内科', alias='', description='',
            disease_keywords='', status=1, created_at=timezone.now())
        SysUser.objects.create(
            user_id=201, name='陈医生', phone='20000201', password='x',
            role_type=2, status=1)
        Doctor.objects.create(
            doctor_id=201, dept_id=1, title='医师', skill='',
            work_status=1, gender='男', is_expert=0)
        SysUser.objects.create(
            user_id=101, name='王芳', phone='10000101', password='x',
            role_type=1, status=1)
        Patient.objects.create(
            patient_id=101, id_card_no='12010219900101001', gender='女',
            age=28, allergy='无', address='天津', medical_history='无',
            medical_no='M00101', created_at=timezone.now())

    def _freeze_at(self, hour, minute=0):
        fixed = timezone.localtime().replace(
            hour=hour, minute=minute, second=0, microsecond=0)
        patcher = mock.patch('core.schedule_utils.timezone.now',
                             return_value=fixed)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _today_slot(self, slot_id=601, period='上午'):
        from core.models import ScheduleSlot
        return ScheduleSlot.objects.create(
            slot_id=slot_id, doctor_id=201, dept_id=1,
            work_date=timezone.localdate(), period=period, reg_type='普通',
            total_quota=10, booked_qty=0, remaining_quota=10, fee=50,
            status=1, created_at=timezone.now())

    def test_patient_today_booking_ok_before_period_end(self):
        self._freeze_at(9)
        slot = self._today_slot()
        appt = create_appointment(101, slot.slot_id, allow_today=True)
        self.assertEqual(appt.status, '预约')
        slot.refresh_from_db()
        self.assertEqual(slot.booked_qty, 1)

    def test_patient_today_booking_rejected_after_period_end(self):
        self._freeze_at(14, 0)
        slot = self._today_slot()
        with self.assertRaises(BookingError) as ctx:
            create_appointment(101, slot.slot_id, allow_today=True)
        self.assertIn('时段已结束', str(ctx.exception))
        slot.refresh_from_db()
        self.assertEqual(slot.booked_qty, 0)

    def test_patient_today_booking_rejected_without_flag(self):
        self._freeze_at(9)
        slot = self._today_slot()
        with self.assertRaises(BookingError):
            create_appointment(101, slot.slot_id)
        slot.refresh_from_db()
        self.assertEqual(slot.booked_qty, 0)

    def test_admin_mode_today_booking_respects_period_end(self):
        self._freeze_at(14, 0)
        slot = self._today_slot(slot_id=602)
        with self.assertRaises(BookingError) as ctx:
            create_appointment(101, slot.slot_id, admin_mode=True)
        self.assertIn('时段已结束', str(ctx.exception))

    def test_admin_mode_today_afternoon_booking_ok(self):
        self._freeze_at(14, 0)
        slot = self._today_slot(slot_id=603, period='下午')
        appt = create_appointment(101, slot.slot_id, admin_mode=True)
        self.assertEqual(appt.visit_date, timezone.localdate())

    def test_future_slot_unaffected(self):
        self._freeze_at(14, 0)
        from core.models import ScheduleSlot
        slot = ScheduleSlot.objects.create(
            slot_id=604, doctor_id=201, dept_id=1,
            work_date=timezone.localdate() + datetime.timedelta(days=1),
            period='上午', reg_type='普通', total_quota=10, booked_qty=0,
            remaining_quota=10, fee=50, status=1, created_at=timezone.now())
        appt = create_appointment(101, slot.slot_id)
        self.assertEqual(appt.status, '预约')
