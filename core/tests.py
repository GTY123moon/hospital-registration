"""AI 风险分级服务单元测试（core）。

纯 SimpleTestCase，不连接数据库；远程大模型一律 mock，只验证本地规则、
远程解析与降级逻辑。运行：
    python manage.py test core -v 2
"""
from unittest.mock import patch

from django.test import SimpleTestCase

from core import ai_service


@patch('core.ai_service.chat_completion', return_value=None)
class LocalKeywordRuleTests(SimpleTestCase):
    """无远程时的本地关键词规则（强制远程不可用）。"""

    def test_high_risk_keyword_matched(self, _mock):
        result = ai_service.assess_risk('我胸痛得厉害，喘不上气')
        self.assertEqual(result['risk_level'], '高危')
        self.assertIn('胸痛', result['matched_keyword'])
        self.assertEqual(result['source'], '本地规则降级')

    def test_mid_low_risk_without_keyword(self, _mock):
        result = ai_service.assess_risk('轻微咳嗽两天，无其他症状')
        self.assertEqual(result['risk_level'], '中低危')
        self.assertIsNone(result['matched_keyword'])
        self.assertEqual(result['source'], '本地规则降级')

    def test_empty_symptom_does_not_crash(self, _mock):
        result = ai_service.assess_risk('')
        self.assertEqual(result['risk_level'], '中低危')
        self.assertIn('未填写', result['ai_summary'])


class RemoteAssessTests(SimpleTestCase):
    """远程优先：成功用远程，失败/异常降级本地。"""

    @patch('core.ai_service.chat_completion')
    def test_remote_success_uses_remote_result(self, mock_chat):
        mock_chat.return_value = (
            '{"risk_level": "高危", "ai_summary": "胸痛待查，建议急诊", '
            '"matched_keyword": "胸痛"}')
        result = ai_service.assess_risk('胸口疼了一晚上')
        self.assertEqual(result['risk_level'], '高危')
        self.assertEqual(result['ai_summary'], '胸痛待查，建议急诊')
        self.assertEqual(result['source'], ai_service.provider_label())

    @patch('core.ai_service.chat_completion', return_value=None)
    def test_remote_unavailable_falls_back_local(self, _mock):
        result = ai_service.assess_risk('突然剧烈腹痛')
        self.assertEqual(result['risk_level'], '高危')
        self.assertIn('剧烈腹痛', result['matched_keyword'])
        self.assertEqual(result['source'], '本地规则降级')

    @patch('core.ai_service.chat_completion')
    def test_remote_malformed_json_falls_back_local(self, mock_chat):
        mock_chat.return_value = '这不是合法JSON，分级：高危'
        result = ai_service.assess_risk('胸痛胸闷')
        self.assertEqual(result['risk_level'], '高危')
        self.assertEqual(result['source'], '本地规则降级')

    @patch('core.ai_service.chat_completion')
    def test_remote_unknown_level_falls_back_local(self, mock_chat):
        mock_chat.return_value = '{"risk_level": "未知级别", "ai_summary": "x"}'
        result = ai_service.assess_risk('胸痛')
        self.assertEqual(result['risk_level'], '高危')
        self.assertEqual(result['source'], '本地规则降级')


class NormalizeAndParseTests(SimpleTestCase):
    """分级归一化与模型 JSON 解析。"""

    def test_normalize_level_aliases(self):
        self.assertEqual(ai_service._normalize_level('高风险'), '高危')
        self.assertEqual(ai_service._normalize_level('危重急症'), '高危')
        self.assertEqual(ai_service._normalize_level('普通'), '中低危')
        self.assertEqual(ai_service._normalize_level('低风险'), '中低危')
        self.assertIsNone(ai_service._normalize_level('随便说说'))

    def test_parse_model_json_plain_and_code_block(self):
        self.assertEqual(ai_service._parse_model_json('{"a": 1}')['a'], 1)
        self.assertEqual(
            ai_service._parse_model_json('```json\n{"a": 2}\n```')['a'], 2)
        self.assertIsNone(ai_service._parse_model_json('没有任何 JSON'))

    def test_high_risk_keyword_list_not_empty(self):
        self.assertGreaterEqual(len(ai_service.HIGH_RISK_KEYWORDS), 15)
        self.assertIn('胸痛', ai_service.HIGH_RISK_KEYWORDS)


