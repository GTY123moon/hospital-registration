"""AI 风险分级服务单元测试（core）。

纯 SimpleTestCase，不连接数据库；远程大模型一律 mock，只验证本地规则、
远程解析与降级逻辑。运行：
    python manage.py test core -v 2
"""
from unittest.mock import patch

from django.test import SimpleTestCase, TransactionTestCase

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

    def test_ent_colloquial_voice_hoarseness_maps_to_ent(self):
        # “声音沙哑/嗓子哑”等口语说法需归一到“声音嘶哑”并锚定耳鼻咽喉科，
        # 否则语义模型降级时医生推荐会因无科室证据而整页为空。
        for text in ('声音沙哑', '嗓子哑', '声音哑'):
            self.assertEqual(
                medical_kg.extract_positive_symptoms(text), ['声音嘶哑'], text)
        self.assertIn('耳鼻咽喉科', medical_kg.kg_path('声音嘶哑'))
        self.assertTrue(
            medical_kg.resolve_dept_path('声音嘶哑', '耳鼻咽喉科'))
        # 旧科室名“耳鼻喉科”经锚点同义词也能落位
        self.assertTrue(
            medical_kg.resolve_dept_path('声音嘶哑', '耳鼻喉科'))
        self.assertIsNone(
            medical_kg.resolve_dept_path('声音嘶哑', '消化内科'))

    def test_every_department_has_colloquial_anchor(self):
        # 每条：患者口语主诉 + 应落位的本院科室名（覆盖全部启用临床科室）
        cases = [
            ('烧心反酸', '消化内科'),
            ('腰疼关节痛', '骨科'),
            ('头晕失眠', '神经内科'),
            ('声音沙哑', '耳鼻咽喉科'),
            ('心慌胸闷', '心血管内科'),
            ('咳嗽咳痰', '呼吸内科'),
            ('血糖高', '内分泌科'),
            ('尿频尿急尿痛', '泌尿外科'),
            ('痛经月经不调', '妇科'),
            ('看不清眼睛红', '眼科'),
            ('牙疼牙龈出血', '口腔科'),
            ('痘痘湿疹', '皮肤科'),
            ('孩子尿床', '儿科'),
            ('阑尾炎疝气', '普外科'),
        ]
        for text, dept_name in cases:
            symptoms = medical_kg.extract_positive_symptoms(text)
            self.assertTrue(symptoms, f'未抽取到症状：{text}')
            anchored = [
                s for s in symptoms
                if medical_kg.resolve_dept_path(s, dept_name)
            ]
            self.assertTrue(
                anchored, f'{text} 未能锚定到 {dept_name}（症状={symptoms}）')

    def test_generic_terms_do_not_overmatch_surgery(self):
        # “普外”锚点不能用过宽的“外科”，否则会误命中泌尿外科
        self.assertFalse(
            medical_kg.resolve_dept_path('阑尾炎', '泌尿外科'))
        self.assertTrue(
            medical_kg.resolve_dept_path('阑尾炎', '普外科'))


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

    # 7. 同一医生不同日期/时段聚合为一张医生卡，避免 Top-N 被同一医生刷屏
    def test_same_doctor_different_slots_independent(self):
        slots = [
            _make_slot(1, 1, 1, _TOMORROW, period='上午'),
            _make_slot(2, 1, 1, _DAY_AFTER, period='下午'),
        ]
        r = self._run(slots)
        self.assertEqual(len(r['results']), 1)
        top = r['results'][0]
        # 综合分相同时取日期更早的时段作为主推荐
        self.assertEqual(top['slot_id'], 1)
        self.assertEqual(
            [s['slot_id'] for s in top['other_slots']], [2]
        )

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


# ---------------------------------------------------------------------------
# AI 预问诊服务测试（core.pre_assessment_service，实验第 10 项）
# 纯逻辑部分用 SimpleTestCase 注入假依赖；写库与权限部分用 TransactionTestCase。
# ---------------------------------------------------------------------------
import datetime
from unittest.mock import patch
from django.utils import timezone

from core import pre_assessment_service as pas


_DEPT_RESULT = {
    'results': [{'dept_id': 1, 'dept_name': '消化内科'}],
    'risk': {'level': '中低危', 'matched': None, 'notice': ''},
    'symptoms': ['反酸', '腹胀'],
}


