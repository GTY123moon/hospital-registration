# -*- coding: utf-8 -*-
"""黑盒功能测试（实验八 4.3.2）：等价类划分 + 边界值 + 状态迁移。

覆盖任务书第四节 12 项中此前薄弱的环节：二维码取号、状态迁移、
改约一致性、历史保留、越权与分页容错、统计视图与数据库核对。
账号/密码/身份证规则、排班表单、创建预约已在白盒用例和既有用例中覆盖，
此处只补边界与跨模块组合，不重复同类断言。
"""

import datetime
import re

from django.core import signing
from django.test import Client
from django.utils import timezone

from core.booking_service import (
    BookingError, cancel_appointment, create_appointment,
    reschedule_appointment,
)
from core.checkin_service import (
    CheckinError, confirm_checkin, get_appointment_by_token,
    make_checkin_token, parse_checkin_token,
)
from core.test_support import RegDBTestCase


class BookingStateTestBase(RegDBTestCase):
    """患者/医生/管理员三套会话与基础数据。"""

    ADMIN_ID = 30000001

    def setUp(self):
        super().setUp()
        self.make_dept()
        self.make_doctor()
        self.make_patient()
        self.make_admin()

    def make_admin(self, admin_id=None):
        from core.models import Admin
        admin_id = admin_id or self.ADMIN_ID
        self.make_user(admin_id, '管理员', '30000001', role_type=0)
        return Admin.objects.create(admin_id=admin_id, account='admin',
                                    created_at=timezone.now())

    def login_patient(self, patient_id=101):
        session = self.client.session
        session['role_type'] = 1
        session['patient_id'] = patient_id
        session['user_id'] = patient_id
        session['staff_id'] = patient_id
        session['name'] = '王芳'
        session.save()

    def login_doctor(self, doctor_id=201):
        session = self.client.session
        session['role_type'] = 2
        session['staff_doctor_id'] = doctor_id
        session['staff_id'] = doctor_id
        session['user_id'] = doctor_id
        session['name'] = '陈医生'
        session.save()

    def login_admin(self, admin_id=None):
        admin_id = admin_id or self.ADMIN_ID
        session = self.client.session
        session['role_type'] = 0
        session['staff_admin_id'] = admin_id
        session['staff_id'] = admin_id
        session['user_id'] = admin_id
        session['name'] = '管理员'
        session.save()


