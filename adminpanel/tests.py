"""管理端账号与日志模块的自检用例（不依赖数据库）。

业务表由 SQL 脚本直建、模型 managed=False，测试库不会自动建表，因此这里只断言
与数据库无关的口径：角色分段、表单字段清单、模板与路由是否齐备。
带数据的流程验证在开发机上按 `python manage.py runserver` 后手工执行，
记录见实验报告第 4 章。

运行：
    python manage.py test adminpanel -v 2
"""
from pathlib import Path
import re

from django.conf import settings
from django.db import connection
from django.test import Client, SimpleTestCase, TransactionTestCase
from django.urls import reverse
from django.utils import timezone

from adminpanel import views


class RoleRuleTests(SimpleTestCase):
    """账号角色与登录账号分段规则。"""

    def test_role_options_cover_three_roles(self):
        codes = [code for code, _ in views.ROLE_OPTIONS]
        self.assertEqual(sorted(codes), [0, 1, 2])

    def test_each_role_has_prefix(self):
        for role in (views.ROLE_ADMIN, views.ROLE_PATIENT, views.ROLE_DOCTOR):
            self.assertIn(role, views.ROLE_PREFIX)
            self.assertTrue(views.ROLE_PREFIX[role].isdigit())
            self.assertEqual(len(views.ROLE_PREFIX[role]), 1)

    def test_role_cn_matches_prefix(self):
        self.assertEqual(views.ROLE_CN[views.ROLE_PATIENT], '患者')
        self.assertEqual(views.ROLE_CN[views.ROLE_DOCTOR], '医师')
        self.assertEqual(views.ROLE_CN[views.ROLE_ADMIN], '管理员')

    def test_operator_types_align_with_log_values(self):
        """日志表里操作人类型的历史取值是 患者 / 医生 / 管理员，筛选必须匹配。"""
        self.assertEqual(set(views.OPERATOR_TYPES), {'患者', '医生', '管理员'})
        self.assertEqual(set(views.OPERATOR_CN), set(views.OPERATOR_TYPES))

    def test_target_types_have_labels(self):
        for code in views.TARGET_TYPES:
            self.assertIn(code, views.TARGET_CN)


class FormKeyTests(SimpleTestCase):
    """开通与编辑共用的表单字段清单。"""

    def test_form_keys_cover_three_role_fields(self):
        for key in ('name', 'phone', 'password'):
            self.assertIn(key, views.FORM_KEYS)
        for key in ('id_card', 'age', 'allergy', 'address', 'medical_history'):
            self.assertIn(key, views.FORM_KEYS)
        for key in ('dept_id', 'title', 'skill', 'is_expert'):
            self.assertIn(key, views.FORM_KEYS)
        self.assertIn('account', views.FORM_KEYS)


class TemplateAndRouteTests(SimpleTestCase):
    """模板文件与路由齐备，避免改模板时漏文件。"""

    def test_templates_exist(self):
        template_dir = Path(settings.BASE_DIR) / 'templates' / 'adminpanel'
        for name in ('account_list.html', 'account_edit.html',
                     'log_list.html', 'log_detail.html', 'dashboard.html',
                     'workload.html', '_date_range_cn.html', '_pager.html'):
            self.assertTrue((template_dir / name).exists(), name)

    def test_routes_registered(self):
        from adminpanel.urls import urlpatterns
        names = {p.name for p in urlpatterns}
        for name in ('dashboard', 'account_list', 'account_edit', 'account_toggle',
                     'log_list', 'log_detail', 'workload'):
            self.assertIn(name, names)

    def test_account_add_route_removed(self):
        """账号由患者与医师自助注册，管理端不再提供代建入口。"""
        from adminpanel.urls import urlpatterns
        names = {p.name for p in urlpatterns}
        self.assertNotIn('account_add', names)
        self.assertFalse((Path(settings.BASE_DIR) / 'templates' / 'adminpanel'
                          / 'account_form.html').exists())