# ---------------------------------------------------------------------------
# 科室智能推荐服务测试（core.recommendation_service / core.medical_kg）
# 纯 SimpleTestCase，注入轻量假科室，不连数据库、不下载语义模型。
# ---------------------------------------------------------------------------
from types import SimpleNamespace
from unittest.mock import patch

from core import medical_kg, recommendation_service

_TEST_DEPTS = [
    SimpleNamespace(dept_id=1, dept_name='消化内科', alias='胃肠科,消化内科',
                    description='胃肠、肝胆、消化系常见病诊治',
                    disease_keywords='腹痛,腹泻,反酸,腹胀,恶心,便秘', status=1),
    SimpleNamespace(dept_id=2, dept_name='骨科', alias='骨伤科',
                    description='骨折、关节、颈肩腰腿痛诊治',
                    disease_keywords='腰痛,关节痛,扭伤,骨折,颈肩痛', status=1),
    SimpleNamespace(dept_id=3, dept_name='神经内科', alias='神经科',
                    description='脑血管、头痛、头晕与睡眠问题',
                    disease_keywords='头痛,头晕,失眠,肢体麻木,眩晕', status=1),
]


class _FakeEncoder:
    """模拟语义编码器：任意文本返回固定向量，仅验证通道接入与相似度计算。"""

    def encode(self, text):
        return [0.5, 0.5, 0.5]


class RecommendationServiceTests(SimpleTestCase):

    def setUp(self):
        # 默认强制语义通道降级，隔离模型依赖
        recommendation_service._encoder = None
        recommendation_service._encoder_failed = True
        recommendation_service._dept_vectors = {}

    def _names(self, result):
        return [r['dept_name'] for r in result['results']]

    def test_digestive_symptom_ranks_first(self):
        r = recommendation_service.recommend('反酸、饭后腹胀、恶心', _TEST_DEPTS)
        self.assertFalse(r['semantic_available'])
        self.assertEqual(self._names(r), ['消化内科'])

    def test_orthopedic_symptom_ranks_first(self):
        r = recommendation_service.recommend('腰痛，扭伤后关节痛', _TEST_DEPTS)
        self.assertEqual(self._names(r), ['骨科'])

    def test_neurology_symptom_ranks_first(self):
        r = recommendation_service.recommend('头痛、头晕、失眠', _TEST_DEPTS)
        self.assertEqual(self._names(r), ['神经内科'])

    def test_negated_symptom_not_recommended(self):
        r = recommendation_service.recommend('我没有头晕，肢体也不麻木', _TEST_DEPTS)
        self.assertEqual(r['results'], [])
        self.assertIn('没有足够匹配证据', r['empty_reason'])

    def test_empty_input_returns_empty(self):
        r = recommendation_service.recommend('', _TEST_DEPTS)
        self.assertEqual(r['results'], [])
        self.assertIsNotNone(r['empty_reason'])

    def test_unrelated_text_returns_empty(self):
        r = recommendation_service.recommend('今天天气很好，没什么不舒服', _TEST_DEPTS)
        self.assertEqual(r['results'], [])

    def test_high_risk_flag_shown_even_without_dept(self):
        r = recommendation_service.recommend('胸痛剧烈，喘不上气', _TEST_DEPTS)
        self.assertEqual(r['risk']['level'], '高危')
        self.assertIn('胸痛', r['risk']['matched'])

    def test_synonym_maps_to_standard_symptom(self):
        r = recommendation_service.recommend('烧心，上腹不适', _TEST_DEPTS)
        self.assertEqual(self._names(r), ['消化内科'])

    @patch('core.recommendation_service._load_encoder', return_value=_FakeEncoder())
    def test_semantic_channel_used_when_available(self, _mock):
        recommendation_service._encoder_failed = False
        r = recommendation_service.recommend('反酸腹胀', _TEST_DEPTS)
        self.assertTrue(r['semantic_available'])
        self.assertIsNotNone(r['results'][0]['v_score'])
        self.assertEqual(r['results'][0]['channel'], '知识图谱+语义向量融合')

    def test_kg_path_and_synonym_extraction(self):
        self.assertIn('反酸', medical_kg.extract_positive_symptoms('反酸、腹胀'))
        self.assertNotIn('头晕', medical_kg.extract_positive_symptoms('没有头晕'))
        self.assertEqual(medical_kg.standard_symptom('烧心'), '反酸')
        self.assertIn('消化系统疾病', medical_kg.kg_path('反酸'))