class CancelRescheduleTests(BookingStateTestBase):
    """取消 / 改约的状态与号源口径。"""

    def test_cancel_restores_quota_and_keeps_history(self):
        slot = self.make_slot()
        appt = create_appointment(101, slot.slot_id)
        cancel_appointment(101, appt.appointment_id)
        appt.refresh_from_db()
        slot.refresh_from_db()
        self.assertEqual(appt.status, '已取消')
        self.assertIsNotNone(appt.cancel_time)
        self.assertEqual((slot.booked_qty, slot.remaining_quota), (0, 10))
        self.assert_quota_consistent(slot.slot_id)
        # 逻辑删除：记录仍在库，可继续被统计与审计
        from core.models import Appointment
        self.assertTrue(Appointment.objects.filter(
            appointment_id=appt.appointment_id).exists())

    def test_cancel_twice_rejected_and_quota_not_double_restored(self):
        slot = self.make_slot()
        appt = create_appointment(101, slot.slot_id)
        cancel_appointment(101, appt.appointment_id)
        with self.assertRaises(BookingError) as ctx:
            cancel_appointment(101, appt.appointment_id)
        self.assertIn('状态不允许取消', str(ctx.exception))
        slot.refresh_from_db()
        self.assertEqual((slot.booked_qty, slot.remaining_quota), (0, 10))

    def test_cancel_same_day_by_patient_rejected(self):
        slot = self.make_slot(work_date=timezone.localdate(), period='下午')
        appt = self.make_appointment(slot_id=slot.slot_id, status='预约',
                                     visit_date=slot.work_date, period='下午')
        with self.assertRaises(BookingError) as ctx:
            cancel_appointment(101, appt.appointment_id)
        self.assertIn('就诊当天或过期预约不能在线取消', str(ctx.exception))

    def test_patient_cannot_cancel_checkedin(self):
        slot = self.make_slot()
        appt = self.make_appointment(slot_id=slot.slot_id, status='已取号',
                                     visit_date=slot.work_date)
        with self.assertRaises(BookingError) as ctx:
            cancel_appointment(101, appt.appointment_id)
        self.assertIn('状态不允许取消', str(ctx.exception))

    def test_admin_can_cancel_checkedin_for_disabled_patient(self):
        slot = self.make_slot(booked_qty=1)  # 已取号单本来占着 1 个号
        appt = self.make_appointment(slot_id=slot.slot_id, status='已取号',
                                     visit_date=slot.work_date)
        self.exec_sql('UPDATE sys_user SET status = 0 WHERE user_id = 101')
        cancelled = cancel_appointment(101, appt.appointment_id,
                                       admin_actor=self.ADMIN_ID)
        self.assertEqual(cancelled.status, '已取消')
        from core.models import OperationLog
        self.assertTrue(OperationLog.objects.filter(
            action='管理员代取消预约').exists())

    def test_reschedule_moves_quota_between_slots(self):
        date = timezone.localdate() + datetime.timedelta(days=1)
        old_slot = self.make_slot(slot_id=601, work_date=date, period='上午')
        new_slot = self.make_slot(slot_id=602, work_date=date, period='下午')
        old_appt = create_appointment(101, old_slot.slot_id)
        new_appt = reschedule_appointment(101, old_appt.appointment_id,
                                          new_slot.slot_id)
        old_slot.refresh_from_db()
        new_slot.refresh_from_db()
        old_appt.refresh_from_db()
        self.assertEqual(old_appt.status, '已取消')
        self.assertEqual(new_appt.status, '预约')
        self.assertEqual((old_slot.booked_qty, old_slot.remaining_quota), (0, 10))
        self.assertEqual((new_slot.booked_qty, new_slot.remaining_quota), (1, 9))
        self.assert_quota_consistent(old_slot.slot_id)
        self.assert_quota_consistent(new_slot.slot_id)

    def test_reschedule_to_same_slot_rejected(self):
        slot = self.make_slot()
        appt = create_appointment(101, slot.slot_id)
        with self.assertRaises(BookingError) as ctx:
            reschedule_appointment(101, appt.appointment_id, slot.slot_id)
        self.assertIn('请选择不同的预约号源', str(ctx.exception))

    def test_reschedule_to_full_slot_rolls_back(self):
        """改约失败时旧预约仍有效、两边号源数量都不变（事务回滚）。"""
        date = timezone.localdate() + datetime.timedelta(days=1)
        old_slot = self.make_slot(slot_id=601, work_date=date, period='上午')
        full_slot = self.make_slot(slot_id=602, work_date=date, period='下午',
                                   total_quota=1, booked_qty=1)
        appt = create_appointment(101, old_slot.slot_id)
        with self.assertRaises(BookingError):
            reschedule_appointment(101, appt.appointment_id, full_slot.slot_id)
        appt.refresh_from_db()
        old_slot.refresh_from_db()
        full_slot.refresh_from_db()
        self.assertEqual(appt.status, '预约')          # 原预约仍然有效
        self.assertEqual(old_slot.booked_qty, 1)       # 原号源未被回补
        self.assertEqual(full_slot.booked_qty, 1)      # 目标号源未被扣减
        from core.models import Appointment
        self.assertEqual(Appointment.objects.filter(
            patient_id=101, status='预约').count(), 1)


