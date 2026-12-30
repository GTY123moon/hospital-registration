# -*- coding: utf-8 -*-
"""黑盒功能测试补充（实验八 4.3.2 第 3 项：科室新增 / 编辑 / 启用 / 停用）。

既有用例覆盖了排班与预约，科室管理此前只有列表页被间接访问，
这里按等价类与边界值补齐 CRUD、同名冲突、长度上限、启停留痕与 AI 联动。
"""

from django.urls import reverse
from django.utils import timezone

from core.models import Department, OperationLog
from core.recommendation_service import recommend
from core.test_support import RegDBTestCase


class DepartmentAdminTestBase(RegDBTestCase):
    ADMIN_ID = 30000001

    def setUp(self):
        super().setUp()
        self.make_dept(dept_id=1, dept_name='消化内科',
                       disease_keywords='反酸、腹胀、胃痛')
        self.make_patient(patient_id=101)
        from core.models import Admin
        self.make_user(self.ADMIN_ID, '管理员', '30000001', role_type=0)
        Admin.objects.create(admin_id=self.ADMIN_ID, account='admin',
                             created_at=timezone.now())

    def login_admin(self):
        session = self.client.session
        session['role_type'] = 0
        session['staff_admin_id'] = self.ADMIN_ID
        session['staff_id'] = self.ADMIN_ID
        session['user_id'] = self.ADMIN_ID
        session['name'] = '管理员'
        session.save()

    def login_patient(self):
        session = self.client.session
        session['role_type'] = 1
        session['patient_id'] = 101
        session['user_id'] = 101
        session['staff_id'] = 101
        session['name'] = '王芳'
        session.save()

    @staticmethod
    def form(**kw):
        data = {'dept_name': '呼吸内科', 'alias': '呼吸科',
                'description': '咳嗽咳痰气喘', 'disease_keywords': '咳嗽、咳痰',
                'status': '1'}
        data.update(kw)
        return data


class DepartmentListTest(DepartmentAdminTestBase):
    """列表检索：关键词、状态筛选、分页参数容错。"""

    def test_search_by_name_alias_and_keyword(self):
        self.login_admin()
        self.make_dept(dept_id=2, dept_name='呼吸内科', alias='呼吸科',
                       disease_keywords='咳嗽')
        url = reverse('adminpanel:department_list')
        for q in ('消化', '呼吸科', '咳嗽'):
            resp = self.client.get(url, {'q': q})
            self.assertEqual(resp.status_code, 200)
            names = [d.dept_name for d in resp.context['rows']]
            self.assertEqual(len(names), 1, '关键词 %s 应只命中一个科室' % q)

    def test_status_filter(self):
        self.login_admin()
        stopped = self.make_dept(dept_id=3, dept_name='眼科', status=0)
        url = reverse('adminpanel:department_list')
        resp = self.client.get(url, {'status': '0'})
        self.assertEqual([d.dept_id for d in resp.context['rows']], [stopped.dept_id])
        resp = self.client.get(url, {'status': '1'})
        self.assertEqual([d.dept_id for d in resp.context['rows']], [1])

    def test_page_param_tolerated(self):
        self.login_admin()
        url = reverse('adminpanel:department_list')
        for page in ('abc', '99999', '-1'):
            self.assertEqual(self.client.get(url, {'page': page}).status_code, 200)


