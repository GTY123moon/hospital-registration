# -*- coding: utf-8 -*-
"""AI 专项评测：科室推荐 / 医师号源推荐 / 预问诊 / 模型降级。

设计原则：
- 默认全部走 Mock（本地确定性编码器、假模型返回），不依赖付费或不稳定远程 API；
- 评测样本与原始结果落盘到 docs/testing/，本文件只负责执行与断言；
- 不宣称任何医疗准确性，指标只反映“在本项目虚构标注集上的匹配情况”。
"""

import datetime
import json
import urllib.error
from pathlib import Path
from unittest import SkipTest, mock

import numpy as np
from django.conf import settings

from core import doctor_recommendation_service as drs
from core import pre_assessment_service as pas
from core import recommendation_service as rec
from core.ai_provider import chat_completion
from core.pre_assessment_service import PreAssessmentError, build_report
from core.test_support import RegDBTestCase

DATASET = Path(settings.BASE_DIR) / 'core' / 'fixtures' / 'ai' / 'department_eval_100.json'


class _FakeEncoder:
    """确定性本地编码器：字符二元组哈希向量。

    不下载模型、不联网，行为可复现；仅用于覆盖“语义通道可用”的融合链路。
    """

    dim = 256

    def encode(self, text):
        vec = np.zeros(self.dim, dtype=float)
        s = (text or '').strip()
        for i in range(len(s) - 1):
            code = sum(ord(c) for c in s[i:i + 2])
            vec[code % self.dim] += 1.0
        norm = np.linalg.norm(vec)
        return vec / norm if norm else vec


def _reset_caches():
    rec._encoder = None
    rec._encoder_failed = False
    rec._dept_vectors.clear()
    drs._doctor_vectors.clear()


def _days(n):
    return datetime.date.today() + datetime.timedelta(days=n)


