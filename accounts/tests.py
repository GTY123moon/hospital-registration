from django.test import SimpleTestCase, TransactionTestCase, Client
from unittest.mock import patch
from django.test import RequestFactory
import re
from pathlib import Path

from datetime import timedelta

from django.db import connection
from django.utils import timezone


class ProfileSaveDbTests(TransactionTestCase):
    """患者个人中心：居中双卡片改版后，GET 渲染与一次 POST 完整保存仍正常。"""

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
        from core.models import SysUser, Patient
        with connection.cursor() as cur:
            cur.execute('SET FOREIGN_KEY_CHECKS = 0')
            for t in ('operation_log', 'doctor', 'department', 'patient', 'sys_user'):
                cur.execute(f'TRUNCATE TABLE `{t}`')
            cur.execute('SET FOREIGN_KEY_CHECKS = 1')

        SysUser.objects.create(
            user_id=101, name='王芳', phone='10000101', password='x',
            role_type=1, status=1)
        Patient.objects.create(
            patient_id=101, id_card_no='100000000000000001', gender='女',
            age=28, allergy='无', address='天津', medical_history='无',
            medical_no='M00101', created_at=timezone.now())

        self.client = Client()
        session = self.client.session
        session['patient_id'] = 101
        session['role_type'] = 1
        session.save()

    def test_profile_get_renders_centered_layout(self):
        resp = self.client.get('/accounts/profile/')
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'uc-shell')
        self.assertContains(resp, '病历号：M00101')
        self.assertContains(resp, '100000000000000001')
        self.assertContains(resp, '健康档案')

    def test_profile_post_updates_all_fields_once(self):
        resp = self.client.post('/accounts/profile/', {
            'name': '王芳',
            'phone': '10000101',
            'gender': '女',
            'age': '29',
            'allergy': '青霉素过敏',
            'address': '天津市南开区',
            'medical_history': '慢性胃炎',
        })
        self.assertEqual(resp.status_code, 302)
        self.assertIn('saved=1', resp.url)

        from core.models import Patient, SysUser
        p = Patient.objects.get(patient_id=101)
        self.assertEqual(p.age, 29)
        self.assertEqual(p.allergy, '青霉素过敏')
        self.assertEqual(p.address, '天津市南开区')
        self.assertEqual(p.medical_history, '慢性胃炎')
        self.assertEqual(SysUser.objects.get(user_id=101).name, '王芳')

    def test_profile_post_invalid_phone_keeps_data_and_rerenders(self):
        resp = self.client.post('/accounts/profile/', {
            'name': '王芳', 'phone': '123', 'gender': '女', 'age': '29',
        })
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, '账号必须是 8 位纯数字')
        from core.models import Patient
        self.assertEqual(Patient.objects.get(patient_id=101).age, 28)

    def test_register_rejects_id_card_used_by_doctor(self):
        from core.models import Department, Doctor, SysUser

        Department.objects.create(
            dept_id=1, dept_name='内科', status=1, created_at=timezone.now())
        SysUser.objects.create(
            user_id=201, name='李医生', phone='20000201', password='x',
            role_type=2, status=1)
        Doctor.objects.create(
            doctor_id=201, id_card_no='222222222222222222', dept_id=1,
            title='主治医师', skill='', work_status=1, gender='女', is_expert=0)

        resp = self.client.post('/accounts/register/', {
            'name': '郭明',
            'phone': '10000999',
            'password': 'demo123456',
            'confirm_password': 'demo123456',
            'gender': '男',
            'age': '73',
            'id_card': '222222222222222222',
            'allergy': '无',
            'address': '天津',
        })

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, '已登记为医生账号')
        self.assertFalse(SysUser.objects.filter(phone='10000999').exists())

    def test_register_rejects_duplicate_patient_id_card(self):
        from core.models import SysUser

        resp = self.client.post('/accounts/register/', {
            'name': '另一位患者',
            'phone': '10000888',
            'password': 'demo123456',
            'confirm_password': 'demo123456',
            'gender': '女',
            'age': '30',
            'id_card': '100000000000000001',
            'allergy': '无',
            'address': '天津',
        })

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, '已被患者账号登记')
        self.assertFalse(SysUser.objects.filter(phone='10000888').exists())


