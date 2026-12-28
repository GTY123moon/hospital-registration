from django.test import SimpleTestCase, TransactionTestCase, Client
from unittest.mock import patch
from django.test import RequestFactory
import re
from pathlib import Path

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
            for t in ('operation_log', 'patient', 'sys_user'):
                cur.execute(f'TRUNCATE TABLE `{t}`')
            cur.execute('SET FOREIGN_KEY_CHECKS = 1')

        SysUser.objects.create(
            user_id=101, name='王芳', phone='10000101', password='x',
            role_type=1, status=1)
        Patient.objects.create(
            patient_id=101, id_card_no='12010219900101001', gender='女',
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
        self.assertContains(resp, '8 位手机号')
        from core.models import Patient
        self.assertEqual(Patient.objects.get(patient_id=101).age, 28)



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