class DepartmentEvalTest(RegDBTestCase):
    """科室推荐评测：关键词/图谱（降级） vs 知识图谱+语义融合。"""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        if not DATASET.exists():
            raise SkipTest(
                'AI 评测数据集缺失：未检出 core/fixtures/ai/department_eval_100.json，'
                '请确认该夹具已随仓库提交，或重新生成后放回该路径')
        cls.dataset = json.loads(DATASET.read_text(encoding='utf-8'))

    def setUp(self):
        super().setUp()
        _reset_caches()
        self.dept_names = list(self.dataset['departments'])
        for i, name in enumerate(self.dept_names, start=1):
            keywords = self.dataset['departments'][name]
            self.make_dept(dept_id=i, dept_name=name,
                           disease_keywords='、'.join(keywords))

    def tearDown(self):
        _reset_caches()
        super().tearDown()

    def _run(self, cases):
        """跑一遍标注集，返回指标字典。

        指标口径：
        - 覆盖率：系统给出任意推荐结果的条目占比（含“无证据不兜底”的拒绝）；
        - 已覆盖子集：知识图谱实际抽取到症状的条目，用来看锚点路径的准确率；
        - 负样本误推荐：无关/空输入主诉被推荐科室的条数，应为 0。
        """
        from core.medical_kg import extract_positive_symptoms
        stat = {'pos': 0, 'top1': 0, 'top3': 0, 'hit': 0,
                'cov_n': 0, 'cov_top1': 0, 'cov_top3': 0, 'wrong': 0}
        for case in cases:
            got = rec.recommend(case['text'], top_n=3)
            names = [r['dept_name'] for r in got['results']]
            if case['expected'] is None:
                if names:
                    stat['wrong'] += 1
                continue
            stat['pos'] += 1
            covered = bool(extract_positive_symptoms(case['text']))
            if covered:
                stat['cov_n'] += 1
                if names[:1] == [case['expected']]:
                    stat['cov_top1'] += 1
                if case['expected'] in names[:3]:
                    stat['cov_top3'] += 1
            if names:
                stat['hit'] += 1
            if names[:1] == [case['expected']]:
                stat['top1'] += 1
            if case['expected'] in names[:3]:
                stat['top3'] += 1
        return stat

    @staticmethod
    def _ratio(stat):
        pos = stat['pos']
        cov = stat['cov_n'] or 1
        return {
            'all_top1': stat['top1'] / pos,
            'all_top3': stat['top3'] / pos,
            'coverage': stat['hit'] / pos,
            'cov_top1': stat['cov_top1'] / cov,
            'cov_top3': stat['cov_top3'] / cov,
            'wrong': stat['wrong'],
            'cov_n': stat['cov_n'],
            'pos': pos,
        }

    def test_dataset_size(self):
        cases = self.dataset['cases']
        self.assertGreaterEqual(len(cases), 100, '标注集应不少于 100 条')
        self.assertGreaterEqual(len(self.dataset['departments']), 10)
        self.assertGreaterEqual(sum(1 for c in cases if c['expected'] is None), 3,
                                '需包含空输入/无关/否定性负样本')

    def test_recommend_degraded_keyword_only(self):
        with mock.patch.object(rec, '_load_encoder', return_value=None):
            m = self._ratio(self._run(self.dataset['cases']))
        print('\n[科室推荐·关键词/图谱降级] 正样本 %d 条：整体 Top-1=%.3f Top-3=%.3f 覆盖率=%.3f；'
              '已抽取症状子集 %d 条：Top-1=%.3f Top-3=%.3f；负样本误推荐=%d'
              % (m['pos'], m['all_top1'], m['all_top3'], m['coverage'],
                 m['cov_n'], m['cov_top1'], m['cov_top3'], m['wrong']))
        # 整体命中率会被“知识图谱未收录的口语症状”拉低，故只做下限保护
        self.assertGreaterEqual(m['all_top1'], 0.30, '关键词/图谱通道整体 Top-1 异常偏低')
        self.assertGreaterEqual(m['all_top3'], 0.35, '关键词/图谱通道整体 Top-3 异常偏低')
        # 已抽取到症状的主诉，锚点路径应当稳定落位
        self.assertGreaterEqual(m['cov_top1'], 0.85, '已覆盖主诉的 Top-1 命中率过低')
        self.assertGreaterEqual(m['cov_top3'], 0.90, '已覆盖主诉的 Top-3 命中率过低')
        self.assertGreaterEqual(m['coverage'], 0.35, '覆盖率过低，建议扩充知识图谱症状词表')
        self.assertEqual(m['wrong'], 0, '无关主诉不应被兜底推荐科室')

    def test_recommend_fusion_semantic(self):
        with mock.patch.object(rec, '_load_encoder', return_value=_FakeEncoder()):
            m = self._ratio(self._run(self.dataset['cases']))
        print('[科室推荐·图谱+语义融合(模拟编码器)] Top-1=%.3f Top-3=%.3f 覆盖率=%.3f '
              '已覆盖子集 Top-1=%.3f 负样本误推荐=%d'
              % (m['all_top1'], m['all_top3'], m['coverage'],
                 m['cov_top1'], m['wrong']))
        self.assertGreaterEqual(m['cov_top1'], 0.85, '融合模式下已覆盖主诉仍应稳定命中')
        self.assertEqual(m['wrong'], 0, '融合模式下无关主诉仍不应被推荐')

    def test_semantic_channel_unavailable_notes(self):
        """本机未安装 sentence-transformers 时，语义通道必须显式降级而不是报错。"""
        rec._encoder = None
        rec._encoder_failed = True
        out = rec.recommend('最近反酸腹胀')
        self.assertTrue(out['degraded'])
        self.assertIsNone(out['model_label'])
        self.assertIn('降级', out['results'][0]['channel'])

    def test_channel_label_reflects_degradation(self):
        with mock.patch.object(rec, '_load_encoder', return_value=None):
            degraded = rec.recommend('最近反酸腹胀', top_n=3)
        _reset_caches()
        with mock.patch.object(rec, '_load_encoder', return_value=_FakeEncoder()):
            fused = rec.recommend('最近反酸腹胀', top_n=3)
        self.assertTrue(degraded['degraded'])
        self.assertFalse(fused['degraded'])
        self.assertIn('降级', degraded['results'][0]['channel'])
        self.assertIn('融合', fused['results'][0]['channel'])
        self.assertTrue(fused['results'][0]['v_score'] is not None)