class PreAssessmentReportBuildTests(SimpleTestCase):
    """报告生成：远程优先、异常/未配置降级、缺失不编造、空主诉校验。"""

    def setUp(self):
        # 隔离分级与科室推荐的外部依赖，避免联网 / 加载语义模型
        self.patchers = [
            patch('core.pre_assessment_service.recommend_dept', return_value=_DEPT_RESULT),
            patch('core.ai_service.chat_completion', return_value=None),
        ]
        for p in self.patchers:
            p.start()
            self.addCleanup(p.stop)

    def test_remote_success_uses_remote_result(self):
        with patch('core.pre_assessment_service.is_configured', return_value=True), \
             patch('core.pre_assessment_service.chat_completion', return_value=(
                 '{"chief_complaint": "反酸腹胀", "present_illness": "饭后明显两周", '
                 '"allergy_history": "无", "past_history": "胃炎病史", '
                 '"ai_summary": "反酸腹胀待查"}')):
            built = pas.build_report({
                'chief_complaint': '反酸、饭后腹胀',
                'present_illness': '大约两周，饭后明显',
                'allergy_history': '无',
                'past_history': '胃炎病史',
            })
        self.assertEqual(built['source'], pas.provider_label())
        self.assertEqual(built['fields']['ai_summary'], '反酸腹胀待查')
        self.assertEqual(built['fields']['matched_dept'], '消化内科')

    def test_malformed_json_falls_back_local(self):
        with patch('core.pre_assessment_service.is_configured', return_value=True), \
             patch('core.pre_assessment_service.chat_completion', return_value='不是合法JSON'):
            built = pas.build_report({
                'chief_complaint': '反酸腹胀',
                'present_illness': '饭后明显',
                'allergy_history': '',
                'past_history': '',
            })
        self.assertEqual(built['source'], '本地规则降级')
        self.assertEqual(built['fields']['chief_complaint'], '反酸腹胀')
        self.assertEqual(built['fields']['allergy_history'], pas.MISSING)

    def test_not_configured_falls_back_local(self):
        with patch('core.pre_assessment_service.is_configured', return_value=False):
            built = pas.build_report({'chief_complaint': '咳嗽两天'})
        self.assertEqual(built['source'], '本地规则降级')
        self.assertIn('咳嗽两天', built['fields']['chief_complaint'])

    def test_missing_fields_not_fabricated(self):
        # 远程只回主诉，其余留空：回填原始陈述，缺失项标未提供，不补造
        with patch('core.pre_assessment_service.is_configured', return_value=True), \
             patch('core.pre_assessment_service.chat_completion', return_value=(
                 '{"chief_complaint": "胸闷", "ai_summary": "胸闷待查"}')):
            built = pas.build_report({
                'chief_complaint': '胸闷心悸',
                'present_illness': '',
                'allergy_history': '',
                'past_history': '',
            })
        f = built['fields']
        self.assertEqual(f['present_illness'], pas.MISSING)
        self.assertEqual(f['allergy_history'], pas.MISSING)
        self.assertEqual(f['past_history'], pas.MISSING)

    def test_empty_chief_complaint_rejected(self):
        with self.assertRaises(pas.PreAssessmentError):
            pas.build_report({'chief_complaint': '   ', 'present_illness': 'x'})


