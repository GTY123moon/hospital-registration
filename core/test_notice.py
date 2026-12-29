# -*- coding: utf-8 -*-
"""站内消息（停诊通知）回归测试。

覆盖三条链路：
1. 服务层：停诊通知写给当事医生 + 每位有效预约患者各一条，文案可读；
2. 管理端：停诊 POST 后落库，业务表口径不变（号源仍只置 status=0，不删预约单）；
3. 医生/患者端：消息页可读、未读角标与弹窗在首页出现，进入消息页后置为已读。

业务表 ``managed=False``，测试库不会自动建表，这里沿用 core/tests.py 的做法，
从 docs/sql/create_tables_reg.sql 手动建表（已含 sys_message）。
"""

import datetime
import re
from pathlib import Path

from django.conf import settings
from django.contrib.sessions.backends.db import SessionStore
from django.db import connection
from django.test import Client, TransactionTestCase
from django.utils import timezone

from core.message_service import notify_slot_stopped, unread_count


class NoticeFlowTest(TransactionTestCase):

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
        from core.models import (Admin, Appointment, Department, Doctor, Patient,
                                 ScheduleSlot, SysUser)
        with connection.cursor() as cur:
            cur.execute('SET FOREIGN_KEY_CHECKS = 0')
            for t in ('sys_message', 'operation_log', 'pre_assessment', 'appointment',
                      'schedule_slot', 'doctor', 'patient', 'admin',
                      'sys_user', 'department'):
                cur.execute('TRUNCATE TABLE `%s`' % t)
            cur.execute('SET FOREIGN_KEY_CHECKS = 1')

        now = timezone.now()
        tomorrow = datetime.date.today() + datetime.timedelta(days=1)
        self.tomorrow = tomorrow

        Department.objects.create(dept_id=1, dept_name='心血管内科', alias='',
                                  description='', disease_keywords='心悸',
                                  status=1, created_at=now)
        SysUser.objects.create(user_id=201, name='陈建国', phone='20000201',
                               password='x', role_type=2, status=1)
        Doctor.objects.create(doctor_id=201, dept_id=1, title='主任医师',
                              skill='高血压', work_status=1, gender='男',
                              is_expert=1)
        for uid, name in ((101, '王芳'), (102, '李强')):
            SysUser.objects.create(user_id=uid, name=name, phone='10000%d' % uid,
                                   password='x', role_type=1, status=1)
            Patient.objects.create(patient_id=uid, id_card_no='1201021990010%03d' % uid,
                                   gender='女', age=28, allergy='无', address='天津',
                                   medical_history='无', medical_no='M%05d' % uid,
                                   created_at=now)
        SysUser.objects.create(user_id=301, name='系统管理员', phone='30000001',
                               password='x', role_type=0, status=1)
        Admin.objects.create(admin_id=301, account='admin', created_at=now)

        self.slot = ScheduleSlot.objects.create(
            slot_id=101, doctor_id=201, dept_id=1, work_date=tomorrow,
            period='上午', reg_type='专家', total_quota=8, booked_qty=2,
            remaining_quota=6, fee=50, status=1, created_at=now)
        for i, pid in enumerate((101, 102), start=1):
            Appointment.objects.create(
                appointment_id=100 + i,
                order_no='REG1000000120261230%02d' % i,
                patient_id=pid, doctor_id=201, dept_id=1, slot_id=101,
                visit_date=tomorrow, period='上午', reg_type='专家',
                queue_no=i, fee=50, status='预约', created_at=now)
        # 已取消的单不再打扰
        Appointment.objects.create(
            appointment_id=109, order_no='REG100000012026123009',
            patient_id=101, doctor_id=201, dept_id=1, slot_id=101,
            visit_date=tomorrow, period='上午', reg_type='专家',
            queue_no=3, fee=50, status='已取消', created_at=now)

    # ---- 工具 ----
    def _client_with(self, key, uid, role_type, name=''):
        s = SessionStore()
        s[key] = uid
        s['user_id'] = uid
        s['staff_id'] = uid
        s['role_type'] = role_type
        if name:
            s['name'] = name
        s.save()
        c = Client()
        c.cookies[settings.SESSION_COOKIE_NAME] = s.session_key
        return c

    # ---- 用例 ----
    def test_service_writes_doctor_and_patient_messages(self):
        from core.models import Appointment, SysMessage
        affected = list(Appointment.objects.filter(slot_id=101, status='预约'))
        created = notify_slot_stopped(self.slot, '陈建国', '心血管内科', affected)

        self.assertEqual(created, 3)  # 医生 1 条 + 两位预约患者各 1 条
        self.assertEqual(SysMessage.objects.count(), 3)
        doctor_msg = SysMessage.objects.get(user_id=201)
        self.assertEqual(doctor_msg.role_type, 2)
        self.assertEqual(doctor_msg.category, '停诊通知')
        self.assertIn('共有 2 位患者预约', doctor_msg.content)
        patient_msgs = SysMessage.objects.filter(role_type=1)
        self.assertEqual(patient_msgs.count(), 2)
        self.assertIn('已停诊', patient_msgs.first().content)
        self.assertEqual(unread_count(101), 1)

    def test_admin_stop_pushes_messages_and_keeps_business_data(self):
        from core.models import Appointment, ScheduleSlot, SysMessage
        admin = self._client_with('staff_admin_id', 301, 0, '系统管理员')
        resp = admin.post('/adminpanel/schedule/101/stop/')
        self.assertEqual(resp.status_code, 302)

        self.assertEqual(ScheduleSlot.objects.get(pk=101).status, 0)
        # 预约单不因停诊被删除或改状态
        self.assertEqual(Appointment.objects.filter(slot_id=101).count(), 3)
        self.assertEqual(Appointment.objects.filter(slot_id=101,
                                                    status='预约').count(), 2)
        self.assertEqual(SysMessage.objects.count(), 3)
        self.assertTrue(SysMessage.objects.filter(user_id=201, is_read=0).exists())

    def test_doctor_and_patient_pages_show_badge_and_mark_read(self):
        from core.models import Appointment, SysMessage
        affected = list(Appointment.objects.filter(slot_id=101, status='预约'))
        notify_slot_stopped(self.slot, '陈建国', '心血管内科', affected)

        doctor = self._client_with('staff_doctor_id', 201, 2, '陈建国')
        html = doctor.get('/doctor/').content.decode('utf-8')
        self.assertIn('rail-badge', html)
        self.assertIn('noticeMask', html)
        self.assertIn('条新消息', html)

        page = doctor.get('/doctor/messages/')
        self.assertEqual(page.status_code, 200)
        self.assertIn('出诊安排停诊', page.content.decode('utf-8'))
        self.assertEqual(unread_count(201), 0)  # 打开即置已读

        patient = self._client_with('patient_id', 101, 1, '王芳')
        phtml = patient.get('/accounts/').content.decode('utf-8')
        self.assertIn('noticeMask', phtml)
        ppage = patient.get('/accounts/messages/')
        self.assertEqual(ppage.status_code, 200)
        self.assertIn('预约停诊', ppage.content.decode('utf-8'))
        self.assertEqual(SysMessage.objects.filter(user_id=101, is_read=0).count(), 0)

    def test_message_page_does_not_repeat_popup(self):
        """消息页本身不弹窗，避免刚关掉又弹一次。"""
        from core.models import Appointment
        affected = list(Appointment.objects.filter(slot_id=101, status='预约'))
        notify_slot_stopped(self.slot, '陈建国', '心血管内科', affected)
        doctor = self._client_with('staff_doctor_id', 201, 2, '陈建国')
        html = doctor.get('/doctor/messages/').content.decode('utf-8')
        self.assertNotIn('noticeMask', html)