class DoctorSlotEvalTest(RegDBTestCase):
    """医师推荐评测：纯语义排序 vs 号源驱动融合排序，且推荐号源必须真实可约。"""

    def setUp(self):
        super().setUp()
        _reset_caches()
        self.make_dept(dept_id=1, dept_name='消化内科',
                       disease_keywords='反酸、腹胀、胃痛')
        self.make_doctor(doctor_id=201, dept_id=1, name='张医生',
                         skill='反酸,腹胀,胃痛,幽门螺杆菌')
        self.make_doctor(doctor_id=202, dept_id=1, name='李医生', skill='反酸,胃痛')
        self.make_doctor(doctor_id=203, dept_id=1, name='王医生', skill='腹胀')
        self.s1 = self.make_slot(slot_id=601, doctor_id=201, dept_id=1,
                                 work_date=_days(1), period='上午',
                                 total_quota=10, booked_qty=1)
        self.s2 = self.make_slot(slot_id=602, doctor_id=202, dept_id=1,
                                 work_date=_days(2), period='上午',
                                 total_quota=10, booked_qty=8)
        self.s3 = self.make_slot(slot_id=603, doctor_id=203, dept_id=1,
                                 work_date=_days(3), period='下午',
                                 total_quota=4, booked_qty=4)  # 满号
        self.bad = self.make_slot(slot_id=604, doctor_id=201, dept_id=1,
                                  work_date=_days(4), period='下午',
                                  total_quota=10, booked_qty=0, status=0)  # 停诊
        # 时间重叠号源用于验证“同医生多时段聚合”
        self.s5 = self.make_slot(slot_id=605, doctor_id=201, dept_id=1,
                                 work_date=_days(5), period='上午',
                                 total_quota=10, booked_qty=0)

    def tearDown(self):
        _reset_caches()
        super().tearDown()

    def test_recommended_slots_are_bookable(self):
        with mock.patch.object(drs, '_resolve_encoder',
                               return_value=(_FakeEncoder(), '测试编码器')):
            out = drs.recommend_doctors('最近反酸腹胀胃痛', dept_id=1)
        self.assertTrue(out['results'])
        self.assertFalse(out['degraded'])
        allowed = {self.s1.slot_id, self.s2.slot_id, self.s5.slot_id}
        for card in out['results']:
            self.assertIn(card['slot_id'], allowed, '推荐了满号/停诊号源')
            self.assertGreater(card['remaining_quota'], 0)
            for other in card['other_slots']:
                self.assertIn(other['slot_id'], allowed)
        ids = [c['slot_id'] for c in out['results']]
        self.assertEqual(len(ids), len(set(ids)), '号源不应重复出现')

    def test_grouped_by_doctor(self):
        with mock.patch.object(drs, '_resolve_encoder',
                               return_value=(_FakeEncoder(), '测试编码器')):
            out = drs.recommend_doctors('反酸腹胀', dept_id=1)
        doctors = [c['doctor_id'] for c in out['results']]
        self.assertEqual(len(doctors), len(set(doctors)), '同一医生只应出现一张卡')
        zhang = [c for c in out['results'] if c['doctor_id'] == 201][0]
        self.assertTrue(zhang['other_slots'], '同医生其余可约时段应挂到 other_slots')

    def test_slot_fusion_prefers_ample_quota(self):
        """融合排序把擅长方向分与余量分一起计入，纯语义不体现余量。"""
        with mock.patch.object(drs, '_resolve_encoder',
                               return_value=(_FakeEncoder(), '测试编码器')):
            fused = drs.recommend_doctors('反酸腹胀胃痛', dept_id=1)
        top = fused['results'][0]
        self.assertGreater(top['m_score'], 0.0)
        self.assertGreater(top['q_score'], 0.0)
        self.assertGreaterEqual(top['remaining_quota'], self.s2.remaining_quota,
                                '同等相关时余量少的号源不应排在前面')
        self.assertTrue(top['reason'])

    def test_degraded_flag_when_no_encoder(self):
        with mock.patch.object(drs, '_resolve_encoder', return_value=(None, '关键词降级')):
            out = drs.recommend_doctors('反酸', dept_id=1)
        self.assertTrue(out['degraded'])
        self.assertIn('降级', out['model_label'])
        self.assertTrue(out['results'], '降级后仍应按关键词给出可约号源')

    def test_empty_reason_when_no_slot(self):
        self.make_dept(dept_id=9, dept_name='眼科', disease_keywords='视力下降')
        with mock.patch.object(drs, '_resolve_encoder',
                               return_value=(_FakeEncoder(), '测试编码器')):
            out = drs.recommend_doctors('视力下降', dept_id=9)
        self.assertEqual(out['results'], [])
        self.assertTrue(out['empty_reason'])


