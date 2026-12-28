"""科室推荐评测脚本（课设实验第 7 项）。

在 ``docs/ai/department_eval.json`` 的人工标注合成样本上，分别评测三种召回/排序通道：

- ``keyword``：知识图谱 + 关键词匹配（K 通道）
- ``semantic``：本地多语言语义向量余弦相似度（V 通道）
- ``fused``：0.4·K + 0.6·V 融合推荐（线上口径，含语义强证据门槛）

指标：ACC@1（首位命中）、ACC@3（前三位命中）、推荐覆盖率（产生非空推荐的样本占比）。

运行：在工程根目录执行
    python docs/ai/evaluate.py

说明：当前业务库候选科室仅 3 个，Top-3 天然容易接近满分，区分能力有限；
后续需由科室管理成员扩充候选科室与标注样本后再复测，本脚本不伪造准确率。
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

from core.models import Department  # noqa: E402
from core import medical_kg  # noqa: E402
from core import recommendation_service as rs  # noqa: E402

EVAL_JSON = ROOT / 'docs' / 'ai' / 'department_eval.json'
OUT_JSON = ROOT / 'docs' / 'ai' / 'eval_result.json'

CHANNEL_LABELS = {
    'keyword': '关键词/知识图谱匹配',
    'semantic': '语义向量匹配',
    'fused': '知识图谱融合推荐',
}


def _rank(symptom, channel, depts, encoder, dept_vecs):
    """返回某通道按得分降序的科室名称列表（已应用各通道保留口径）。"""
    scored = []
    for d in depts:
        symptoms = medical_kg.extract_positive_symptoms(symptom)
        k, _hits = rs._keyword_score(d, symptoms)
        v = None
        if encoder is not None:
            qv = np.asarray(encoder.encode(symptom), dtype=float)
            v = max(0.0, rs._cosine(qv, dept_vecs[d.dept_id]))

        if channel == 'keyword':
            if k <= 0:
                continue
            key = k
        elif channel == 'semantic':
            if v is None:
                continue
            key = v
        else:  # fused，与线上口径一致
            if k == 0 and (v is None or v < rs.SEMANTIC_STRONG_THRESHOLD):
                continue
            key = rs.WEIGHT_KG * k + rs.WEIGHT_SEMANTIC * v if v is not None else k

        scored.append((d.dept_name, key))
    scored.sort(key=lambda x: x[1], reverse=True)
    return [name for name, _ in scored]


def main():
    data = json.loads(EVAL_JSON.read_text(encoding='utf-8'))
    samples = data['samples']
    depts = list(Department.objects.filter(status=1).order_by('dept_id'))

    encoder = rs._load_encoder()
    semantic_ok = encoder is not None

    dept_vecs = {}
    if semantic_ok:
        for d in depts:
            dept_vecs[d.dept_id] = np.asarray(
                encoder.encode(rs._dept_text(d)), dtype=float)

    labeled = [s for s in samples if s['expected_dept']]
    n_labeled = len(labeled)
    total = len(samples)

    channels = ['keyword', 'semantic', 'fused']
    stats = {c: {'top1': 0, 'top3': 0, 'covered': 0, 'false_pick': 0}
             for c in channels}

    for s in samples:
        exp = s['expected_dept']
        for c in channels:
            rank = _rank(s['symptom'], c, depts, encoder, dept_vecs)
            if rank:
                stats[c]['covered'] += 1
            if exp is None:
                # 不应推荐的样本：记录是否被误排上
                if rank:
                    stats[c]['false_pick'] += 1
                continue
            if rank and rank[0] == exp:
                stats[c]['top1'] += 1
            if exp in rank[:3]:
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
        'model': rs.MODEL_NAME if semantic_ok else None,
        'semantic_available': semantic_ok,
        'weight_kg': rs.WEIGHT_KG,
        'weight_semantic': rs.WEIGHT_SEMANTIC,
        'labeled_samples': n_labeled,
        'total_samples': total,
        'candidate_departments': [d.dept_name for d in depts],
        'note': '候选科室仅 3 个，Top-3 区分能力有限；扩充候选与标注样本后复测。',
        'summary': summary,
    }
    OUT_JSON.write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')

    print(f"语义通道可用: {semantic_ok} | 模型: {result['model']}")
    print(f"标注样本: {n_labeled} / 总样本: {total} | 候选科室: {result['candidate_departments']}")
    print(f"{'算法':<18}{'Top-1':>10}{'Top-3':>10}{'覆盖率':>10}{'误推荐(空标签)':>16}")
    for c in channels:
        s = summary[c]
        print(f"{s['label']:<18}{s['ACC@1']:>10}{s['ACC@3']:>10}"
              f"{s['coverage']:>10}{s['false_pick_on_null']:>16}")
    print(f"\n结果已写入: {OUT_JSON}")


if __name__ == '__main__':
    main()