class StatsRuleTests(SimpleTestCase):
    """履约与号源统计的口径常量。"""

    def test_stats_tabs_and_ranges(self):
        self.assertEqual([key for key, _ in views.STATS_TABS],
                         ['doctor', 'dept', 'patient'])
        self.assertEqual([key for key, _ in views.STATS_RANGES],
                         ['today', '7d', '30d', 'month'])

    def test_preset_range_today(self):
        import datetime
        day = datetime.date(2026, 12, 28)
        self.assertEqual(views._preset_range('today', day), (day, day))
        self.assertEqual(views._preset_range('month', day),
                         (datetime.date(2026, 12, 1), day))

    def test_rate_handles_zero_denominator(self):
        self.assertIsNone(views._rate(0, 0))
        self.assertEqual(views._rate(1, 4), 25.0)


class AccountEditDbTests(TransactionTestCase):
    """账号编辑：号别下拉保存、医患档案区分、停用自保护（直建业务表）。"""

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
        from core.models import Admin, Department, Doctor, Patient, SysUser
        with connection.cursor() as cur:
            cur.execute('SET FOREIGN_KEY_CHECKS = 0')
            for t in ('operation_log', 'doctor', 'patient', 'admin',
                      'sys_user', 'department'):
                cur.execute(f'TRUNCATE TABLE `{t}`')
            cur.execute('SET FOREIGN_KEY_CHECKS = 1')

        now = timezone.now()
        Department.objects.create(
            dept_id=1, dept_name='消化内科', alias='', description='',
            disease_keywords='', status=1, created_at=now)

        SysUser.objects.create(
            user_id=303, name='管理员', phone='30000001', password='x',
            role_type=0, status=1)
        Admin.objects.create(admin_id=303, account='admin303', created_at=now)

        SysUser.objects.create(
            user_id=201, name='陈医生', phone='20000201', password='x',
            role_type=2, status=1)
        Doctor.objects.create(
            doctor_id=201, id_card_no='200000000000000001',
            dept_id=1, title='主治医师', skill='慢病随访',
            work_status=1, gender='男', is_expert=1)

        SysUser.objects.create(
            user_id=101, name='王芳', phone='10000101', password='x',
            role_type=1, status=1)
        Patient.objects.create(
            patient_id=101, id_card_no='12010219900101001X', gender='女',
            age=28, allergy='无', address='天津', medical_history='无',
            medical_no='M00101', created_at=now)

        self.client = Client()
        session = self.client.session
        session['staff_admin_id'] = 303
        session.save()

    def _doctor_post(self, is_expert, id_card='200000000000000001'):
        return self.client.post(reverse('adminpanel:account_edit', args=[201]), {
            'action': 'save',
            'name': '陈医生',
            'phone': '20000201',
            'password': '',
            'gender': '男',
            'id_card': id_card,
            'dept_id': '1',
            'title': '副主任医师',
            'skill': '慢性胃炎',
            'is_expert': str(is_expert),
        })

    def test_doctor_page_renders_expert_select(self):
        resp = self.client.get(reverse('adminpanel:account_edit', args=[201]))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'name="is_expert"')
        self.assertContains(resp, '普通号')
        self.assertContains(resp, '专家号')
        # 初始 is_expert=1，专家号选项选中
        self.assertContains(
            resp, '<option value="1" selected>', html=False)

    def test_doctor_account_list_renders_pager(self):
        from core.models import Doctor, SysUser

        for idx in range(20):
            doctor_id = 202 + idx
            SysUser.objects.create(
                user_id=doctor_id,
                name='医生%02d' % doctor_id,
                phone='2000%04d' % doctor_id,
                password='x',
                role_type=2,
                status=1,
            )
            Doctor.objects.create(
                doctor_id=doctor_id,
                dept_id=1,
                title='主治医师',
                skill='',
                work_status=1,
                gender='女',
                is_expert=0,
            )

        resp = self.client.get(reverse('adminpanel:account_list'), {'role': 2})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.context['total'], 21)
        self.assertEqual(len(resp.context['page_obj'].object_list), 20)
        self.assertEqual(
            [size for size, _, _ in resp.context['page_obj'].size_links],
            [20, 30, 50],
        )
        self.assertContains(resp, '共 21 条，第 1 / 2 页')
        self.assertContains(resp, 'page=2')

    def test_expert_select_save_toggles_boolean_field(self):
        from core.models import Doctor
        r1 = self._doctor_post(0)
        self.assertEqual(r1.status_code, 302)
        doctor = Doctor.objects.get(doctor_id=201)
        self.assertEqual(doctor.is_expert, 0)
        self.assertEqual(doctor.id_card_no, '200000000000000001')

        r2 = self._doctor_post(1)
        self.assertEqual(r2.status_code, 302)
        self.assertEqual(Doctor.objects.get(doctor_id=201).is_expert, 1)

    def test_doctor_duplicate_id_card_is_rejected(self):
        from core.models import Doctor, SysUser

        SysUser.objects.create(
            user_id=202, name='李医生', phone='20000202', password='x',
            role_type=2, status=1)
        Doctor.objects.create(
            doctor_id=202, id_card_no='200000000000000002', dept_id=1,
            title='主治医师', skill='', work_status=1, gender='女', is_expert=0)

        resp = self._doctor_post(0, id_card='200000000000000002')

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, '已被医生账号登记')
        self.assertEqual(
            Doctor.objects.get(doctor_id=201).id_card_no,
            '200000000000000001',
        )

    def test_doctor_id_card_used_by_patient_is_rejected(self):
        from core.models import Doctor

        resp = self._doctor_post(0, id_card='12010219900101001X')

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, '已登记为患者账号')
        self.assertEqual(
            Doctor.objects.get(doctor_id=201).id_card_no,
            '200000000000000001',
        )

    def test_patient_id_card_used_by_doctor_is_rejected(self):
        from core.models import Patient

        resp = self.client.post(reverse('adminpanel:account_edit', args=[101]), {
            'action': 'save',
            'name': '王芳',
            'phone': '10000101',
            'password': '',
            'gender': '女',
            'id_card': '200000000000000001',
            'age': '31',
            'allergy': '青霉素',
            'address': '天津市南开区',
            'medical_history': '慢性胃炎',
        })

        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, '已登记为医生账号')
        self.assertEqual(
            Patient.objects.get(patient_id=101).id_card_no,
            '12010219900101001X',
        )

    def test_patient_page_shows_patient_archive_only(self):
        resp = self.client.get(reverse('adminpanel:account_edit', args=[101]))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, '患者档案')
        self.assertContains(resp, '药物过敏史')
        self.assertNotContains(resp, '医师档案')
        self.assertNotContains(resp, 'name="is_expert"')

    def test_patient_save_updates_archive(self):
        resp = self.client.post(reverse('adminpanel:account_edit', args=[101]), {
            'action': 'save',
            'name': '王芳',
            'phone': '10000101',
            'password': '',
            'gender': '女',
            'id_card': '120102199001010013',
            'age': '31',
            'allergy': '青霉素',
            'address': '天津市南开区',
            'medical_history': '慢性胃炎',
        })
        self.assertEqual(resp.status_code, 302)
        from core.models import Patient
        p = Patient.objects.get(patient_id=101)
        self.assertEqual(p.age, 31)
        self.assertEqual(p.allergy, '青霉素')

    def test_self_cannot_be_disabled(self):
        from core.models import SysUser
        resp = self.client.post(
            reverse('adminpanel:account_edit', args=[303]),
            {'action': 'toggle'})
        self.assertEqual(resp.status_code, 302)
        self.assertIn('err=self', resp.url)
        self.assertEqual(SysUser.objects.get(user_id=303).status, 1)