PRE_SAMPLES = [
    {'chief_complaint': '反酸烧心三天', 'present_illness': '饭后加重', 'allergy_history': '青霉素过敏',
     'past_history': '胃炎'},
    {'chief_complaint': '咳嗽一周', 'present_illness': '夜间明显', 'allergy_history': '无',
     'past_history': '无'},
    {'chief_complaint': '胸闷气短', 'present_illness': '上楼梯明显', 'allergy_history': '未提供',
     'past_history': '高血压五年'},
    {'chief_complaint': '头痛伴恶心', 'present_illness': '两天', 'allergy_history': '无', 'past_history': '偏头痛'},
    {'chief_complaint': '血糖偏高', 'present_illness': '体检发现', 'allergy_history': '无', 'past_history': '无'},
    {'chief_complaint': '腰疼', 'present_illness': '弯腰时加重', 'allergy_history': '磺胺过敏', 'past_history': '腰椎间盘突出'},
    {'chief_complaint': '尿频尿急', 'present_illness': '三天', 'allergy_history': '无', 'past_history': '无'},
    {'chief_complaint': '皮疹瘙痒', 'present_illness': '吃海鲜后出现', 'allergy_history': '海鲜过敏', 'past_history': '湿疹'},
    {'chief_complaint': '孩子发烧', 'present_illness': '昨晚 38.5 度', 'allergy_history': '无', 'past_history': '无'},
    {'chief_complaint': '耳鸣', 'present_illness': '一周', 'allergy_history': '无', 'past_history': '无'},
    {'chief_complaint': '视力模糊', 'present_illness': '看屏幕久了加重', 'allergy_history': '无', 'past_history': '近视'},
    {'chief_complaint': '腹泻', 'present_illness': '一天四次', 'allergy_history': '无', 'past_history': '无'},
    {'chief_complaint': '心慌', 'present_illness': '安静时明显', 'allergy_history': '无', 'past_history': '甲亢'},
    {'chief_complaint': '关节痛', 'present_illness': '遇冷加重', 'allergy_history': '无', 'past_history': '无'},
    {'chief_complaint': '咽喉痛', 'present_illness': '吞咽时明显', 'allergy_history': '无', 'past_history': '扁桃体炎'},
    {'chief_complaint': '胸闷胸痛', 'present_illness': '活动后出现，休息缓解', 'allergy_history': '无', 'past_history': '冠心病'},
    {'chief_complaint': '皮肤干痒', 'present_illness': '冬季加重', 'allergy_history': '无', 'past_history': '无'},
    {'chief_complaint': '头晕', 'present_illness': '起床时明显', 'allergy_history': '无', 'past_history': '贫血'},
    {'chief_complaint': '胃痛', 'present_illness': '空腹时加重', 'allergy_history': '无', 'past_history': '胃溃疡'},
    {'chief_complaint': '鼻塞流涕', 'present_illness': '换季出现', 'allergy_history': '尘螨过敏', 'past_history': '鼻炎'},
    {'chief_complaint': '胸闷', 'present_illness': '伴随咳嗽', 'allergy_history': '', 'past_history': ''},
    {'chief_complaint': '反复发烧', 'present_illness': '三天未退', 'allergy_history': '未提供', 'past_history': '未提供'},
    {'chief_complaint': '腿肿', 'present_illness': '晨起明显', 'allergy_history': '无', 'past_history': '肾病'},
    {'chief_complaint': '失眠', 'present_illness': '一个月', 'allergy_history': '无', 'past_history': '无'},
    {'chief_complaint': '肚子胀', 'present_illness': '饭后明显', 'allergy_history': '无', 'past_history': '无'},
]