class QrCheckinTests(BookingStateTestBase):
    """二维码取号：令牌、时间窗、幂等。"""

    def test_token_roundtrip_and_tamper(self):
        slot = self.make_slot(work_date=timezone.localdate(), period='上午')
        appt = self.make_appointment(slot_id=slot.slot_id,
                                     visit_date=slot.work_date)
        token = make_checkin_token(appt)
        data = parse_checkin_token(token)
        self.assertEqual(data['aid'], appt.appointment_id)
        self.assertEqual(data['ord'], appt.order_no)
        with self.assertRaises(CheckinError) as ctx:
            parse_checkin_token(token + 'x')
        self.assertEqual(ctx.exception.code, 'invalid')

    def test_token_expired(self):
        slot = self.make_slot()
        appt = self.make_appointment(slot_id=slot.slot_id,
                                     visit_date=slot.work_date)
        token = make_checkin_token(appt)
        from unittest import mock
        with mock.patch('core.checkin_service.signing.loads',
                        side_effect=signing.SignatureExpired()):
            with self.assertRaises(CheckinError) as ctx:
                parse_checkin_token(token)
        self.assertEqual(ctx.exception.code, 'expired')

    def test_token_of_cancelled_appointment_invalid(self):
        slot = self.make_slot(work_date=timezone.localdate(), period='上午')
        appt = self.make_appointment(slot_id=slot.slot_id,
                                     visit_date=slot.work_date)
        token = make_checkin_token(appt)
        self.exec_sql("UPDATE appointment SET status = '已取消' WHERE appointment_id = %s",
                      [appt.appointment_id])
        with self.assertRaises(CheckinError) as ctx:
            confirm_checkin(token)
        self.assertEqual(ctx.exception.code, 'cancelled')

    def test_confirm_checkin_success_then_idempotent(self):
        from core.models import Appointment, OperationLog
        slot = self.make_slot(work_date=timezone.localdate(), period='上午')
        appt = self.make_appointment(slot_id=slot.slot_id,
                                     visit_date=slot.work_date)
        token = make_checkin_token(appt)
        from unittest import mock
        # 冻结“是否已到取号时间”的判定，避免用例结果随真实运行时刻变化；
        # 状态机本身走真实代码（首次 open，第二次 already 幂等返回）。
        with mock.patch('core.checkin_service.checkin_window_state',
                        return_value='open'), \
                mock.patch('core.checkin_service.is_visit_ended',
                           return_value=False):
            checked, changed = confirm_checkin(token)
            self.assertTrue(changed)
            self.assertEqual(checked.status, '已取号')
            again, changed2 = confirm_checkin(token)
            self.assertFalse(changed2)
        slot.refresh_from_db()
        self.assertEqual(slot.booked_qty, 0)  # 取号不再次扣减号源
        self.assertEqual(Appointment.objects.get(
            appointment_id=appt.appointment_id).status, '已取号')
        self.assertEqual(OperationLog.objects.filter(action='自助取号').count(), 1)

    def test_invalid_token_not_found(self):
        with self.assertRaises(CheckinError) as ctx:
            get_appointment_by_token('not-a-token')
        self.assertEqual(ctx.exception.code, 'invalid')


class PermissionAndPagingTests(BookingStateTestBase):
    """越权访问与非法查询参数。"""

    def test_patient_cannot_open_admin_panel(self):
        self.login_patient()
        resp = self.client.get('/adminpanel/schedule/')
        self.assertEqual(resp.status_code, 302)
        self.assertIn('/accounts/staff/admin/', resp['Location'])

    def test_doctor_cannot_open_admin_panel(self):
        self.login_doctor()
        resp = self.client.get('/adminpanel/stats/')
        self.assertEqual(resp.status_code, 302)

    def test_admin_cannot_open_doctor_workbench_data(self):
        """管理员会话没有医生身份，医生端页面必须要求重新登录。"""
        self.login_admin()
        resp = self.client.get('/doctor/patients/')
        self.assertEqual(resp.status_code, 302)

    def test_anonymous_redirected_to_login(self):
        resp = self.client.get('/accounts/appointments/')
        self.assertEqual(resp.status_code, 302)
        self.assertIn('/accounts/login/', resp['Location'])

    def test_csrf_required_on_admin_write(self):
        csrf_client = Client(enforce_csrf_checks=True)
        session = csrf_client.session
        session['role_type'] = 0
        session['staff_admin_id'] = self.ADMIN_ID
        session['staff_id'] = self.ADMIN_ID
        session['name'] = '管理员'
        session.save()
        resp = csrf_client.post('/adminpanel/schedule/add/', {
            'doctor_id': '201', 'work_date': '2027-01-05', 'period': '上午',
            'total_quota': '5', 'fee': '20',
        })
        self.assertEqual(resp.status_code, 403)

    def test_admin_schedule_list_tolerates_bad_page(self):
        self.login_admin()
        self.make_slot()
        for query in ('?page=abc', '?page=99999', '?page=-1', ''):
            resp = self.client.get('/adminpanel/schedule/' + query)
            self.assertEqual(resp.status_code, 200, query)

    def test_patient_appointments_empty_state_ok(self):
        self.login_patient()
        resp = self.client.get('/accounts/appointments/')
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, '预约')

    def test_departments_page_with_invalid_params(self):
        self.login_patient()
        resp = self.client.get('/accounts/departments/?dept_id=abc&page=0')
        self.assertEqual(resp.status_code, 200)