class PreAssessmentViewGuardTests(SimpleTestCase):
    """预问诊视图未登录守卫：匿名访问跳转登录页（不连库）。"""

    def setUp(self):
        self.factory = RequestFactory()

    def test_form_view_anonymous_redirects(self):
        from accounts import views
        with patch('accounts.views._current_patient', return_value=None):
            req = self.factory.get('/accounts/appointments/101/pre-assessment/')
            resp = views.pre_assessment_view(req, 101)
        self.assertEqual(resp.status_code, 302)
        self.assertIn('login', resp.url)

    def test_detail_view_anonymous_redirects(self):
        from accounts import views
        with patch('accounts.views._current_patient', return_value=None):
            req = self.factory.get('/accounts/appointments/101/pre-assessment/detail/')
            resp = views.pre_assessment_detail_view(req, 101)
        self.assertEqual(resp.status_code, 302)
        self.assertIn('login', resp.url)


class BookingSlotSwitchTests(TransactionTestCase):
    """确认预约页可切换同医生同科室的其他可约时段。"""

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
        from core.models import (
            SysUser, Patient, Department, Doctor, ScheduleSlot)

        with connection.cursor() as cur:
            cur.execute('SET FOREIGN_KEY_CHECKS = 0')
            for t in ('appointment', 'schedule_slot', 'doctor',
                      'department', 'patient', 'sys_user'):
                cur.execute(f'TRUNCATE TABLE `{t}`')
            cur.execute('SET FOREIGN_KEY_CHECKS = 1')

        now = timezone.now()
        today = timezone.localdate()

        SysUser.objects.create(
            user_id=101, name='王芳', phone='10000101', password='x',
            role_type=1, status=1)
        Patient.objects.create(
            patient_id=101, id_card_no='12010219900101001', gender='女',
            age=28, allergy='无', address='天津', medical_history='无',
            medical_no='M00101', created_at=now)

        SysUser.objects.create(
            user_id=201, name='孙倩', phone='10000201', password='x',
            role_type=2, status=1)
        Department.objects.create(
            dept_id=1, dept_name='骨科', status=1, created_at=now)
        Doctor.objects.create(
            doctor_id=201, dept_id=1, title='主治医师', work_status=1)

        def make_slot(day, period, remaining, status=1, reg_type='普通'):
            return ScheduleSlot.objects.create(
                doctor_id=201, dept_id=1, work_date=today + timedelta(days=day),
                period=period, reg_type=reg_type, total_quota=20,
                booked_qty=20 - remaining, remaining_quota=remaining,
                fee=20, status=status, created_at=now)

        self.s1 = make_slot(3, '下午', 19)
        self.s2 = make_slot(4, '上午', 17)
        # 停诊/无号/过期时段均不应出现在切换列表
        self.s_stopped = make_slot(5, '下午', 19, status=0)
        self.s_empty = make_slot(6, '上午', 0)
        self.s_expired = make_slot(-1, '上午', 19)

        self.client = Client()
        session = self.client.session
        session['patient_id'] = 101
        session['role_type'] = 1
        session.save()

    def test_booking_page_lists_other_bookable_slots(self):
        resp = self.client.get(f'/accounts/booking/{self.s1.slot_id}/')
        self.assertEqual(resp.status_code, 200)

        option_ids = {s.slot_id for s in resp.context['slot_options']}
        self.assertEqual(option_ids, {self.s1.slot_id, self.s2.slot_id})

        self.assertContains(resp, '选择就诊时段')
        self.assertContains(resp, f'/accounts/booking/{self.s2.slot_id}/')
        # 表单仍提交到当前选中的 s1
        self.assertContains(
            resp, f'/accounts/booking/{self.s1.slot_id}/submit/')

    def test_switch_to_second_slot_rerenders_context_and_form(self):
        resp = self.client.get(f'/accounts/booking/{self.s2.slot_id}/')
        self.assertEqual(resp.status_code, 200)

        self.assertEqual(resp.context['slot'].slot_id, self.s2.slot_id)
        self.assertContains(
            resp, (timezone.localdate() + timedelta(days=4)).strftime('%Y-%m-%d'))
        self.assertContains(
            resp, f'/accounts/booking/{self.s2.slot_id}/submit/')
        # 切换后 s2 为高亮当前项，且仍可切回 s1
        self.assertContains(resp, f'/accounts/booking/{self.s1.slot_id}/')

    def test_anonymous_booking_redirects_to_login(self):
        self.client.session.flush()
        resp = self.client.get(f'/accounts/booking/{self.s1.slot_id}/')
        self.assertEqual(resp.status_code, 302)
        self.assertIn('login', resp.url)
