# -*- coding: utf-8 -*-
"""集成测试（任务书第七节）：完整业务链路，同时校验页面输出与数据库终态。

5 条主链路：
1) 患者注册 → AI 科室推荐 → 预约挂号 → 「我的预约」可见
2) 预约成功 → AI 预问诊 → 医师查看并保存接诊意见
3) 预约 → 扫码取号 → 医师确认就诊 → 管理员统计可核对
4) 管理员停诊 → 患者与医师收到通知 → 管理员代改约
5) 医师注册 → 管理员审核 → 新增排班 → 患者预约成功
"""

import datetime
from unittest import mock

from django.urls import reverse
from django.utils import timezone

from core.account_security import correct_id_check_digit, hash_password
from core.booking_service import create_appointment, reschedule_appointment
from core.checkin_service import confirm_checkin, make_checkin_token
from core.models import (
    Appointment, Department, Doctor, Patient, PreAssessment, ScheduleSlot,
    SysMessage, SysUser,
)
from core.pre_assessment_service import submit_or_update
from core.test_support import RegDBTestCase


def valid_id_card(base17):
    """把 17 位前缀补成校验位合法的 18 位身份证号。"""
    return correct_id_check_digit(base17)


class IntegrationFlowTests(RegDBTestCase):

    ADMIN_ID = 30000001

    def setUp(self):
        super().setUp()
        self.make_dept(dept_name='消化内科', alias='胃肠,消化',
                       disease_keywords='反酸,腹胀,胃痛,胃炎')
        self.make_doctor(skill='反酸,腹胀,胃痛')
        self.make_patient()
        self.make_user(self.ADMIN_ID, '管理员', '30000001', role_type=0)
        from core.models import Admin
        Admin.objects.create(admin_id=self.ADMIN_ID, account='admin',
                             created_at=timezone.now())

    # ------------------------------------------------------------------
    def login_patient(self, pid=101):
        s = self.client.session
        s['role_type'], s['patient_id'] = 1, pid
        s['user_id'], s['staff_id'], s['name'] = pid, pid, '王芳'
        s.save()

    def login_doctor(self, did=201):
        s = self.client.session
        s['role_type'], s['staff_doctor_id'] = 2, did
        s['staff_id'], s['user_id'], s['name'] = did, did, '陈医生'
        s.save()

    def login_admin(self):
        s = self.client.session
        s['role_type'], s['staff_admin_id'] = 0, self.ADMIN_ID
        s['staff_id'], s['user_id'], s['name'] = self.ADMIN_ID, self.ADMIN_ID, '管理员'
        s.save()

    def logout(self):
        self.client.session.flush()

    # ------------------------------------------------------------------
    # 链路 1：注册 → AI 科室推荐 → 预约 → 我的预约
    # ------------------------------------------------------------------
    def test_flow1_register_recommend_book(self):
        id_card = valid_id_card('12010219950505005')
        resp = self.client.post('/accounts/register/', {
            'name': '孙悦', 'phone': '10000201', 'password': 'abc12345',
            'confirm_password': 'abc12345', 'gender': '女', 'age': '30',
            'id_card': id_card, 'allergy': '无', 'address': '天津',
        })
        self.assertEqual(resp.status_code, 302)
        user = SysUser.objects.get(phone='10000201')
        self.assertEqual(user.role_type, 1)
        self.assertEqual(hash_password('abc12345')[:6], user.password[:6])
        self.assertTrue(Patient.objects.filter(patient_id=user.user_id).exists())

        # AI 科室推荐（关键词+语义融合；此处用真实规则路径，避免依赖远程模型）
        from core.recommendation_service import recommend
        result = recommend('最近反酸、腹胀，还有点胃痛')
        dept_ids = [item['dept_id'] for item in result['results']]
        self.assertEqual(dept_ids[0], 1)

        slot = self.make_slot(work_date=timezone.localdate()
                              + datetime.timedelta(days=1))
        appt = create_appointment(user.user_id, slot.slot_id)
        self.assertEqual(appt.status, '预约')
        self.assertEqual(appt.dept_id, 1)

        self.login_patient(user.user_id)
        page = self.client.get('/accounts/appointments/')
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, appt.order_no)
        self.assertContains(page, '消化内科')

    # ------------------------------------------------------------------
    # 链路 2：预约 → 预问诊 → 医师接诊意见
    # ------------------------------------------------------------------
    def test_flow2_pre_assessment_and_doctor_comment(self):
        slot = self.make_slot(work_date=timezone.localdate()
                              + datetime.timedelta(days=1))
        appt = create_appointment(101, slot.slot_id)
        raw = {
            'chief_complaint': '反酸、腹胀 3 天',
            'present_illness': '饭后加重，无呕吐',
            'allergy_history': '无',
            'past_history': '慢性胃炎',
        }
        with mock.patch('core.pre_assessment_service._remote_structured',
                        return_value=None):
            pre = submit_or_update(101, appt.appointment_id, raw)
        self.assertEqual(pre.matched_dept, '消化内科')
        self.assertEqual(PreAssessment.objects.filter(
            appointment_id=appt.appointment_id).count(), 1)

        self.login_doctor()
        detail = self.client.get(
            reverse('doctor:appointment_detail', args=[appt.appointment_id]))
        self.assertEqual(detail.status_code, 200)
        self.assertContains(detail, '反酸')

        resp = self.client.post(
            reverse('doctor:appointment_review', args=[appt.appointment_id]),
            {'review_comment': '建议胃镜检查，先按慢性胃炎对症处理。'})
        self.assertEqual(resp.status_code, 302)
        pre.refresh_from_db()
        self.assertIn('胃镜', pre.review_comment)
        # 保存意见不等于就诊，预约状态不变
        appt.refresh_from_db()
        self.assertEqual(appt.status, '预约')

    # ------------------------------------------------------------------
    # 链路 3：取号 → 确认就诊 → 管理员统计
    # ------------------------------------------------------------------
    def test_flow3_checkin_visit_and_stats(self):
        slot = self.make_slot(work_date=timezone.localdate(), period='上午')
        appt = self.make_appointment(slot_id=slot.slot_id,
                                     visit_date=slot.work_date, status='预约')
        token = make_checkin_token(appt)
        with mock.patch('core.checkin_service.checkin_window_state',
                        return_value='open'), \
                mock.patch('core.checkin_service.is_visit_ended',
                           return_value=False):
            checked, changed = confirm_checkin(token)
        self.assertTrue(changed)
        self.assertEqual(checked.status, '已取号')

        self.login_doctor()
        self.client.post(reverse('doctor:appointment_mark_done',
                                 args=[appt.appointment_id]))
        appt.refresh_from_db()
        self.assertEqual(appt.status, '已就诊')

        from django.db import connection
        from django.conf import settings
        from pathlib import Path
        import re as _re
        sql = (Path(settings.BASE_DIR) / 'docs' / 'sql' / 'create_views.sql'
               ).read_text(encoding='utf-8')
        with connection.cursor() as cur:
            for name, body in _re.findall(
                    r'CREATE OR REPLACE VIEW\s+`(\w+)`\s+AS(.*?);', sql, _re.S):
                cur.execute('CREATE OR REPLACE VIEW `%s` AS %s' % (name, body))

        self.login_admin()  # 直接覆盖会话身份（flush 后新会话 cookie 不会回写）
        page = self.client.get('/adminpanel/stats/?tab=doctor')
        self.assertEqual(page.status_code, 200, getattr(page, 'url', '') + str(page.content[:300]))
        with connection.cursor() as cur:
            cur.execute('SELECT visit_cnt FROM v_doctor_reg_stats '
                        'WHERE doctor_id = 201')
            self.assertEqual(cur.fetchone()[0], 1)

    # ------------------------------------------------------------------
    # 链路 4：停诊 → 双端通知 → 管理员代改约
    # ------------------------------------------------------------------
    def test_flow4_stop_notify_and_admin_reschedule(self):
        date = timezone.localdate() + datetime.timedelta(days=1)
        old_slot = self.make_slot(slot_id=601, work_date=date, period='上午')
        new_slot = self.make_slot(slot_id=602, work_date=date, period='下午')
        appt = create_appointment(101, old_slot.slot_id)

        self.login_admin()
        resp = self.client.post(
            reverse('adminpanel:schedule_stop', args=[old_slot.slot_id]),
            {'reason': '医生临时会议'})
        self.assertEqual(resp.status_code, 302)
        old_slot.refresh_from_db()
        self.assertEqual(old_slot.status, 0)
        # 患者与医师都应收到停诊通知
        self.assertTrue(SysMessage.objects.filter(
            user_id=101, title__contains='停诊').exists())
        self.assertTrue(SysMessage.objects.filter(
            user_id=201, title__contains='停诊').exists())

        new_appt = reschedule_appointment(101, appt.appointment_id,
                                         new_slot.slot_id,
                                         admin_actor=self.ADMIN_ID)
        appt.refresh_from_db()
        self.assertEqual(appt.status, '已取消')
        self.assertEqual(new_appt.status, '预约')
        new_slot.refresh_from_db()
        self.assertEqual((new_slot.booked_qty, new_slot.remaining_quota), (1, 9))

    # ------------------------------------------------------------------
    # 链路 5：医师注册 → 审核 → 排班 → 患者预约
    # ------------------------------------------------------------------
    def test_flow5_doctor_register_approve_schedule_book(self):
        id_card = valid_id_card('12010219880808009')
        resp = self.client.post('/doctor/register/', {
            'name': '周医生', 'phone': '20000901', 'password': 'abc12345',
            'password2': 'abc12345', 'dept_id': '1', 'title': '主治医师',
            'skill': '反酸,胃痛', 'gender': '男', 'id_card': id_card,
        })
        self.assertEqual(resp.status_code, 302,
                         str((resp.context or {}).get('errors')))
        user = SysUser.objects.get(phone='20000901')
        doctor = Doctor.objects.get(doctor_id=user.user_id)
        self.assertEqual(doctor.audit_status, '待审核')

        self.login_admin()
        ok = self.client.post(
            reverse('adminpanel:doctor_audit_approve', args=[doctor.doctor_id]))
        self.assertEqual(ok.status_code, 302)
        doctor.refresh_from_db()
        self.assertEqual(doctor.audit_status, '已通过')
        self.assertTrue(SysMessage.objects.filter(
            user_id=doctor.doctor_id).exists())

        work_date = (timezone.localdate()
                     + datetime.timedelta(days=2)).strftime('%Y-%m-%d')
        added = self.client.post('/adminpanel/schedule/add/', {
            'dept_id': '1', 'doctor_id': str(doctor.doctor_id),
            'work_date': work_date, 'period': '上午',
            'total_quota': '5', 'fee': '30',
        })
        self.assertEqual(added.status_code, 302)
        slot = ScheduleSlot.objects.get(doctor_id=doctor.doctor_id)
        self.assertEqual(slot.total_quota, 5)
        self.assertEqual(slot.remaining_quota, 5)

        appt = create_appointment(101, slot.slot_id)
        self.assertEqual(appt.doctor_id, doctor.doctor_id)
        slot.refresh_from_db()
        self.assertEqual(slot.remaining_quota, 4)
        self.assertEqual(Appointment.objects.filter(
            doctor_id=doctor.doctor_id, status='预约').count(), 1)