class DepartmentCreateEditTest(DepartmentAdminTestBase):
    """新增 / 编辑：正常、空值、长度边界、同名冲突、留痕。"""

    def test_create_ok_writes_log(self):
        self.login_admin()
        resp = self.client.post(reverse('adminpanel:department_add'), self.form())
        self.assertEqual(resp.status_code, 302)
        dept = Department.objects.get(dept_name='呼吸内科')
        self.assertEqual(dept.alias, '呼吸科')
        self.assertEqual(dept.status, 1)
        self.assertTrue(OperationLog.objects.filter(
            action='新增科室', target_type='dept', target_id=dept.dept_id).exists())

    def test_create_blank_name_rejected(self):
        self.login_admin()
        resp = self.client.post(reverse('adminpanel:department_add'),
                                self.form(dept_name='  '))
        self.assertEqual(resp.status_code, 200)
        self.assertIn('科室名称不能为空。', resp.context['errors'])
        self.assertFalse(Department.objects.filter(dept_name='').exists())

    def test_create_name_length_boundary(self):
        self.login_admin()
        url = reverse('adminpanel:department_add')
        resp = self.client.post(url, self.form(dept_name='科' * 51))
        self.assertIn('科室名称不能超过 50 个字符。', resp.context['errors'])
        resp = self.client.post(url, self.form(dept_name='科' * 50,
                                              alias='别' * 201))
        self.assertIn('科室别名不能超过 200 个字符。', resp.context['errors'])
        resp = self.client.post(url, self.form(description='简' * 256))
        self.assertIn('科室简介不能超过 255 个字符。', resp.context['errors'])
        resp = self.client.post(url, self.form(disease_keywords='词' * 501))
        self.assertIn('AI 推荐关键词不能超过 500 个字符。', resp.context['errors'])
        # 恰好等于上限应保存成功
        resp = self.client.post(url, self.form(dept_name='科' * 50))
        self.assertEqual(resp.status_code, 302)
        self.assertTrue(Department.objects.filter(dept_name='科' * 50).exists())

    def test_create_duplicate_name_rejected(self):
        self.login_admin()
        resp = self.client.post(reverse('adminpanel:department_add'),
                                self.form(dept_name='消化内科'))
        self.assertEqual(resp.status_code, 200)
        self.assertIn('已存在同名科室，请勿重复新增；可编辑原科室或使用别名。',
                      resp.context['errors'])
        self.assertEqual(Department.objects.filter(dept_name='消化内科').count(), 1)

    def test_edit_rename_and_log(self):
        self.login_admin()
        url = reverse('adminpanel:department_edit', args=[1])
        resp = self.client.post(url, self.form(dept_name='消化科'))
        self.assertEqual(resp.status_code, 302)
        dept = Department.objects.get(dept_id=1)
        self.assertEqual(dept.dept_name, '消化科')
        self.assertTrue(OperationLog.objects.filter(
            action='编辑科室', target_type='dept', target_id=1).exists())

    def test_edit_duplicate_name_rejected(self):
        self.login_admin()
        self.make_dept(dept_id=2, dept_name='呼吸内科')
        resp = self.client.post(reverse('adminpanel:department_edit', args=[1]),
                                self.form(dept_name='呼吸内科'))
        self.assertEqual(resp.status_code, 200)
        self.assertIn('已存在同名科室，请更换名称。', resp.context['errors'])
        self.assertEqual(Department.objects.get(dept_id=1).dept_name, '消化内科')

    def test_edit_same_name_allowed(self):
        """编辑时不改名（dept_name 与自身相同）不应被判为同名冲突。"""
        self.login_admin()
        resp = self.client.post(reverse('adminpanel:department_edit', args=[1]),
                                self.form(dept_name='消化内科', alias='胃肠科'))
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(Department.objects.get(dept_id=1).alias, '胃肠科')


class DepartmentToggleTest(DepartmentAdminTestBase):
    """启停：POST 生效并留痕，GET 不生效，停用后不再参与 AI 推荐。"""

    def test_toggle_stop_then_enable(self):
        self.login_admin()
        url = reverse('adminpanel:department_toggle', args=[1])
        resp = self.client.post(url)
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(Department.objects.get(dept_id=1).status, 0)
        self.assertTrue(OperationLog.objects.filter(action='停用科室', target_id=1).exists())
        self.client.post(url)
        self.assertEqual(Department.objects.get(dept_id=1).status, 1)
        self.assertTrue(OperationLog.objects.filter(action='启用科室', target_id=1).exists())

    def test_toggle_get_is_noop(self):
        self.login_admin()
        resp = self.client.get(reverse('adminpanel:department_toggle', args=[1]))
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(Department.objects.get(dept_id=1).status, 1,
                         'GET 不应改变科室状态')

    def test_stopped_department_excluded_from_ai_recommend(self):
        self.login_admin()
        self.client.post(reverse('adminpanel:department_toggle', args=[1]))
        out = recommend('反酸腹胀胃痛', top_n=3)
        self.assertEqual(out['results'], [], '停用科室不应再被推荐')
        self.assertTrue(out['empty_reason'])

    def test_patient_cannot_manage_departments(self):
        self.login_patient()
        url = reverse('adminpanel:department_toggle', args=[1])
        resp = self.client.post(url)
        self.assertEqual(resp.status_code, 302)
        self.assertIn('/accounts/', resp['Location'])
        self.assertEqual(Department.objects.get(dept_id=1).status, 1)
