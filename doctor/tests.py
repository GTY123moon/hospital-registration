"""医生端重构后的视图测试。

业务表 managed=False，测试库不自动建表；沿用 core 测试的做法，
用 docs/sql/create_tables_reg.sql 在 TransactionTestCase 中手动建表。
"""
import datetime
import re
from pathlib import Path

from django.db import connection
from django.test import Client, TransactionTestCase
from django.utils import timezone

from core.models import (
    Appointment, Department, Doctor, OperationLog, Patient, PreAssessment,
    ScheduleSlot, SysUser,
)

SQL_FILE = (Path(__file__).resolve().parent.parent
            / 'docs' / 'sql' / 'create_tables_reg.sql')


class DoctorWorkspaceTests(TransactionTestCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        text = SQL_FILE.read_text(encoding='utf-8')
        stmts = re.findall(r'CREATE TABLE.*?;', text, re.S)
        with connection.cursor() as cur:
            cur.execute('SET FOREIGN_KEY_CHECKS = 0')
            for stmt in stmts:
                # 与 core 的事务型测试共用测试库，表可能已由其他测试类建立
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
                cur.execute(f'TRUNCATE TABLE `{t}`')
            cur.execute('SET FOREIGN_KEY_CHECKS = 1')

        self.today = timezone.localdate()
        self.tomorrow = self.today + datetime.timedelta(days=1)
        self.day_after = self.today + datetime.timedelta(days=2)

        Department.objects.create(
            dept_id=1, dept_name='消化内科', alias='', description='',
            disease_keywords='反酸', status=1, created_at=timezone.now())
        SysUser.objects.create(
            user_id=201, name='陈建国', phone='20000201', password='x',
            role_type=2, status=1)
        Doctor.objects.create(
            doctor_id=201, dept_id=1, title='主任医师', skill='反酸腹胀',
            work_status=1, gender='男', is_expert=1)
        SysUser.objects.create(
            user_id=202, name='李医生', phone='20000202', password='x',
            role_type=2, status=1)
        Doctor.objects.create(
            doctor_id=202, dept_id=1, title='主治医师', skill='骨科',
            work_status=1, gender='女', is_expert=0)

        self._make_patient(101, '王芳')
        self._make_patient(102, '李强')

        self.slot = ScheduleSlot.objects.create(
            slot_id=101, doctor_id=201, dept_id=1, work_date=self.tomorrow,
            period='上午', reg_type='专家', total_quota=20, booked_qty=1,
            remaining_quota=19, fee=50, status=1, created_at=timezone.now())
        self.other_slot = ScheduleSlot.objects.create(
            slot_id=202, doctor_id=202, dept_id=1, work_date=self.tomorrow,
            period='下午', reg_type='普通', total_quota=20, booked_qty=0,
            remaining_quota=20, fee=20, status=1, created_at=timezone.now())

        # 201 的一条后续预约（含待复核预问诊）
        self.appt = self._make_appt(
            101, 101, 101, self.tomorrow, '上午', queue_no=1, status='预约')
        self.pre = PreAssessment.objects.create(
            pre_id=1001, appointment_id=self.appt.appointment_id,
            chief_complaint='反复反酸、饭后腹胀', present_illness='一周',
            allergy_history='无', past_history='胃炎', risk_level='中低危',
            ai_summary='反酸腹胀，建议消化内科随访。', review_result=None,
            created_at=timezone.now())

        # 一条已取消
        self._make_appt(
            102, 102, 101, self.day_after, '下午', queue_no=2, status='已取消')

        # 202 的预约（用于越权校验）
        self.other_appt = self._make_appt(
            202, 101, 202, self.tomorrow, '下午', queue_no=9,
            status='预约', doctor_id=202)

        self.client = Client()
        session = self.client.session
        session['staff_doctor_id'] = 201
        session.save()

    def _make_patient(self, uid, name):
        SysUser.objects.create(
            user_id=uid, name=name, phone=f'10000{uid}', password='x',
            role_type=1, status=1)
        Patient.objects.create(
            patient_id=uid, id_card_no=f'1201021990010{uid:03d}',
            gender='女', age=28, allergy='无', address='天津',
            medical_history='无', medical_no=f'M{uid:05d}',
            created_at=timezone.now())

    def _make_appt(self, aid, pid, slot_id, visit_date, period,
                   queue_no, status, doctor_id=201):
        return Appointment.objects.create(
            appointment_id=aid,
            order_no=f'REG{aid:021d}',
            patient_id=pid, doctor_id=doctor_id, dept_id=1, slot_id=slot_id,
            visit_date=visit_date, period=period, reg_type='专家',
            queue_no=queue_no, fee=50, status=status, created_at=timezone.now())

    # ---- 访问控制 ----
    def test_anonymous_redirected_to_login(self):
        anon = Client()
        for url in ('/doctor/', '/doctor/patients/', '/doctor/reviews/',
                     '/doctor/schedule/', '/doctor/profile/'):
            resp = anon.get(url)
            self.assertEqual(resp.status_code, 302, url)
            self.assertIn('/accounts/staff/doctor', resp.url, url)

    def test_five_pages_render(self):
        for url in ('/doctor/', '/doctor/patients/', '/doctor/reviews/',
                    '/doctor/schedule/', '/doctor/profile/'):
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 200, url)

    # ---- 预约患者页 ----
    def test_patient_tabs_and_name_search(self):
        resp = self.client.get('/doctor/patients/?tab=later')
        self.assertContains(resp, '王芳')

        canceled = self.client.get('/doctor/patients/?tab=canceled')
        self.assertContains(canceled, '李强')

        search = self.client.get('/doctor/patients/?tab=all&q=王芳')
        self.assertContains(search, '王芳')
        self.assertNotContains(search, '李强')

    def test_patient_pagination_ten_per_page(self):
        # 已有 1 条后续（101），再造 11 条 => 12 条后续，首页 10、次页 2。
        # 同患者同号源有唯一约束，因此每条使用独立 slot 与具体时段。
        for idx, i in enumerate(range(200, 211)):
            slot_id = 300 + idx
            ScheduleSlot.objects.create(
                slot_id=slot_id, doctor_id=201, dept_id=1,
                work_date=self.day_after, period=f'08:{idx:02d}',
                reg_type='普通', total_quota=20, booked_qty=0,
                remaining_quota=20, fee=20, status=1,
                created_at=timezone.now())
            self._make_appt(400 + idx, 101, slot_id, self.day_after,
                             f'08:{idx:02d}', queue_no=i, status='预约')
        page1 = self.client.get('/doctor/patients/?tab=later')
        self.assertEqual(len(page1.context['rows']), 10)
        page2 = self.client.get('/doctor/patients/?tab=later&page=2')
        self.assertEqual(len(page2.context['rows']), 2)

    # ---- 接诊意见（已取消采纳/修正/否决） ----
    def test_opinion_tabs_save_comment_without_review_result(self):
        listing = self.client.get('/doctor/reviews/?tab=pending')
        self.assertContains(listing, '王芳')
        self.assertEqual(listing.context['counts']['pending'], 1)
        self.assertEqual(listing.context['counts']['filled'], 0)

        # 空意见不允许保存，且不能伪造复核状态
        empty = self.client.post(
            f'/doctor/appointments/{self.appt.appointment_id}/review/',
            {'review_comment': '   '})
        self.assertEqual(empty.status_code, 302)
        self.pre.refresh_from_db()
        self.assertIsNone(self.pre.review_comment)
        self.assertIsNone(self.pre.review_result)

        # 只提交意见文本（不带 review_result）也能保存
        resp = self.client.post(
            f'/doctor/appointments/{self.appt.appointment_id}/review/',
            {'review_comment': '结合面诊考虑胃食管反流，建议清淡饮食并随访。'})
        self.assertEqual(resp.status_code, 302)
        self.pre.refresh_from_db()
        self.assertIn('胃食管反流', self.pre.review_comment)
        # 新流程不得为了通过旧枚举约束而写入“已采纳”
        self.assertIsNone(self.pre.review_result)

        log = OperationLog.objects.filter(
            target_type='pre_assessment', target_id=self.pre.pre_id,
            action='保存接诊意见').first()
        self.assertIsNotNone(log)

        filled = self.client.get('/doctor/reviews/?tab=filled')
        self.assertContains(filled, '王芳')
        self.assertEqual(filled.context['counts']['filled'], 1)
        pending = self.client.get('/doctor/reviews/?tab=pending')
        self.assertNotContains(pending, '王芳')

    def test_detail_page_has_no_review_options_or_raw_json(self):
        import json
        self.pre.structured_report = json.dumps({
            'raw': {'chief_complaint': '大夫我嗓子哑了三天'},
            'structured': {'chief_complaint': '声音嘶哑'},
            'summary': '声音嘶哑，建议耳鼻喉科评估。',
            'risk_level': '中低危', 'matched_dept': '耳鼻咽喉科',
            'source': '硅基流动', 'generated_at': '2026-12-28T08:00:00+00:00',
        }, ensure_ascii=False)
        self.pre.save(update_fields=['structured_report'])

        resp = self.client.get(
            f'/doctor/appointments/{self.appt.appointment_id}/')
        self.assertEqual(resp.status_code, 200)
        # 可读字段存在
        self.assertContains(resp, '声音嘶哑')
        self.assertContains(resp, '建议耳鼻喉科评估')
        self.assertContains(resp, '耳鼻咽喉科')
        # 旧复核单选项与原始 JSON 技术字段不直接展示
        self.assertNotContains(resp, 'name="review_result"')
        self.assertNotContains(resp, '已采纳')
        self.assertNotContains(resp, 'generated_at')
        self.assertNotContains(resp, '&quot;raw&quot;')
        self.assertNotContains(resp, '"raw"')
        # 新文案
        self.assertContains(resp, '保存接诊意见')
        self.assertContains(resp, '医生接诊记录')

    def test_legacy_review_result_preserved_when_saving_comment(self):
        # 历史已采纳记录：旧枚举保留在库中，但页面不再要求/展示采纳操作
        self.pre.review_result = '已采纳'
        self.pre.review_comment = ''
        self.pre.save(update_fields=['review_result', 'review_comment'])

        detail = self.client.get(
            f'/doctor/appointments/{self.appt.appointment_id}/')
        self.assertNotContains(detail, 'name="review_result"')

        resp = self.client.post(
            f'/doctor/appointments/{self.appt.appointment_id}/review/',
            {'review_comment': '面诊后补充：注意饮食。'})
        self.assertEqual(resp.status_code, 302)
        self.pre.refresh_from_db()
        self.assertEqual(self.pre.review_comment, '面诊后补充：注意饮食。')
        # 不覆盖、不清空历史复核分类
        self.assertEqual(self.pre.review_result, '已采纳')

        # 旧书签 ?tab=已采纳 收敛到“已填写意见”，不报错
        old_tab = self.client.get('/doctor/reviews/?tab=已采纳')
        self.assertEqual(old_tab.status_code, 200)
        self.assertEqual(old_tab.context['tab'], 'filled')

    # ---- 排班 ----
    def test_schedule_default_range_is_today(self):
        # 首次进入：日期框留空（显示「年/月/日」占位），列表按默认「未来 30 天」取数
        resp = self.client.get('/doctor/schedule/')
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.context['start_date'], '')
        self.assertEqual(resp.context['end_date'], '')
        self.assertEqual(resp.context['range_value'], '30')
        self.assertContains(resp, '年/月/日')
        self.assertEqual(resp.context['stats']['slot_count'], 1)

    def test_schedule_page_lists_own_slots(self):
        resp = self.client.get('/doctor/schedule/')
        self.assertContains(resp, '专家')
        self.assertEqual(resp.context['stats']['slot_count'], 1)

    def test_schedule_stopped_filter_does_not_crash(self):
        # 回归：status__ne 非法 lookup 曾导致停诊筛选 500
        ScheduleSlot.objects.create(
            slot_id=301, doctor_id=201, dept_id=1, work_date=self.tomorrow,
            period='下午', reg_type='普通', total_quota=10, booked_qty=0,
            remaining_quota=10, fee=20, status=0, created_at=timezone.now())
        resp = self.client.get('/doctor/schedule/?state=stopped')
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.context['rows']), 1)
        self.assertEqual(resp.context['rows'][0]['state'], '停诊')
        # 可预约筛选不应包含停诊场次（下拉选项里的“停诊”文字不计）
        available = self.client.get('/doctor/schedule/?state=available')
        self.assertEqual(available.status_code, 200)
        self.assertEqual(len(available.context['rows']), 1)
        self.assertEqual(available.context['rows'][0]['state'], '可预约')

    # ---- 越权 ----
    def test_doctor_cannot_open_other_doctor_appointment(self):
        resp = self.client.get(
            f'/doctor/appointments/{self.other_appt.appointment_id}/')
        self.assertEqual(resp.status_code, 404)

    # ---- 个人中心 ----
    def test_profile_get_renders_centered_layout(self):
        resp = self.client.get('/doctor/profile/')
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'uc-shell')
        self.assertContains(resp, '消化内科')
        # 科室与门诊类型只读
        self.assertContains(resp, '由管理员维护')
        self.assertContains(resp, '专家门诊')

    def test_profile_post_updates_basic_and_practice_fields(self):
        resp = self.client.post('/doctor/profile/', {
            'name': '陈建国',
            'phone': '20000201',
            'gender': '男',
            'title': '副主任医师',
            'skill': '反酸、慢性胃炎、幽门螺杆菌',
        })
        self.assertEqual(resp.status_code, 302)
        self.assertIn('saved=1', resp.url)

        doc = Doctor.objects.get(doctor_id=201)
        self.assertEqual(doc.title, '副主任医师')
        self.assertEqual(doc.skill, '反酸、慢性胃炎、幽门螺杆菌')
        self.assertEqual(doc.gender, '男')
        # 科室/专家标记不被个人中心提交改动
        self.assertEqual(doc.dept_id, 1)
        self.assertEqual(doc.is_expert, 1)
        self.assertEqual(SysUser.objects.get(user_id=201).name, '陈建国')

    def test_profile_post_invalid_phone_rerenders_without_update(self):
        resp = self.client.post('/doctor/profile/', {
            'name': '陈建国', 'phone': '12', 'gender': '男',
            'title': '主任医师', 'skill': 'x',
        })
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, '账号必须是 8 位纯数字')
        self.assertEqual(Doctor.objects.get(doctor_id=201).title, '主任医师')

