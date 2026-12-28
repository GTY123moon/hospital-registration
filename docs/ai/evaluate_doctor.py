"""医生—时段推荐评测脚本（课设实验第 8 项）。

在 ``docs/ai/doctor_eval.json`` 的人工标注合成样本上，对比两种排序通道：

- ``semantic``：仅按擅长方向语义匹配 M 排序（纯语义排序）；
- ``fused``：号源驱动融合排序 ``S = 0.65·M + 0.25·Q + 0.10·H``。

医生、号源充裕度 Q、历史履约 H 均为**脚本内独立合成**的测试数据，不读取
真实业务库历史预约；本评测只检验排序算法行为，不代表真实医疗适配效果。

指标：有效号源推荐率（coverage，产生非空推荐的样本占比）、ACC@1（首位医生
所属科室命中期望科室）、ACC@3（前三含期望科室医生）、空标签样本误推荐数。

模型口径：优先本地 MPNet（doctor_encoder）；不可用时回退 MiniLM，再退回关键词
规则。结果 JSON 中 ``semantic_available`` 与 ``model_label`` 如实记录实际使用的模型，
降级结果不会标注为 MPNet 实测。

运行：工程根目录执行
    python docs/ai/evaluate_doctor.py
"""

import json
import os
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'medical_platform.settings')
import django  # noqa: E402
django.setup()

import numpy as np  # noqa: E402

from core import medical_kg  # noqa: E402
from core import doctor_recommendation_service as drs  # noqa: E402

EVAL_JSON = ROOT / 'docs' / 'ai' / 'doctor_eval.json'
OUT_JSON = ROOT / 'docs' / 'ai' / 'doctor_eval_result.json'

CHANNEL_LABELS = {
    'semantic': '纯语义排序',
    'fused': '号源驱动融合排序',
}

# 合成医生池：每个科室两名医生，擅长文本、号源充裕度 Q、历史履约 H 人为设定
# （H 为履约率 0~1；中性 0.5 表示样本不足）。仅用于排序因素检验。
SYNTH_POOL = {
    '消化内科': [
        {'doctor': '陈医生', 'skill': '反酸,腹胀,恶心,胃痛', 'q': 0.95, 'h': 0.5},
        {'doctor': '王医生', 'skill': '胃炎,消化不良,肠道疾病', 'q': 0.40, 'h': 0.70},
    ],
    '骨科': [
        {'doctor': '李医生', 'skill': '腰痛,关节痛,扭伤,骨折', 'q': 0.90, 'h': 0.5},
        {'doctor': '赵医生', 'skill': '颈肩痛,关节退行性病变', 'q': 0.50, 'h': 0.60},
    ],
    '神经内科': [
        {'doctor': '孙医生', 'skill': '头痛,头晕,失眠,眩晕', 'q': 1.00, 'h': 0.5},
        {'doctor': '周医生', 'skill': '肢体麻木,脑血管调理', 'q': 0.35, 'h': 0.65},
    ],
}


def _resolve_encoder():
    """与线上一致的降级链：MPNet → MiniLM → 关键词。返回 (encoder, label, ok)。"""
    mpnet = drs._load_mpnet()
    if mpnet is not None:
        return mpnet, drs.DOCTOR_MODEL_NAME, True
    minilm = drs.load_minilm()
    if minilm is not None:
        from core.recommendation_service import MODEL_NAME
        return minilm, MODEL_NAME, True
    return None, '关键词规则降级', False


def _keyword_match(skill: str, symptoms: list[str]) -> float:
    if not symptoms:
        return 0.0
    hits = [s for s in symptoms if s in skill]
    return len(hits) / len(symptoms)


def main():
    data = json.loads(EVAL_JSON.read_text(encoding='utf-8'))
    samples = data['samples']

    encoder, model_label, semantic_ok = _resolve_encoder()

    # 预编码合成医生擅长文本
    doctor_vecs = {}
    for dept, docs in SYNTH_POOL.items():
        for d in docs:
            if semantic_ok:
                doctor_vecs[(dept, d['doctor'])] = np.asarray(
                    encoder.encode(d['skill']), dtype=float)

    channels = ['semantic', 'fused']
    stats = {c: {'top1': 0, 'top3': 0, 'covered': 0, 'false_pick': 0}
             for c in channels}
    n_labeled = sum(1 for s in samples if s['expected_dept'])
    total = len(samples)

    for s in samples:
        symptom = s['symptom']
        expected = s['expected_dept']
        symptoms = medical_kg.extract_positive_symptoms(symptom)
        query_vec = None
        if semantic_ok and symptom:
            query_vec = np.asarray(encoder.encode(symptom), dtype=float)

        # 计算每位医生子分
        scored = []
        for dept, docs in SYNTH_POOL.items():
            for d in docs:
                if semantic_ok:
                    m = max(0.0, drs._cosine(query_vec, doctor_vecs[(dept, d['doctor'])]))
                else:
                    m = _keyword_match(d['skill'], symptoms)
                fused = drs.WEIGHT_M * m + drs.WEIGHT_Q * d['q'] + drs.WEIGHT_H * d['h']
                scored.append({'dept': dept, 'doctor': d['doctor'], 'm': m, 'fused': fused})

        for c in channels:
            key = 'm' if c == 'semantic' else 'fused'
            ranked = sorted(scored, key=lambda x: x[key], reverse=True)
            rank_depts = [x['dept'] for x in ranked]
            if ranked:
                stats[c]['covered'] += 1
            if expected is None:
                if ranked:
                    stats[c]['false_pick'] += 1
                continue
            if rank_depts and rank_depts[0] == expected:
                stats[c]['top1'] += 1
            if expected in rank_depts[:3]:
                stats[c]['top3'] += 1

    summary = {}
    for c in channels:
        m = stats[c]
        summary[c] = {
            'label': CHANNEL_LABELS[c],
            'ACC@1': round(m['top1'] / n_labeled, 3) if n_labeled else None,
            'ACC@3': round(m['top3'] / n_labeled, 3) if n_labeled else None,
            'coverage': round(m['covered'] / total, 3),
            'false_pick_on_null': m['false_pick'],
        }

    result = {
        'model': model_label if semantic_ok else None,
        'semantic_available': semantic_ok,
        'weight_m': drs.WEIGHT_M,
        'weight_q': drs.WEIGHT_Q,
        'weight_h': drs.WEIGHT_H,
        'labeled_samples': n_labeled,
        'total_samples': total,
        'candidate_departments': list(SYNTH_POOL.keys()),
        'note': '医生/号源/履约为脚本内合成数据，仅检验排序算法行为，不代表真实医疗适配；'
                '当前候选科室仅 3 个，Top-3 区分度有限，扩充候选与样本后复测。',
        'summary': summary,
    }
    OUT_JSON.write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')

    print(f"语义通道可用: {semantic_ok} | 模型: {model_label}")
    print(f"标注样本: {n_labeled} / 总样本: {total} | 候选科室: {result['candidate_departments']}")
    print(f"{'算法':<18}{'Top-1':>10}{'Top-3':>10}{'推荐率':>10}{'误推荐(空标签)':>16}")
    for c in channels:
        x = summary[c]
        print(f"{x['label']:<18}{x['ACC@1']:>10}{x['ACC@3']:>10}"
              f"{x['coverage']:>10}{x['false_pick_on_null']:>16}")
    print(f"\n结果已写入: {OUT_JSON}")


if __name__ == '__main__':
    main()
