# -*- coding: utf-8 -*-
"""最终统一版本新增规则测试。

覆盖：
- 三角色账号格式、密码强度、身份证校验位与哈希校验；
- 患者注册事务落库、哈希密码与重复身份证拦截；
- 本人修改密码；
- 同日重叠时段冲突校验；
- 扫码取号 token、GET 不误写、POST 幂等与取消单拦截。

业务表 managed=False，沿用项目既有方式从完整建表 SQL 手动建测试表。
"""
import datetime
import re
from pathlib import Path
from unittest.mock import patch

from django.core.management import call_command
from django.db import connection
from django.test import Client, TransactionTestCase
from django.utils import timezone

from core.account_security import (
    hash_password, validate_account,
    validate_id_card, validate_password_strength, verify_password,
)
from core.account_service import AccountError, change_own_password
from core.booking_service import BookingError, assert_no_time_conflict
from core.checkin_service import (
    CheckinError, confirm_checkin, make_checkin_token,
)
from core.models import (
    Appointment, Department, Doctor, OperationLog, Patient, ScheduleSlot,
    SysUser,
)


class SecurityRuleTests(TransactionTestCase):
    """不依赖业务数据的账号安全规则。"""

    def test_account_prefix_and_length(self):
        self.assertIsNone(validate_account(1, '10000001'))
        self.assertIsNone(validate_account(2, '20000001'))
        self.assertIsNone(validate_account(0, '30000001'))

        self.assertIn('8 位', validate_account(1, '123'))
        self.assertIn('1 开头', validate_account(1, '20000001'))
        self.assertIn('2 开头', validate_account(2, '30000001'))
        self.assertIn('3 开头', validate_account(0, '40000001'))

    def test_password_strength_and_independent_salt_hash(self):
        self.assertIsNone(validate_password_strength('demo123456'))
        self.assertIsNotNone(validate_password_strength('12345678'))
        self.assertIsNotNone(validate_password_strength('abcdefgh'))
        self.assertIsNotNone(validate_password_strength('a1b2'))

        h1 = hash_password('demo123456')
        h2 = hash_password('demo123456')
        self.assertNotEqual(h1, h2)
        self.assertTrue(verify_password('demo123456', h1))
        self.assertFalse(verify_password('wrong-password', h1))

    def test_id_card_only_checks_length_and_charset(self):
        # 课设演示号不要求合法出生日期和 GB11643 校验位。
        demo_id = '100000000000000001'
        ok, error, normalized = validate_id_card(demo_id)
        self.assertTrue(ok, error)
        self.assertEqual(normalized, demo_id)

        ok, error, normalized = validate_id_card('12010219900101001x')
        self.assertTrue(ok, error)
        self.assertEqual(normalized, '12010219900101001X')

        ok, error, _ = validate_id_card('123')
        self.assertFalse(ok)
        self.assertIn('18 位', error)

        ok, error, _ = validate_id_card('10000000000000000A')
        self.assertFalse(ok)
        self.assertIn('格式不正确', error)

        ok, error, _ = validate_id_card('')
        self.assertFalse(ok)
        self.assertIn('不能为空', error)


