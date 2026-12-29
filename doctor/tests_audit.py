"""医生自助注册 + 管理员审核 的端到端测试（成员2 新增功能）。

业务表 managed=False，测试库不自动建表；沿用 doctor/tests.py 的做法，
用 docs/sql/create_tables_reg.sql 在 TransactionTestCase 里手动建表。

覆盖：
1. 自助注册落「待审核」+ sys_user.status=0（停用），但账号仍可登录看审核状态与消息；
2. 待审核医生访问接诊业务一律被弹回工作台；
3. 管理员通过后：状态、在岗、账号启用、可排班、可进患者列表，并收到「审核通知」消息；
4. 管理员驳回：必须填理由，账号保持停用，医生可登录读到驳回理由；
5. 排班表单只列「已通过」医生，强行提交待审核医生会被拦下。
"""
import re
from pathlib import Path

from django.db import connection
from django.test import Client, TransactionTestCase
from django.utils import timezone

from core.models import Admin, Department, Doctor, Patient, SysMessage, SysUser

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
                      'sys_user', 'department', 'sys_message'):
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
                      'sys_user', 'department', 'sys_message'):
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
    def _register(self, phone='20000901', name='新医生', id_card=None):
        return self.client.post('/doctor/register/', {
            'name': name, 'phone': phone, 'password': 'demo123456',
            'password2': 'demo123456', 'dept_id': '1', 'title': '主治医师',
            'skill': '反酸烧心', 'gender': '女',
            'id_card': id_card or ('2' + phone.zfill(17)),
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
        self.assertEqual(user.status, 0, '注册后账号为停用状态，等审核通过才启用')

        doctor = Doctor.objects.get(doctor_id=user.user_id)
        self.assertEqual(doctor.audit_status, PENDING)
        self.assertEqual(doctor.work_status, 0)
        self.assertEqual(doctor.is_expert, 0)
        self.assertEqual(doctor.id_card_no, '2' + '20000901'.zfill(17))

    def test_01a_register_rejects_id_card_used_by_patient(self):
        SysUser.objects.create(
            user_id=101, name='患者', phone='10000901', password='x',
            role_type=1, status=1)
        Patient.objects.create(
            patient_id=101, id_card_no='111111111111111111', gender='男',
            age=73, allergy='无', address='天津', medical_history='无',
            medical_no='M000901', created_at=timezone.now())

        resp = self._register(id_card='111111111111111111')

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, '已登记为患者账号')
        self.assertEqual(Doctor.objects.count(), 0)

    def test_01b_pending_doctor_can_login_and_see_messages(self):
        """注册后停用，但能登录：工作台看审核状态、消息页能读消息，接诊页被挡回工作台。"""
        self._register()
        user = SysUser.objects.get(phone='20000901')

        login = self.client.post('/accounts/staff/doctor/', {
            'phone': '20000901', 'secret': 'demo123456'})
        self.assertEqual(login.status_code, 302, '停用的待审核医生应能登录')

        c = self._doctor_session(user.user_id)
        self.assertEqual(c.get('/doctor/messages/').status_code, 200)
        self.assertEqual(c.get('/doctor/').status_code, 200)
        blocked = c.get('/doctor/patients/')
        self.assertEqual(blocked.status_code, 302)
        self.assertEqual(blocked.url, '/doctor/')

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
        self.assertEqual(SysUser.objects.get(pk=user.user_id).status, 1,
                         '审核通过 = 账号由停用改为启用')

        # 通过后医生收到一条「审核通知」
        msg = SysMessage.objects.filter(user_id=user.user_id,
                                        category='审核通知').first()
        self.assertIsNotNone(msg)
        self.assertIn('已通过', msg.title)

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

        # 驳回也给医生发消息，写明理由；账号停用但可登录读消息
        msg = SysMessage.objects.filter(user_id=user.user_id,
                                        category='审核通知').first()
        self.assertIsNotNone(msg)
        self.assertIn('未通过', msg.title)
        self.assertIn('职称与工牌不符', msg.content)
        c = self._doctor_session(user.user_id)
        page = c.get('/doctor/messages/')
        self.assertEqual(page.status_code, 200)
        self.assertIn('职称与工牌不符',
                      page.content.decode('utf-8'))

    def test_07_rejected_doctor_can_reapply(self):
        """驳回后医生可自行提交复核：状态回到待审核，账号仍停用，管理员可再通过。"""
        self._register()
        user = SysUser.objects.get(phone='20000901')
        admin = self._admin_session()
        admin.post('/adminpanel/doctor-audit/%d/reject/' % user.user_id,
                   {'tab': 'pending', 'note': '职称与工牌不符'})

        c = self._doctor_session(user.user_id)
        # 驳回状态下工作台给出复核入口
        page = c.get('/doctor/')
        self.assertIn('提交复核申请', page.content.decode('utf-8'))

        resp = c.post('/doctor/audit/reapply/')
        self.assertEqual(resp.status_code, 302)
        doctor = Doctor.objects.get(pk=user.user_id)
        self.assertEqual(doctor.audit_status, PENDING)
        self.assertEqual(SysUser.objects.get(pk=user.user_id).status, 0,
                         '提交复核不清除停用，等管理员通过才启用')

        # 复核后管理员再通过即可正常接诊
        admin.post('/adminpanel/doctor-audit/%d/approve/' % user.user_id,
                   {'tab': 'pending'})
        Doctor.objects.get(pk=user.user_id).refresh_from_db()
        self.assertEqual(Doctor.objects.get(pk=user.user_id).audit_status, PASSED)
        self.assertEqual(c.get('/doctor/patients/').status_code, 200)

    def test_06_admin_disable_notifies_and_blocks_business_pages(self):
        """管理员停用已通过医生：发「账号通知」，业务页被挡回消息页。"""
        self._register()
        user = SysUser.objects.get(phone='20000901')
        admin = self._admin_session()
        admin.post('/adminpanel/doctor-audit/%d/approve/' % user.user_id,
                   {'tab': 'pending'})

        resp = admin.post('/adminpanel/accounts/%d/toggle/' % user.user_id)
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(SysUser.objects.get(pk=user.user_id).status, 0)

        msg = SysMessage.objects.filter(user_id=user.user_id,
                                        category='账号通知').last()
        self.assertIsNotNone(msg)
        self.assertIn('已停用', msg.title)

        c = self._doctor_session(user.user_id)
        blocked = c.get('/doctor/patients/')
        self.assertEqual(blocked.status_code, 302)
        self.assertIn('/doctor/messages/', blocked.url)
        self.assertEqual(c.get('/doctor/messages/').status_code, 200)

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