class PreAssessmentDbTests(TransactionTestCase):
    """写库与权限：本人有效预约可提交；终态/过期/非本人/已复核拒绝；一对一。

    业务表 ``managed=False``，Django 测试库不会自动建表，这里按外键依赖顺序
       用 schema_editor 手动建出所需表，仅服务于测试，不影响真实库结构。
       使用 TransactionTestCase：MySQL 不允许在事务内执行 DDL，其 setUpClass
       不在事务包裹中，可安全建表。
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        import re
        from pathlib import Path
        from django.db import connection
        sql_file = (Path(__file__).resolve().parent.parent / 'docs' / 'sql'
                    / 'create_tables_reg.sql')
        text = sql_file.read_text(encoding='utf-8')
        stmts = re.findall(r'CREATE TABLE.*?;', text, re.S)
        with connection.cursor() as cur:
            cur.execute('SET FOREIGN_KEY_CHECKS = 0')
            for stmt in stmts:
                # 与其他事务型测试类共用测试库，避免重复建表
                stmt = re.sub(r'^CREATE TABLE', 'CREATE TABLE IF NOT EXISTS',
                              stmt, count=1)
                cur.execute(stmt)
            cur.execute('SET FOREIGN_KEY_CHECKS = 1')

    def setUp(self):
        from django.db import connection
        from core.models import (SysUser, Patient, Department, Doctor,
                                 ScheduleSlot, Appointment)
        self.SysUser, self.Patient = SysUser, Patient
        self.Department, self.Doctor = Department, Doctor
        self.ScheduleSlot, self.Appointment = ScheduleSlot, Appointment

        # TransactionTestCase 不回滚事务，逐用例清表并重置自增计数，
        # 避免下一个用例再插入显式主键时撞自增序列。
        with connection.cursor() as cur:
            cur.execute('SET FOREIGN_KEY_CHECKS = 0')
            for t in ('operation_log', 'pre_assessment', 'appointment',
                      'schedule_slot', 'doctor', 'patient', 'admin',
                      'sys_user', 'department'):
                cur.execute(f'TRUNCATE TABLE `{t}`')
            cur.execute('SET FOREIGN_KEY_CHECKS = 1')

        self.tomorrow = datetime.date.today() + datetime.timedelta(days=1)
        self.yesterday = datetime.date.today() - datetime.timedelta(days=1)

        self.Department.objects.create(
            dept_id=1, dept_name='消化内科', alias='', description='',
            disease_keywords='反酸,腹胀', status=1, created_at=timezone.now())
        self.SysUser.objects.create(
            user_id=201, name='陈医生', phone='20000201', password='x',
            role_type=2, status=1)
        self.Doctor.objects.create(
            doctor_id=201, dept_id=1, title='主任医师', skill='反酸腹胀',
            work_status=1, gender='男', is_expert=1)
        self._make_patient(101, '王芳')
        self._make_patient(102, '李强')

        self.slot = self.ScheduleSlot.objects.create(
            slot_id=101, doctor_id=201, dept_id=1, work_date=self.tomorrow,
            period='上午', reg_type='普通', total_quota=25, booked_qty=1,
            remaining_quota=24, fee=20, status=1, created_at=timezone.now())
        self.appt = self.Appointment.objects.create(
            appointment_id=101, order_no='REG00000000000000000000000000101',
            patient_id=101, doctor_id=201, dept_id=1, slot_id=101,
            visit_date=self.tomorrow, period='上午', reg_type='普通',
            queue_no=1, fee=20, status='预约', created_at=timezone.now())

        # 隔离外部依赖：分级本地、科室推荐固定、远程结构化降级本地
        self.patches = [
            patch('core.pre_assessment_service.recommend_dept', return_value=_DEPT_RESULT),
            patch('core.ai_service.chat_completion', return_value=None),
            patch('core.pre_assessment_service.chat_completion', return_value=None),
        ]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)

    def _make_patient(self, uid, name):
        self.SysUser.objects.create(
            user_id=uid, name=name, phone=f'10000{uid}', password='x',
            role_type=1, status=1)
        self.Patient.objects.create(
            patient_id=uid, id_card_no=f'1201021990010{uid:03d}',
            gender='女', age=28, allergy='无', address='天津',
            medical_history='无', medical_no=f'M{uid:05d}',
            created_at=timezone.now())

    def _raw(self, chief='反酸、饭后腹胀', **kw):
        raw = {'chief_complaint': chief, 'present_illness': '饭后明显',
               'allergy_history': '无', 'past_history': '胃炎病史'}
        raw.update(kw)
        return raw

    def _slot_counts(self):
        s = self.ScheduleSlot.objects.get(slot_id=101)
        return s.booked_qty, s.remaining_quota

    def test_submit_creates_report_and_slot_unchanged(self):
        before = self._slot_counts()
        report = pas.submit_or_update(101, 101, self._raw())
        self.assertIsNotNone(report.pre_id)
        self.assertEqual(report.appointment_id, 101)
        self.assertEqual(report.chief_complaint, '反酸、饭后腹胀')
        self.assertEqual(report.review_result, None)
        # 预问诊不扣减 / 恢复号源
        self.assertEqual(self._slot_counts(), before)

    def test_other_patient_cannot_submit(self):
        with self.assertRaises(pas.PreAssessmentError):
            pas.submit_or_update(102, 101, self._raw())

    def test_closed_appointment_rejected(self):
        for status in ('已取消', '已就诊', '爽约'):
            self.appt.status = status
            self.appt.save(update_fields=['status'])
            with self.assertRaises(pas.PreAssessmentError):
                pas.submit_or_update(101, 101, self._raw())
            self.appt.status = '预约'
            self.appt.save(update_fields=['status'])

    def test_expired_appointment_rejected(self):
        self.appt.visit_date = self.yesterday
        self.appt.save(update_fields=['visit_date'])
        with self.assertRaises(pas.PreAssessmentError):
            pas.submit_or_update(101, 101, self._raw())

    def test_duplicate_submit_keeps_single_report(self):
        pas.submit_or_update(101, 101, self._raw())
        pas.submit_or_update(101, 101, self._raw(chief='咳嗽两天'))
        from core.models import PreAssessment
        self.assertEqual(PreAssessment.objects.filter(appointment_id=101).count(), 1)
        self.assertEqual(PreAssessment.objects.get(appointment_id=101).chief_complaint, '咳嗽两天')

    def test_unreviewed_report_can_update(self):
        pas.submit_or_update(101, 101, self._raw(chief='反酸腹胀'))
        report = pas.submit_or_update(101, 101, self._raw(chief='反酸加重'))
        self.assertEqual(report.chief_complaint, '反酸加重')
        self.assertIsNone(report.review_result)

    def test_reviewed_report_cannot_overwrite(self):
        report = pas.submit_or_update(101, 101, self._raw())
        report.review_result = '已采纳'
        report.save(update_fields=['review_result'])
        with self.assertRaises(pas.PreAssessmentError):
            pas.submit_or_update(101, 101, self._raw(chief='被覆盖的主诉'))

    def test_cancelled_report_history_kept(self):
        pas.submit_or_update(101, 101, self._raw())
        self.appt.status = '已取消'
        self.appt.save(update_fields=['status'])
        from core.models import PreAssessment
        self.assertTrue(PreAssessment.objects.filter(appointment_id=101).exists())

    def test_invalid_patient_rejected(self):
        with self.assertRaises(pas.PreAssessmentError):
            pas.submit_or_update(999, 101, self._raw())