class StatsViewConsistencyTests(BookingStateTestBase):
    """管理员统计视图与数据库实际聚合结果核对。"""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        from django.db import connection
        from pathlib import Path
        from django.conf import settings
        sql = (Path(settings.BASE_DIR) / 'docs' / 'sql' / 'create_views.sql'
               ).read_text(encoding='utf-8')
        with connection.cursor() as cur:
            for name, body in re.findall(
                    r'CREATE OR REPLACE VIEW\s+`(\w+)`\s+AS(.*?);', sql, re.S):
                cur.execute('CREATE OR REPLACE VIEW `%s` AS %s' % (name, body))

    def _one(self, sql, params=None):
        from django.db import connection
        with connection.cursor() as cur:
            cur.execute(sql, params or [])
            cols = [c[0] for c in cur.description]
            return dict(zip(cols, cur.fetchone()))

    def test_doctor_stats_match_database(self):
        date = timezone.localdate() - datetime.timedelta(days=1)
        slot = self.make_slot(work_date=date, total_quota=10)
        booked, checked, visited, cancelled, noshow = 5, 1, 2, 1, 1
        statuses = (['预约'] * (booked - checked - visited - cancelled - noshow)
                    + ['已取号'] * checked + ['已就诊'] * visited
                    + ['已取消'] * cancelled + ['爽约'] * noshow)
        for i, status in enumerate(statuses, 1):
            self.make_appointment(appointment_id=i, slot_id=slot.slot_id,
                                  status=status, visit_date=date, queue_no=i)
        row = self._one('SELECT * FROM v_doctor_reg_stats WHERE doctor_id = 201')
        self.assertEqual(row['appt_cnt'], booked)
        self.assertEqual(row['visit_cnt'], visited)
        self.assertEqual(row['cancel_cnt'], cancelled)
        self.assertEqual(row['no_show_cnt'], noshow)
        # 履约率 = 已就诊 / (已就诊 + 爽约)
        self.assertEqual(float(row['fulfill_rate']), round(
            visited * 100.0 / (visited + noshow), 2))

    def test_dept_stats_match_database(self):
        date = timezone.localdate() - datetime.timedelta(days=2)
        self.make_slot(slot_id=601, work_date=date, total_quota=10, booked_qty=4)
        self.make_slot(slot_id=602, work_date=date, period='下午',
                       total_quota=6, booked_qty=2)
        row = self._one(
            'SELECT * FROM v_dept_daily_stats WHERE dept_id = 1 AND work_date = %s',
            [date])
        self.assertEqual(row['slot_cnt'], 2)
        self.assertEqual(row['total_quota'], 16)
        self.assertEqual(row['booked_qty'], 6)
        self.assertEqual(float(row['use_rate']), 37.5)

    def test_workload_page_renders(self):
        self.login_admin()
        resp = self.client.get('/adminpanel/stats/')
        self.assertEqual(resp.status_code, 200)