class FinalUnifyDbTests(TransactionTestCase):
    """注册、改密、时间冲突和取号服务的数据库回归。"""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        sql_file = (Path(__file__).resolve().parent.parent
                    / 'docs' / 'sql' / 'create_tables_reg.sql')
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
        with connection.cursor() as cur:
            cur.execute('SET FOREIGN_KEY_CHECKS = 0')
            for table in ('operation_log', 'appointment', 'schedule_slot',
                          'pre_assessment', 'doctor', 'patient', 'admin',
                          'sys_user', 'department'):
                cur.execute('TRUNCATE TABLE `%s`' % table)
            cur.execute('SET FOREIGN_KEY_CHECKS = 1')

        self.now = timezone.now()
        self.today = datetime.date.today()
        self.dept = Department.objects.create(
            dept_id=1, dept_name='消化内科', alias='', description='',
            disease_keywords='胃痛', status=1, created_at=self.now)
        self.doctor_user = SysUser.objects.create(
            user_id=201, name='陈建国', phone='20000201',
            password=hash_password('demo123456'), role_type=2, status=1)
        self.doctor = Doctor.objects.create(
            doctor_id=201, dept_id=1, title='主任医师', skill='消化内科',
            work_status=1, gender='男', is_expert=0)

    def _create_patient(self, uid=101, phone='10000101',
                        id_card='120102199001010013'):
        user = SysUser.objects.create(
            user_id=uid, name='王芳', phone=phone,
            password=hash_password('demo123456'), role_type=1, status=1)
        Patient.objects.create(
            patient_id=uid, id_card_no=id_card, gender='女', age=28,
            allergy='无', address='天津', medical_history='无',
            medical_no='BL2026%04d' % uid, created_at=self.now)
        return user

    def _create_slot(self, slot_id=101, period='09:00-09:30',
                     work_date=None, status=1):
        return ScheduleSlot.objects.create(
            slot_id=slot_id, doctor_id=201, dept_id=1,
            work_date=work_date or self.today, period=period,
            reg_type='普通', total_quota=20, booked_qty=0,
            remaining_quota=20, fee=30, status=status, created_at=self.now)

    def _create_appointment(self, appointment_id, slot, patient_id=101,
                           period=None, status='预约', order_no=None):
        return Appointment.objects.create(
            appointment_id=appointment_id,
            order_no=order_no or ('REGTEST%04d' % appointment_id),
            patient_id=patient_id, doctor_id=201, dept_id=1,
            slot_id=slot.slot_id, visit_date=slot.work_date,
            period=period or slot.period, reg_type='普通',
            queue_no=appointment_id, fee=30, status=status,
            created_at=self.now)

    def test_register_view_creates_hashed_user_and_patient(self):
        client = Client()
        resp = client.post('/accounts/register/', {
            'name': '李华',
            'phone': '10000888',
            'password': 'demo123456',
            'confirm_password': 'demo123456',
            'gender': '男',
            'age': '20',
            'id_card': '100000000000000001',
        })
        self.assertEqual(resp.status_code, 302)
        user = SysUser.objects.get(phone='10000888')
        self.assertEqual(user.role_type, 1)
        self.assertTrue(verify_password('demo123456', user.password))
        self.assertTrue(Patient.objects.filter(patient_id=user.user_id).exists())

        # 同账号再次注册失败，且不会产生第二个档案。
        before_users = SysUser.objects.count()
        resp = client.post('/accounts/register/', {
            'name': '李华2',
            'phone': '10000888',
            'password': 'demo123456',
            'confirm_password': 'demo123456',
            'gender': '男',
            'age': '20',
            'id_card': '100000000000000002',
        })
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(SysUser.objects.count(), before_users)

    def test_sequential_id_card_command_uses_role_prefix_and_pk_order(self):
        self._create_patient(102, phone='10000102',
                             id_card='120102199203040024')
        self._create_patient(101, phone='10000101',
                             id_card='120102199001010013')

        call_command('normalize_sequential_id_cards', apply=True)

        self.assertEqual(
            Patient.objects.get(patient_id=101).id_card_no,
            '100000000000000001',
        )
        self.assertEqual(
            Patient.objects.get(patient_id=102).id_card_no,
            '100000000000000002',
        )
        self.assertEqual(
            Doctor.objects.get(doctor_id=201).id_card_no,
            '200000000000000001',
        )

    def test_patient_login_rejects_wrong_password_and_wrong_doctor_entry(self):
        self._create_patient()
        client = Client()

        bad = client.post('/accounts/login/', {
            'phone': '10000101', 'password': 'wrong-password'})
        self.assertEqual(bad.status_code, 200)
        self.assertNotIn('patient_id', client.session)

        ok = client.post('/accounts/login/', {
            'phone': '10000101', 'password': 'demo123456'})
        self.assertEqual(ok.status_code, 302)

        staff = Client()
        wrong_role = staff.post('/accounts/staff/doctor/', {
            'phone': '10000101', 'password': 'demo123456'})
        self.assertEqual(wrong_role.status_code, 200)
        self.assertNotIn('staff_doctor_id', staff.session)

    def test_change_own_password_hashes_and_logs_without_password(self):
        user = self._create_patient()
        change_own_password(
            user, 'demo123456', 'newDemo456', 'newDemo456')
        user.refresh_from_db()
        self.assertTrue(verify_password('newDemo456', user.password))
        self.assertFalse(verify_password('demo123456', user.password))
        log = OperationLog.objects.filter(action='修改密码').first()
        self.assertIsNotNone(log)
        self.assertEqual(log.operator_id, user.user_id)

        with self.assertRaises(AccountError):
            change_own_password(user, 'bad-old', 'another789', 'another789')
        with self.assertRaises(AccountError):
            change_own_password(
                user, 'newDemo456', 'short1', 'short1')

    def test_overlapping_period_conflict_and_terminal_status_excluded(self):
        self._create_patient()
        slot1 = self._create_slot(101, '09:00-09:30')
        slot2 = self._create_slot(102, '09:15-09:45')
        appt1 = self._create_appointment(1001, slot1)
        self._create_appointment(1002, slot2)

        with self.assertRaises(BookingError):
            assert_no_time_conflict(101, self.today, '09:20-09:50')

        # 不重叠时段放行。
        assert_no_time_conflict(101, self.today, '10:00-10:30')

        # 取消旧预约后不再冲突；改约同事务取消旧单的口径由此覆盖。
        appt1.status = '已取消'
        appt1.save(update_fields=['status'])
        Appointment.objects.filter(appointment_id=1002).update(status='已取消')
        assert_no_time_conflict(101, self.today, '09:20-09:50')

        # 已就诊、爽约属于终态，也不能继续阻止患者重新挂号。
        Appointment.objects.filter(appointment_id=1001).update(status='已就诊')
        Appointment.objects.filter(appointment_id=1002).update(status='爽约')
        assert_no_time_conflict(101, self.today, '09:20-09:50')

    def test_terminal_appointment_does_not_occupy_unique_slot(self):
        self._create_patient()
        slot = self._create_slot()
        self._create_appointment(1001, slot, status='已就诊')

        # 数据库生成列唯一索引也必须释放已就诊终态单占用的号源。
        second = self._create_appointment(
            1002, slot, status='预约', order_no='REGTERMINAL0002')
        self.assertEqual(second.slot_id, slot.slot_id)
        self.assertEqual(
            Appointment.objects.filter(
                patient_id=101, slot_id=slot.slot_id).count(),
            2,
        )

    @patch('core.checkin_service.is_visit_ended', return_value=False)
    @patch('core.checkin_service.checkin_window_state', return_value='open')
    def test_checkin_get_does_not_write_post_is_idempotent(self, *_mocks):
        self._create_patient()
        slot = self._create_slot()
        appt = self._create_appointment(2001, slot)
        token = make_checkin_token(appt)
        client = Client()

        get_resp = client.get('/accounts/check-in/%s/' % token)
        self.assertEqual(get_resp.status_code, 200)
        appt.refresh_from_db()
        self.assertIsNone(appt.checkin_time)

        post_resp = client.post('/accounts/check-in/%s/' % token)
        self.assertEqual(post_resp.status_code, 200)
        self.assertContains(post_resp, '取号成功')
        appt.refresh_from_db()
        self.assertEqual(appt.status, '已取号')
        self.assertIsNotNone(appt.checkin_time)
        self.assertEqual(
            OperationLog.objects.filter(action='自助取号').count(), 1)

        # 重复扫码走幂等页面，不重复写日志、不重新分配序号。
        appt.checkin_time = appt.checkin_time
        before_time = appt.checkin_time
        again, changed = confirm_checkin(token)
        self.assertFalse(changed)
        self.assertEqual(again.queue_no, 2001)
        self.assertEqual(
            OperationLog.objects.filter(action='自助取号').count(), 1)
        appt.refresh_from_db()
        self.assertEqual(appt.checkin_time, before_time)

    def test_cancelled_and_bad_token_cannot_checkin(self):
        self._create_patient()
        slot = self._create_slot()
        appt = self._create_appointment(
            2002, slot, status='已取消', order_no='REGCANCEL')
        token = make_checkin_token(appt)
        with self.assertRaises(CheckinError) as ctx:
            confirm_checkin(token)
        self.assertEqual(ctx.exception.code, 'cancelled')

        with self.assertRaises(CheckinError):
            confirm_checkin('not-a-valid-signed-token')
