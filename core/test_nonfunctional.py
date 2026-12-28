"""非功能需求专项测试（不依赖数据库，SimpleTestCase）。

覆盖维度：
- 安全配置：CSRF、点击劫持防护、会话中间件是否启用；
- 会话存储：登录态落库，便于审计与会话失效；
- AI 责任边界：AI 模块只产出分级/建议，不回写最终诊断；
- 风险规则：高危关键词清单与分级枚举合法。

运行：
    python manage.py test core.test_nonfunctional -v 2
"""
import re
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase

from core import ai_service

# 匹配对 final_diagnosis 的赋值（属性赋值或关键字/变量赋值），排除注释与说明文字
_ASSIGN_PATTERN = re.compile(r'\.final_diagnosis\s*=|final_diagnosis\s*=')


class SecurityConfigTests(SimpleTestCase):
    """安全相关中间件与会话配置断言。"""

    def test_csrf_middleware_enabled(self):
        self.assertIn('django.middleware.csrf.CsrfViewMiddleware', settings.MIDDLEWARE)

    def test_clickjacking_protection_enabled(self):
        self.assertIn('django.middleware.clickjacking.XFrameOptionsMiddleware',
                       settings.MIDDLEWARE)

    def test_session_middleware_enabled(self):
        self.assertIn('django.contrib.sessions.middleware.SessionMiddleware',
                       settings.MIDDLEWARE)

    def test_session_persisted_in_database(self):
        # 登录态写入 django_session，便于按会话审计与统一失效
        self.assertEqual(settings.SESSION_ENGINE,
                         'django.contrib.sessions.backends.db')


class AiResponsibilityBoundaryTests(SimpleTestCase):
    """AI 只做辅助：不得把结论写进最终结论字段。"""

    def test_final_diagnosis_not_written_by_ai_modules(self):
        # 静态守卫：AI 服务/客户端源码中不出现对 final_diagnosis 的赋值写入。
        # 最终结论仅由医生人工出具，AI 只给分级与复核建议。
        root = Path(__file__).resolve().parent
        ai_service_source = Path(ai_service.__file__).read_text(encoding='utf-8')
        self.assertIsNone(_ASSIGN_PATTERN.search(ai_service_source),
                          'AI 服务模块不应写入最终结论字段 final_diagnosis')
        client_source = (root.parent / 'doctor' / 'ai_client.py').read_text(encoding='utf-8')
        self.assertIsNone(_ASSIGN_PATTERN.search(client_source),
                          'AI 复核客户端不应写入最终结论字段')

    def test_high_risk_keyword_list_nonempty(self):
        self.assertGreater(len(ai_service.HIGH_RISK_KEYWORDS), 0)
        self.assertEqual(len(ai_service.HIGH_RISK_KEYWORDS),
                         len(set(ai_service.HIGH_RISK_KEYWORDS)))

    def test_risk_level_enum_is_valid(self):
        for level in ('高危', '中低危'):
            self.assertIsNotNone(ai_service._normalize_level(level))
        self.assertIsNone(ai_service._normalize_level('无法识别的级别'))
