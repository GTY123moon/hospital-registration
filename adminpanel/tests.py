"""管理端账号与日志模块的自检用例（不依赖数据库）。

业务表由 SQL 脚本直建、模型 managed=False，测试库不会自动建表，因此这里只断言
与数据库无关的口径：角色分段、表单字段清单、模板与路由是否齐备。
带数据的流程验证在开发机上按 `python manage.py runserver` 后手工执行，
记录见实验报告第 4 章。

运行：
    python manage.py test adminpanel -v 2
"""
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase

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
