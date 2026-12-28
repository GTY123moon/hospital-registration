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


# ---------------------------------------------------------------------------
# 医生—时段推荐服务测试（core.doctor_recommendation_service，实验第 8 项）
# 纯 SimpleTestCase：注入假号源/医生/科室与履约统计，patch 科室推荐与编码器，不连库。
# ---------------------------------------------------------------------------
import datetime
from unittest.mock import patch

from core import doctor_recommendation_service as drs

_TODAY = datetime.date.today()
_TOMORROW = _TODAY + datetime.timedelta(days=1)
_DAY_AFTER = _TODAY + datetime.timedelta(days=2)


def _make_slot(slot_id, doctor_id, dept_id, work_date, skill='反酸,腹胀,胃痛', title='主治医师',
               name='医生', period='上午', reg_type='普通', total=25, remaining=10,
               fee=20, status=1, dept_name='消化内科', keywords='反酸,腹胀,恶心'):
    doctor = SimpleNamespace(
        doctor_id=doctor_id, name=name, title=title, skill=skill,
        dept_id=dept_id, gender='男', is_expert=0)
    dept = SimpleNamespace(
        dept_id=dept_id, dept_name=dept_name, alias='', description='',
        disease_keywords=keywords, status=1)
    return SimpleNamespace(
        slot_id=slot_id, doctor_id=doctor_id, dept_id=dept_id, doctor=doctor, dept=dept,
        work_date=work_date, period=period, reg_type=reg_type, total_quota=total,
        booked_qty=total - remaining, remaining_quota=remaining, fee=fee, status=status)


def _fake_dept_result():
    return {
        'results': [{'dept_id': 1, 'dept_name': '消化内科'}],
        'risk': {'level': '中低危', 'matched': None, 'notice': ''},
        'symptoms': ['反酸', '腹胀'],
    }


class _DiscriminativeEncoder:
    """按是否含消化症状返回正交向量：相关医生余弦 1，无关医生余弦 0。"""

    def encode(self, text):
        if '反酸' in text or '腹胀' in text:
            return [1.0, 0.0]
        return [0.0, 1.0]


class _FixedEncoder:
    """固定向量：所有医生语义分相同，便于单独验证充裕度排序。"""

    def encode(self, text):
        return [0.5, 0.5]


