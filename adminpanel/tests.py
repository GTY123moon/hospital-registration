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
        for name in ('account_list.html', 'account_form.html', 'account_edit.html',
                     'log_list.html', 'log_detail.html', '_pager.html'):
            self.assertTrue((template_dir / name).exists(), name)

    def test_routes_registered(self):
        from adminpanel.urls import urlpatterns
        names = {p.name for p in urlpatterns}
        for name in ('account_list', 'account_add', 'account_edit', 'account_toggle',
                     'log_list', 'log_detail'):
            self.assertIn(name, names)


class KnowledgeGraphRuleTests(SimpleTestCase):
    """图谱与 AI 留痕页面的取值口径。"""

    def test_relation_types_match_table_constraint(self):
        self.assertEqual(views.RELATION_TYPES,
                         ['直接对应', '近义合并', '上级归属'])

    def test_term_types_declared(self):
        self.assertEqual(set(views.TERM_TYPES),
                         {'症状', '疾病', '部位', '人群限定'})

    def test_new_target_types_labelled(self):
        for code in ('anchor', 'symptom', 'pre'):
            self.assertIn(code, views.TARGET_TYPES)
            self.assertIn(code, views.TARGET_CN)

    def test_kg_and_ai_templates_exist(self):
        template_dir = Path(settings.BASE_DIR) / 'templates' / 'adminpanel'
        for name in ('kg_list.html', 'anchor_form.html', 'term_form.html',
                     'ai_records.html', 'pre_detail.html', 'workload.html'):
            self.assertTrue((template_dir / name).exists(), name)

    def test_kg_and_ai_routes_registered(self):
        from adminpanel.urls import urlpatterns
        names = {p.name for p in urlpatterns}
        for name in ('kg_list', 'anchor_add', 'anchor_edit', 'anchor_toggle',
                     'term_add', 'term_edit', 'term_toggle',
                     'ai_records', 'pre_detail', 'workload'):
            self.assertIn(name, names)