class PreAssessmentEvalTest(RegDBTestCase):
    """AI 预问诊：字段完整性、缺失字段、风险提示、责任边界与降级。"""

    def setUp(self):
        super().setUp()
        _reset_caches()
        self.make_dept(dept_id=1, dept_name='消化内科',
                       disease_keywords='反酸、腹胀、胃痛')

    def test_25_samples_field_integrity(self):
        self.assertGreaterEqual(len(PRE_SAMPLES), 20)
        self.assertLessEqual(len(PRE_SAMPLES), 30)
        missing_uses_placeholder = 0
        for sample in PRE_SAMPLES:
            with mock.patch.object(pas, '_remote_structured', return_value=None):
                report = build_report(dict(sample))
            fields = report['fields']
            for key in ('chief_complaint', 'present_illness', 'allergy_history',
                        'past_history', 'risk_level', 'ai_summary'):
                self.assertIn(key, fields)
            self.assertTrue(fields['chief_complaint'])
            self.assertEqual(report['source'], '本地规则降级')
            structured = json.loads(report['structured_report'])
            self.assertEqual(structured['raw'], pas.normalize_records(sample))
            if pas.MISSING in (fields['present_illness'], fields['allergy_history'],
                               fields['past_history']):
                missing_uses_placeholder += 1
        print('\n[预问诊] 样本 %d 条，字段缺失使用占位提示 %d 条'
              % (len(PRE_SAMPLES), missing_uses_placeholder))
        self.assertGreater(missing_uses_placeholder, 0,
                           '缺少字段时应显式标注未提供，而不是留空')

    def test_missing_chief_complaint_rejected(self):
        with self.assertRaises(PreAssessmentError):
            build_report({'chief_complaint': '', 'present_illness': '三天',
                          'allergy_history': '无', 'past_history': '无'})

    def test_risk_notice_on_high_risk_words(self):
        self.assertIn('胸痛', rec.HIGH_RISK_KEYWORDS)
        with mock.patch.object(pas, '_remote_structured', return_value=None):
            report = build_report({'chief_complaint': '突发胸痛伴大汗',
                                   'present_illness': '十分钟',
                                   'allergy_history': '无', 'past_history': '无'})
        self.assertEqual(report['risk_level'], '高危')
        structured = json.loads(report['structured_report'])
        self.assertEqual(structured['risk_level'], '高危')

    def test_responsibility_boundary_no_diagnosis(self):
        with mock.patch.object(pas, '_remote_structured', return_value=None):
            report = build_report({'chief_complaint': '反酸腹胀三天',
                                   'present_illness': '饭后加重',
                                   'allergy_history': '青霉素过敏', 'past_history': '胃炎'})
        summary = report['fields']['ai_summary']
        for word in ('确诊', '诊断为', '建议服用', '处方', '用药方案'):
            self.assertNotIn(word, summary, '本地报告不应给出诊断或用药结论')
        self.assertIn('反酸腹胀三天', summary, '摘要只应复述患者原话')

    def test_unconfigured_model_degrades(self):
        with mock.patch.object(pas, 'is_configured', return_value=False):
            self.assertIsNone(pas._remote_structured({'chief_complaint': '头痛'}))

    def test_invalid_json_response_degrades(self):
        with mock.patch.object(pas, 'is_configured', return_value=True), \
                mock.patch.object(pas, 'chat_completion', return_value='抱歉，我无法整理'):
            self.assertIsNone(pas._remote_structured({'chief_complaint': '头痛'}))
        with mock.patch.object(pas, 'is_configured', return_value=True), \
                mock.patch.object(pas, 'chat_completion', return_value='{不是合法json'):
            self.assertIsNone(pas._remote_structured({'chief_complaint': '头痛'}))

    def test_model_fills_no_fabricated_history(self):
        """模型只回填了主诉时，其余字段必须回到患者原话，不得采用模型补造内容。"""
        payload = {'chief_complaint': '反酸', 'present_illness': '', 'allergy_history': '未提供',
                   'past_history': '', 'ai_summary': '患者主诉反酸'}
        with mock.patch.object(pas, 'is_configured', return_value=True), \
                mock.patch.object(pas, 'chat_completion',
                                  return_value=json.dumps(payload, ensure_ascii=False)):
            out = pas._remote_structured({'chief_complaint': '反酸烧心',
                                          'present_illness': '饭后加重',
                                          'allergy_history': '无', 'past_history': '胃炎'})
        self.assertEqual(out['records']['chief_complaint'], '反酸')
        self.assertEqual(out['records']['present_illness'], '饭后加重')
        self.assertEqual(out['records']['past_history'], '胃炎')
        self.assertEqual(out['ai_summary'], '患者主诉反酸')

    def test_provider_timeout_returns_none(self):
        with mock.patch('core.ai_provider.get_provider',
                        return_value=('https://example.invalid/v1', 'k', 'm')), \
                mock.patch('urllib.request.urlopen',
                           side_effect=urllib.error.URLError('timed out')):
            self.assertIsNone(chat_completion([{'role': 'user', 'content': 'x'}]))

    def test_provider_malformed_body_returns_none(self):
        fake_resp = mock.MagicMock()
        fake_resp.__enter__.return_value.read.return_value = b'{"choices": []}'
        with mock.patch('core.ai_provider.get_provider',
                        return_value=('https://example.invalid/v1', 'k', 'm')), \
                mock.patch('urllib.request.urlopen', return_value=fake_resp):
            self.assertIsNone(chat_completion([{'role': 'user', 'content': 'x'}]))