class DoctorRecommendationServiceTests(SimpleTestCase):

    def setUp(self):
        drs._mpnet_encoder = None
        drs._mpnet_failed = True
        drs._doctor_vectors = {}
        self.patcher = patch('core.doctor_recommendation_service.recommend_dept',
                             return_value=_fake_dept_result())
        self.patcher.start()
        self.addCleanup(self.patcher.stop)
        # 隔离 MiniLM 回退：默认走关键词通道，需要语义的用例显式 patch 编码器
        self.minilm_patcher = patch('core.doctor_recommendation_service.load_minilm',
                                    return_value=None)
        self.minilm_patcher.start()
        self.addCleanup(self.minilm_patcher.stop)

    def _run(self, slots, **kwargs):
        kwargs.setdefault('active_doctor_ids', {1, 2, 3, 4})
        kwargs.setdefault('active_dept_ids', {1})
        kwargs.setdefault('occupied_slot_ids', set())
        kwargs.setdefault('attendance', {})
        return drs.recommend_doctors(
            '反酸、饭后腹胀', patient_id=101, slots=slots, **kwargs)

    # 1. 已满号源不进候选
    def test_full_slot_excluded(self):
        slots = [_make_slot(1, 1, 1, _TOMORROW, remaining=0)]
        r = self._run(slots)
        self.assertEqual(r['results'], [])

    # 2. 停诊号源排除
    def test_suspended_slot_excluded(self):
        slots = [_make_slot(1, 1, 1, _TOMORROW, status=0)]
        r = self._run(slots)
        self.assertEqual(r['results'], [])

    # 3. 过期号源排除
    def test_past_slot_excluded(self):
        slots = [_make_slot(1, 1, 1, _TODAY)]
        r = self._run(slots)
        self.assertEqual(r['results'], [])

    # 4. 停用医生排除
    def test_disabled_doctor_excluded(self):
        slots = [_make_slot(1, 9, 1, _TOMORROW)]
        r = self._run(slots, active_doctor_ids={1})
        self.assertEqual(r['results'], [])

    # 5. 停用科室排除
    def test_disabled_dept_excluded(self):
        slots = [_make_slot(1, 1, 9, _TOMORROW)]
        r = self._run(slots, active_dept_ids={1})
        self.assertEqual(r['results'], [])

    # 6. 本人已占用号源排除
    def test_occupied_slot_excluded(self):
        slots = [_make_slot(1, 1, 1, _TOMORROW)]
        r = self._run(slots, occupied_slot_ids={1})
        self.assertEqual(r['results'], [])

    # 7. 同一医生不同日期/时段独立参与排序
    def test_same_doctor_different_slots_independent(self):
        slots = [
            _make_slot(1, 1, 1, _TOMORROW, period='上午'),
            _make_slot(2, 1, 1, _DAY_AFTER, period='下午'),
        ]
        r = self._run(slots)
        self.assertEqual([x['slot_id'] for x in r['results']], [1, 2])

    # 8. 语义分相同时，号源更充裕者排名更高
    def test_availability_wins_on_tie_semantic(self):
        slots = [
            _make_slot(1, 1, 1, _TOMORROW, remaining=5, total=25),
            _make_slot(2, 2, 1, _TOMORROW, remaining=20, total=25),
        ]
        with patch('core.doctor_recommendation_service._resolve_encoder',
                   return_value=(_FixedEncoder(), 'mpnet')):
            r = self._run(slots)
        self.assertEqual(r['results'][0]['slot_id'], 2)
        self.assertGreater(r['results'][0]['q_score'], r['results'][1]['q_score'])

    # 9. 语义/关键词都不相关的医生，不能仅因号源充裕被推荐
    def test_unrelated_doctor_not_recommended_by_availability(self):
        slots = [
            _make_slot(1, 1, 1, _TOMORROW, skill='胃痛反酸腹胀', remaining=20),
            _make_slot(2, 2, 1, _TOMORROW, skill='骨折关节扭伤', remaining=25),
        ]
        with patch('core.doctor_recommendation_service._resolve_encoder',
                   return_value=(_DiscriminativeEncoder(), 'mpnet')):
            r = self._run(slots)
        self.assertEqual([x['doctor_id'] for x in r['results']], [1])

    # 10. 履约率 / 爽约率公式正确（已取消不计入）
    def test_attendance_formula(self):
        slots = [_make_slot(1, 1, 1, _TOMORROW)]
        att = {1: {'done': 8, 'noshow': 2}}
        r = self._run(slots, attendance=att)
        item = r['results'][0]
        self.assertAlmostEqual(item['h_score'], 0.75, places=2)
        self.assertAlmostEqual(item['r_score'], 0.25, places=2)
        self.assertFalse(item['attendance_neutral'])

    # 11. 无历史样本时履约分中性 0.5
    def test_no_history_neutral(self):
        slots = [_make_slot(1, 1, 1, _TOMORROW)]
        r = self._run(slots, attendance={1: {'done': 0, 'noshow': 0}})
        item = r['results'][0]
        self.assertEqual(item['h_score'], 0.5)
        self.assertTrue(item['attendance_neutral'])

    # 12. 模型失败降级到关键词通道
    def test_degrade_to_keyword_when_model_unavailable(self):
        slots = [_make_slot(1, 1, 1, _TOMORROW, skill='反酸腹胀')]
        with patch('core.doctor_recommendation_service._resolve_encoder',
                   return_value=(None, '关键词规则降级')):
            r = self._run(slots)
        self.assertTrue(r['degraded'])
        self.assertEqual(r['model_label'], '关键词规则降级')
        self.assertEqual(r['results'][0]['m_score'], 1.0)

    # 13. 无可预约号源返回空结果
    def test_empty_when_no_slot(self):
        r = self._run([])
        self.assertEqual(r['results'], [])
        self.assertIsNotNone(r['empty_reason'])

    # 14. 高危风险不强制输出医生推荐
    def test_high_risk_no_doctor_recommendation(self):
        with patch('core.doctor_recommendation_service.recommend_dept',
                   return_value={'results': [{'dept_id': 1}],
                                 'risk': {'level': '高危', 'matched': '胸痛', 'notice': '请急诊'},
                                 'symptoms': ['胸痛']}):
            r = drs.recommend_doctors('胸痛', slots=[_make_slot(1, 1, 1, _TOMORROW)])
        self.assertEqual(r['results'], [])
        self.assertEqual(r['risk']['level'], '高危')

    # 15. 擅长方向资料不足的医生被标记，不赋高分
    def test_insufficient_skill_marked(self):
        slots = [_make_slot(1, 1, 1, _TOMORROW, skill='')]
        with patch('core.doctor_recommendation_service._resolve_encoder',
                   return_value=(_FixedEncoder(), 'mpnet')):
            r = self._run(slots)
        self.assertTrue(r['results'][0]['info_insufficient'])
        self.assertEqual(r['results'][0]['m_score'], 0.0)


class DoctorRecommendViewGuardTests(SimpleTestCase):
    """视图未登录守卫：与现有患者端视图同构，未登录跳登录页（不连库）。"""

    def test_anonymous_redirects_to_login(self):
        from django.test import RequestFactory
        from accounts import views as account_views
        factory = RequestFactory()
        with patch('accounts.views._current_patient', return_value=None):
            req = factory.get('/accounts/ai-recommend/doctors/')
            resp = account_views.ai_doctor_recommend_view(req)
        self.assertEqual(resp.status_code, 302)
        self.assertIn('login', resp.url)