class PagingHelperTests(SimpleTestCase):
    """分页查询串工具：翻页丢 page、保留筛选、支持每页条数。"""

    def _request(self, query=''):
        from django.test import RequestFactory
        return RequestFactory().get('/x' + (('?' + query) if query else ''))

    def test_qs_with_drops_page_and_overrides(self):
        from adminpanel.paging import qs_with
        req = self._request('tab=doctor&page=3&kw=chen')
        out = qs_with(req, tab='dept')
        self.assertIn('tab=dept', out)
        self.assertIn('kw=chen', out)
        self.assertNotIn('page=', out)

    def test_invalid_page_size_falls_back(self):
        from adminpanel.paging import paginate
        req = self._request('page_size=999')
        page = paginate(req, list(range(25)), page_size=10,
                        size_choices=(10, 20, 50))
        self.assertEqual(page.paginator.per_page, 10)
        self.assertEqual(len(page.size_links), 3)


class StatsAndSchedulePageDbTests(TransactionTestCase):
    """统计页三分类、日期区间、分页参数与号源列表在空库下可渲染；越权被拦。"""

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
        from core.models import Admin, SysUser
        now = timezone.now()
        with connection.cursor() as cur:
            cur.execute('SET FOREIGN_KEY_CHECKS = 0')
            for t in ('appointment', 'schedule_slot', 'operation_log',
                      'doctor', 'patient', 'admin', 'sys_user', 'department'):
                cur.execute(f'TRUNCATE TABLE `{t}`')
            cur.execute('SET FOREIGN_KEY_CHECKS = 1')
        SysUser.objects.create(
            user_id=303, name='管理员', phone='30000001', password='x',
            role_type=0, status=1)
        Admin.objects.create(admin_id=303, account='admin303', created_at=now)
        self.client = Client()
        session = self.client.session
        session['staff_admin_id'] = 303
        session.save()

    def test_workload_tabs_and_ranges_render(self):
        for tab in ('doctor', 'dept', 'patient'):
            for qs in ('', '&range=7d', '&date_from=2026-12-01&date_to=2026-12-28',
                       '&page=1&page_size=20'):
                resp = self.client.get(reverse('adminpanel:workload')
                                       + '?tab=' + tab + qs)
                self.assertEqual(resp.status_code, 200, (tab, qs))
                self.assertContains(resp, '区间预约总量')

    def test_workload_reversed_dates_still_render(self):
        resp = self.client.get(
            reverse('adminpanel:workload')
            + '?date_from=2026-12-28&date_to=2026-12-01')
        self.assertEqual(resp.status_code, 200)

    def test_schedule_list_scopes_and_size(self):
        for scope in ('future', 'past', 'all'):
            resp = self.client.get(reverse('adminpanel:schedule_list')
                                   + '?scope=' + scope + '&page_size=15')
            self.assertEqual(resp.status_code, 200)
            self.assertContains(resp, '出诊场次')

    def test_patient_cannot_access_admin_workload(self):
        client = Client()
        session = client.session
        session['patient_id'] = 101
        session['role_type'] = 1
        session.save()
        resp = client.get(reverse('adminpanel:workload'))
        self.assertNotEqual(resp.status_code, 200)

    def _freeze_at(self, hour, minute=0):
        """把「现在」固定到当天某时刻，便于验证时段是否结束。"""
        from unittest import mock
        fixed = timezone.localtime().replace(
            hour=hour, minute=minute, second=0, microsecond=0)
        patcher = mock.patch('core.schedule_utils.timezone.now',
                             return_value=fixed)
        patcher.start()
        self.addCleanup(patcher.stop)
        return fixed

    def _seed_bookable_appointment(self, aid=1001, status='预约', day_offset=1,
                                   period='上午'):
        import datetime
        from core.models import (
            Appointment, Department, Doctor, Patient, ScheduleSlot, SysUser,
        )
        visit_day = timezone.localdate() + datetime.timedelta(days=day_offset)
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
        slot = ScheduleSlot.objects.create(
            slot_id=501, doctor_id=201, dept_id=1, work_date=visit_day,
            period=period, reg_type='普通', total_quota=20, booked_qty=1,
            remaining_quota=19, fee=50, status=1, created_at=timezone.now())
        appt = Appointment.objects.create(
            appointment_id=aid, order_no=f'REG{aid:021d}', patient_id=101,
            doctor_id=201, dept_id=1, slot_id=501, visit_date=visit_day,
            period=period, reg_type='普通', queue_no=1, fee=50,
            status=status, created_at=timezone.now())
        return appt, slot

    def test_appointment_list_cards_tabs_and_paging_size(self):
        self._seed_bookable_appointment()
        resp = self.client.get(reverse('adminpanel:appointment_list'))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, '预约单管理')
        self.assertContains(resp, '挂号费票面合计')
        # 默认每页 15 条，并给出 15/30/50 切换
        self.assertEqual(resp.context['page_obj'].page_size, 15)
        self.assertEqual([s[0] for s in resp.context['page_obj'].size_links],
                         [15, 30, 50])
        # 状态页签筛选
        resp2 = self.client.get(
            reverse('adminpanel:appointment_list') + '?status=已取消')
        self.assertEqual(resp2.status_code, 200)
        self.assertEqual(resp2.context['total'], 0)

    def test_admin_cancel_reuses_booking_service_and_writes_audit_log(self):
        from core.models import Appointment, OperationLog, ScheduleSlot
        appt, slot = self._seed_bookable_appointment()
        resp = self.client.post(
            reverse('adminpanel:appointment_cancel',
                    args=[appt.appointment_id]))
        # PRG：取消成功后重定向到详情页
        self.assertEqual(resp.status_code, 302)
        appt.refresh_from_db()
        slot.refresh_from_db()
        self.assertEqual(appt.status, '已取消')
        self.assertIsNotNone(appt.cancel_time)
        # 号源回补：booked 1->0，remaining 19->20
        self.assertEqual(slot.booked_qty, 0)
        self.assertEqual(slot.remaining_quota, 20)
        # 日志只记一条，且记到管理员名下（service 内统一按 admin_actor 落日志）
        self.assertFalse(OperationLog.objects.filter(
            target_type='appointment', target_id=appt.appointment_id,
            action='取消预约').exists())
        self.assertTrue(OperationLog.objects.filter(
            target_type='appointment', target_id=appt.appointment_id,
            action='管理员代取消预约').exists())

    def test_admin_can_cancel_on_the_visit_day(self):
        """当天就诊、且时段还没结束（上午 09:00 看上午号）：管理员可以直接取消。"""
        from core.models import Appointment, ScheduleSlot
        self._freeze_at(9)
        appt, slot = self._seed_bookable_appointment(aid=1010, day_offset=0)
        resp = self.client.post(
            reverse('adminpanel:appointment_cancel',
                    args=[appt.appointment_id]))
        self.assertEqual(resp.status_code, 302)
        appt.refresh_from_db()
        slot.refresh_from_db()
        self.assertEqual(appt.status, '已取消')
        self.assertEqual(slot.booked_qty, 0)
        self.assertEqual(slot.remaining_quota, 20)

    def test_admin_cannot_cancel_after_period_ended_same_day(self):
        """当天上午的号，过了 12:00 算时段已结束：拒绝取消。"""
        from core.models import Appointment, ScheduleSlot
        self._freeze_at(14, 0)
        appt, slot = self._seed_bookable_appointment(aid=1015, day_offset=0)
        resp = self.client.post(
            reverse('adminpanel:appointment_cancel',
                    args=[appt.appointment_id]))
        self.assertEqual(resp.status_code, 302)
        appt.refresh_from_db()
        slot.refresh_from_db()
        self.assertEqual(appt.status, '预约')
        self.assertEqual(slot.booked_qty, 1)
        self.assertEqual(slot.remaining_quota, 19)

    def test_admin_can_cancel_same_day_afternoon_before_1730(self):
        """当天下午的号，17:00 仍可取消；17:30 之后就不可。"""
        from core.models import Appointment, ScheduleSlot
        self._freeze_at(17, 0)
        appt, slot = self._seed_bookable_appointment(aid=1016, day_offset=0,
                                                    period='下午')
        resp = self.client.post(
            reverse('adminpanel:appointment_cancel',
                    args=[appt.appointment_id]))
        self.assertEqual(resp.status_code, 302)
        appt.refresh_from_db()
        self.assertEqual(appt.status, '已取消')

    def test_admin_cannot_reschedule_to_ended_period(self):
        """改约目标不能选当天已结束的时段：上午的号在 14:00 不能改进去。"""
        import datetime
        from core.models import Appointment, ScheduleSlot
        self._freeze_at(14, 0)
        appt, old_slot = self._seed_bookable_appointment(aid=1017, day_offset=1)
        ended_slot = ScheduleSlot.objects.create(
            slot_id=504, doctor_id=201, dept_id=1,
            work_date=timezone.localdate(),
            period='上午', reg_type='普通', total_quota=20, booked_qty=0,
            remaining_quota=20, fee=50, status=1, created_at=timezone.now())
        resp = self.client.post(
            reverse('adminpanel:appointment_change', args=[appt.appointment_id]),
            {'slot_id': str(ended_slot.slot_id)})
        self.assertEqual(resp.status_code, 302)
        appt.refresh_from_db()
        ended_slot.refresh_from_db()
        self.assertEqual(appt.status, '预约')
        self.assertEqual(appt.slot_id, old_slot.slot_id)
        self.assertEqual(ended_slot.booked_qty, 0)

    def test_admin_can_cancel_checked_in_appointment(self):
        """「已取号」的单也能代取消，不再只限「预约」。"""
        from core.models import Appointment, ScheduleSlot
        appt, slot = self._seed_bookable_appointment(aid=1011, status='已取号')
        resp = self.client.post(
            reverse('adminpanel:appointment_cancel',
                    args=[appt.appointment_id]))
        self.assertEqual(resp.status_code, 302)
        appt.refresh_from_db()
        slot.refresh_from_db()
        self.assertEqual(appt.status, '已取消')
        self.assertEqual(slot.booked_qty, 0)

    def test_admin_cannot_cancel_expired_appointment(self):
        """早于今天的过期预约：拒绝，状态与号源都不动。"""
        from core.models import Appointment, ScheduleSlot
        appt, slot = self._seed_bookable_appointment(aid=1012, day_offset=-2)
        resp = self.client.post(
            reverse('adminpanel:appointment_cancel',
                    args=[appt.appointment_id]))
        self.assertEqual(resp.status_code, 302)
        appt.refresh_from_db()
        slot.refresh_from_db()
        self.assertEqual(appt.status, '预约')
        self.assertEqual(slot.booked_qty, 1)
        self.assertEqual(slot.remaining_quota, 19)

    def test_admin_can_reschedule_on_the_visit_day(self):
        """当天预约可由管理员改到另一个号源；旧号源回补、新号源扣减。"""
        import datetime
        from core.models import Appointment, ScheduleSlot
        self._freeze_at(9)
        appt, old_slot = self._seed_bookable_appointment(aid=1013, day_offset=0)
        new_slot = ScheduleSlot.objects.create(
            slot_id=502, doctor_id=201, dept_id=1,
            work_date=timezone.localdate() + datetime.timedelta(days=2),
            period='下午', reg_type='普通', total_quota=20, booked_qty=0,
            remaining_quota=20, fee=50, status=1, created_at=timezone.now())
        resp = self.client.post(
            reverse('adminpanel:appointment_change', args=[appt.appointment_id]),
            {'slot_id': str(new_slot.slot_id)})
        self.assertEqual(resp.status_code, 302)
        appt.refresh_from_db()
        old_slot.refresh_from_db()
        new_slot.refresh_from_db()
        # 改约=旧单置「已取消」+ 新开一单
        self.assertEqual(appt.status, '已取消')
        fresh = Appointment.objects.get(slot_id=new_slot.slot_id,
                                       patient_id=appt.patient_id)
        self.assertEqual(fresh.status, '预约')
        self.assertEqual(fresh.visit_date, new_slot.work_date)
        self.assertEqual(old_slot.booked_qty, 0)
        self.assertEqual(new_slot.booked_qty, 1)

    def test_admin_cannot_reschedule_expired_appointment(self):
        from core.models import Appointment, ScheduleSlot
        import datetime
        appt, old_slot = self._seed_bookable_appointment(aid=1014, day_offset=-1)
        new_slot = ScheduleSlot.objects.create(
            slot_id=503, doctor_id=201, dept_id=1,
            work_date=timezone.localdate() + datetime.timedelta(days=2),
            period='下午', reg_type='普通', total_quota=20, booked_qty=0,
            remaining_quota=20, fee=50, status=1, created_at=timezone.now())
        resp = self.client.post(
            reverse('adminpanel:appointment_change', args=[appt.appointment_id]),
            {'slot_id': str(new_slot.slot_id)})
        self.assertEqual(resp.status_code, 302)
        appt.refresh_from_db()
        old_slot.refresh_from_db()
        new_slot.refresh_from_db()
        # 过期单被拦下：旧单仍「预约」、旧号源不回补、新号源不被占用
        self.assertEqual(appt.status, '预约')
        self.assertEqual(appt.slot_id, old_slot.slot_id)
        self.assertFalse(Appointment.objects.filter(
            slot_id=new_slot.slot_id, patient_id=appt.patient_id).exists())
        self.assertEqual(old_slot.booked_qty, 1)
        self.assertEqual(new_slot.booked_qty, 0)

    def test_admin_cancel_rejects_non_cancellable_status(self):
        from core.models import Appointment, ScheduleSlot
        appt, slot = self._seed_bookable_appointment(status='已就诊')
        resp = self.client.post(
            reverse('adminpanel:appointment_cancel',
                    args=[appt.appointment_id]))
        self.assertEqual(resp.status_code, 302)
        appt.refresh_from_db()
        slot.refresh_from_db()
        # 状态与号源均不变
        self.assertEqual(appt.status, '已就诊')
        self.assertEqual(slot.booked_qty, 1)
        self.assertEqual(slot.remaining_quota, 19)