class ReportSyncTest(RegDBTestCase):
    """预问诊报告落库与预约同步（只验证服务层与数据库，不伪造浏览器结果）。"""

    def setUp(self):
        super().setUp()
        _reset_caches()
        self.make_dept(dept_id=1, dept_name='消化内科',
                       disease_keywords='反酸、腹胀、胃痛')
        self.make_doctor(doctor_id=201, dept_id=1, name='张医生')
        self.make_slot(slot_id=601, doctor_id=201, dept_id=1,
                       work_date=_days(1), period='上午', total_quota=10, booked_qty=0)
        self.make_patient(patient_id=101)

    def test_submit_or_update_syncs_report(self):
        from core.booking_service import create_appointment
        from core.models import PreAssessment
        appt = create_appointment(101, 601)
        with mock.patch.object(pas, '_remote_structured', return_value=None):
            report = pas.submit_or_update(101, appt.appointment_id, {
                'chief_complaint': '反酸腹胀', 'present_illness': '饭后加重',
                'allergy_history': '无', 'past_history': '胃炎'})
        self.assertEqual(report.chief_complaint, '反酸腹胀')
        self.assertEqual(report.risk_level, '中低危')
        stored = json.loads(report.structured_report)
        self.assertEqual(stored['source'], '本地规则降级')
        self.assertEqual(stored['structured']['chief_complaint'], '反酸腹胀')
        row = PreAssessment.objects.get(appointment_id=appt.appointment_id)
        self.assertEqual(row.chief_complaint, '反酸腹胀')
        self.assertEqual(row.matched_dept, '消化内科')
        self.assertEqual(json.loads(row.structured_report)['source'], '本地规则降级')
