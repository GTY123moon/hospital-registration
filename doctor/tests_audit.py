"""医生自助注册 + 管理员审核 的端到端测试（成员2 新增功能）。

业务表 managed=False，测试库不自动建表；沿用 doctor/tests.py 的做法，
用 docs/sql/create_tables_reg.sql 在 TransactionTestCase 里手动建表。

覆盖：
1. 自助注册落「待审核」，账号可登录、但没有排班与接诊入口；
2. 待审核医生访问接诊业务一律被弹回工作台；
3. 管理员通过后：状态、在岗、可排班、可进患者列表；
4. 管理员驳回：必须填理由，驳回后账号停用（不能登录）；
5. 排班表单只列「已通过」医生，强行提交待审核医生会被拦下。
"""
import re
from pathlib import Path

from django.db import connection
from django.test import Client, TransactionTestCase
from django.utils import timezone

from core.models import Admin, Department, Doctor, SysUser

SQL_FILE = (Path(__file__).resolve().parent.parent
            / 'docs' / 'sql' / 'create_tables_reg.sql')

PENDING = '待审核'
PASSED = '已通过'
REJECTED = '已驳回'


class DoctorAuditFlowTests(TransactionTestCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        text = SQL_FILE.read_text(encoding='utf-8')
        stmts = re.findall(r'CREATE TABLE.*?;', text, re.S)
        with connection.cursor() as cur:
            cur.execute('SET FOREIGN_KEY_CHECKS = 0')
            # 测试库可能由其它测试类按旧 DDL 建过表（没有 audit_status），先重建
            for t in ('operation_log', 'pre_assessment', 'appointment',
                      'schedule_slot', 'doctor', 'patient', 'admin',
                      'sys_user', 'department'):
                cur.execute('DROP TABLE IF EXISTS `%s`' % t)
            for stmt in stmts:
                stmt = re.sub(r'^CREATE TABLE', 'CREATE TABLE IF NOT EXISTS',
                              stmt, count=1)
                cur.execute(stmt)
            cur.execute('SET FOREIGN_KEY_CHECKS = 1')

    def setUp(self):
        with connection.cursor() as cur:
            cur.execute('SET FOREIGN_KEY_CHECKS = 0')
            for t in ('operation_log', 'pre_assessment', 'appointment',
                      'schedule_slot', 'doctor', 'patient', 'admin',
                      'sys_user', 'department'):
                cur.execute('TRUNCATE TABLE `%s`' % t)
            cur.execute('SET FOREIGN_KEY_CHECKS = 1')

        Department.objects.create(
            dept_id=1, dept_name='消化内科', alias='', description='',
            disease_keywords='反酸', status=1, created_at=timezone.now())
        # 管理员：会诊室 40000001 / 审核人
        SysUser.objects.create(user_id=401, name='门诊管理员', phone='40000001',
                               password='demo123456', role_type=0, status=1)
        Admin.objects.create(admin_id=401, account='admin401',
                             created_at=timezone.now())

    # ---------------- 工具 ----------------
    def _register(self, phone='20000901', name='新医生'):
        return self.client.post('/doctor/register/', {
            'name': name, 'phone': phone, 'password': 'demo123456',
            'password2': 'demo123456', 'dept_id': '1', 'title': '主治医师',
            'skill': '反酸烧心', 'gender': '女',
        })

    def _doctor_session(self, user_id):
        c = Client()
        s = c.session
        s['staff_id'] = user_id
        s['staff_doctor_id'] = user_id
        s['role_type'] = 2
        s.save()
        return c

    def _admin_session(self):
        c = Client()
        s = c.session
        s['staff_admin_id'] = 401
        s['role_type'] = 0
        s.save()
        return c

    # ---------------- 用例 ----------------
    def test_01_register_creates_pending_doctor(self):
        resp = self._register()
        self.assertEqual(resp.status_code, 302)
        self.assertIn('pending=1', resp.url)

        user = SysUser.objects.get(phone='20000901')
        self.assertEqual(user.role_type, 2)
        self.assertEqual(user.status, 1, '待审核医生账号本身应可登录，便于看审核状态')

        doctor = Doctor.objects.get(doctor_id=user.user_id)
        self.assertEqual(doctor.audit_status, PENDING)
        self.assertEqual(doctor.work_status, 0)
        self.assertEqual(doctor.is_expert, 0)

    def test_02_pending_doctor_cannot_reach_clinic_pages(self):
        self._register()
        user = SysUser.objects.get(phone='20000901')
        c = self._doctor_session(user.user_id)

        home = c.get('/doctor/')
        self.assertEqual(home.status_code, 200)
        self.assertIn('待审核', home.content.decode('utf-8'))

        for path in ('/doctor/patients/', '/doctor/reviews/',
                     '/doctor/appointments/999/'):
            resp = c.get(path)
            self.assertEqual(resp.status_code, 302, path)
            self.assertEqual(resp.url, '/doctor/', path)

    def test_03_admin_approve_unlocks_schedule_and_clinic(self):
        self._register()
        user = SysUser.objects.get(phone='20000901')
        admin = self._admin_session()

        page = admin.get('/adminpanel/doctor-audit/?tab=pending')
        self.assertEqual(page.status_code, 200)
        self.assertIn('新医生', page.content.decode('utf-8'))

        resp = admin.post('/adminpanel/doctor-audit/%d/approve/' % user.user_id,
                          {'tab': 'pending'})
        self.assertEqual(resp.status_code, 302)

        doctor = Doctor.objects.get(pk=user.user_id)
        self.assertEqual(doctor.audit_status, PASSED)
        self.assertEqual(doctor.work_status, 1, '通过后默认在岗，才能被排班')

        c = self._doctor_session(user.user_id)
        self.assertEqual(c.get('/doctor/patients/').status_code, 200)
        self.assertEqual(c.get('/doctor/appointments/999/').status_code, 404)

    def test_04_reject_needs_note_and_blocks_login(self):
        self._register()
        user = SysUser.objects.get(phone='20000901')
        admin = self._admin_session()
        url = '/adminpanel/doctor-audit/%d/reject/' % user.user_id

        no_note = admin.post(url, {'tab': 'pending', 'note': ''})
        self.assertIn('err=note', no_note.url)
        self.assertEqual(
            Doctor.objects.get(pk=user.user_id).audit_status, PENDING)

        ok = admin.post(url, {'tab': 'pending', 'note': '职称与工牌不符'})
        self.assertIn('ok=rejected', ok.url)
        doctor = Doctor.objects.get(pk=user.user_id)
        self.assertEqual(doctor.audit_status, REJECTED)
        self.assertEqual(doctor.audit_note, '职称与工牌不符')
        self.assertEqual(SysUser.objects.get(pk=user.user_id).status, 0)

    def test_05_schedule_form_only_lists_approved_doctors(self):
        self._register(phone='20000902', name='待审核医生')
        pending_user = SysUser.objects.get(phone='20000902')

        admin = self._admin_session()
        form = admin.get('/adminpanel/schedule/add/')
        html = form.content.decode('utf-8')
        self.assertNotIn('待审核医生', html)

        # 强行提交待审核医生：表单必须拦下
        resp = admin.post('/adminpanel/schedule/add/', {
            'doctor_id': str(pending_user.user_id), 'work_date': '2026-12-30',
            'period': '上午', 'total_quota': '10', 'fee': '20',
        })
        self.assertEqual(resp.status_code, 200)
        self.assertIn('通过审核后才能安排排班', resp.content.decode('utf-8'))
