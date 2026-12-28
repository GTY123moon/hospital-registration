"""科室智能推荐服务（core）。

两条召回通道融合排序：

- **知识图谱 / 关键词通道（K）**：基于 ``medical_kg`` 的症状—类别—科室路径，
  结合科室关键词、别名、简介做命中覆盖打分；
- **语义向量通道（V）**：本地多语言 Sentence-BERT 编码主诉与科室描述，
  计算余弦相似度；模型未安装 / 未下载 / 加载失败时自动降级到纯规则通道。

融合初始权重：``S = 0.4·K + 0.6·V``（语义通道不可用时退化为 S = K）。
权重为课设初始方案，后续由评测样本调整，不宣称最优。

说明：AI 结果仅用于挂号科室选择辅助，不生成诊断、用药或治疗意见。
"""

from pathlib import Path

import numpy as np

from core import medical_kg
from core.ai_service import HIGH_RISK_KEYWORDS
from core.models import Department

# 语义模型名与本地缓存目录（模型权重不进 Git）
MODEL_NAME = 'sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2'
_LOCAL_DIR = Path(__file__).resolve().parent.parent / 'local_models' / 'department_encoder'

# 融合初始权重：知识图谱/关键词 40%，语义向量 60%
WEIGHT_KG = 0.4
WEIGHT_SEMANTIC = 0.6

# 综合分低于该阈值的科室不进入推荐，避免强行补满 3 个
SCORE_THRESHOLD = 0.05

# 无图谱/关键词证据时，语义相似度达到该门槛才视为强证据，避免无关科室被语义兜底排上
SEMANTIC_STRONG_THRESHOLD = 0.5

_encoder = None
_encoder_failed = False
# 科室向量缓存：{dept_id: np.ndarray}
_dept_vectors: dict[int, np.ndarray] = {}


def _load_encoder():
    """懒加载本地语义模型；失败标记降级，不抛异常打断主流程。"""
    global _encoder, _encoder_failed
    if _encoder is not None or _encoder_failed:
        return _encoder
    try:
        from sentence_transformers import SentenceTransformer
        if _LOCAL_DIR.exists():
            _encoder = SentenceTransformer(str(_LOCAL_DIR))
        else:
            _encoder = SentenceTransformer(MODEL_NAME)
            _encoder.save(str(_LOCAL_DIR))
    except Exception:
        _encoder = None
        _encoder_failed = True
    return _encoder


def _cosine(a: np.ndarray, b: np.ndarray) -> float:
    na, nb = np.linalg.norm(a), np.linalg.norm(b)
    if na == 0 or nb == 0:
        return 0.0
    return float(np.dot(a, b) / (na * nb))


def _dept_text(dept) -> str:
    """拼接科室可用于语义匹配的文本（名称、别名、简介、关键词）。"""
    parts = [dept.dept_name, dept.alias or '', dept.description or '',
             dept.disease_keywords or '']
    return '，'.join(p for p in parts if p)


def _keyword_score(dept, symptoms: list[str]) -> tuple[float, list[str]]:
    """知识图谱 / 关键词通道打分。

    :return: (0~1 覆盖率得分, 命中的标准症状词)
    """
    haystack = ' '.join([
        dept.dept_name, dept.alias or '', dept.description or '',
        dept.disease_keywords or '',
    ])
    hits = [sym for sym in symptoms if sym in haystack]
    if not symptoms:
        return 0.0, hits
    return len(hits) / len(symptoms), hits


def _risk_assessment(text: str) -> dict:
    """复用现有高危关键词规则做风险提示；关键词未命中不等于无风险。"""
    hits = [kw for kw in HIGH_RISK_KEYWORDS if kw in (text or '')]
    if hits:
        return {
            'level': '高危',
            'matched': '、'.join(hits),
            'notice': '描述中出现需紧急关注的表现，建议优先线下就诊或急诊，'
                      '以下科室推荐不能作为唯一处理方式。',
        }
    return {'level': '中低危', 'matched': None, 'notice': ''}


def recommend(text: str, departments=None, top_n: int = 3) -> dict:
    """返回 Top-N 科室推荐结果。

    :param text: 患者主诉症状描述
    :param departments: 可注入的科室查询集/列表，默认读库中启用科室（便于测试）
    :param top_n: 最多返回科室数
    """
    text = (text or '').strip()
    if departments is None:
        departments = Department.objects.filter(status=1).order_by('dept_id')

    symptoms = medical_kg.extract_positive_symptoms(text)
    risk = _risk_assessment(text)
    encoder = _load_encoder()
    semantic_ok = encoder is not None

    # 主诉向量（语义通道可用时才编码）
    query_vector = None
    if semantic_ok and text:
        query_vector = np.asarray(encoder.encode(text), dtype=float)

    results = []
    for dept in departments:
        _, direct_hits = _keyword_score(dept, symptoms)
        dept_alias = getattr(dept, 'alias', '') or ''

        # 知识图谱锚点通道：症状→疾病类别→通用科室→本院科室。
        # 以“疾病—通用科室”为中间锚点解决名称异构（如“胃肠科/脾胃科”→消化内科），
        # 即使症状词没有直接出现在科室简介里，也能经关系路径落位到本院科室。
        anchor_paths = []
        anchor_symptoms = []
        for sym in symptoms:
            path = medical_kg.resolve_dept_path(sym, dept.dept_name, dept_alias)
            if path:
                anchor_symptoms.append(sym)
                anchor_paths.append(path)

        # 关键词直接命中与图谱锚点命中合并为 KG 证据
        matched = list(dict.fromkeys(direct_hits + anchor_symptoms))
        k_score = len(matched) / len(symptoms) if symptoms else 0.0

        v_score = None
        if semantic_ok:
            if query_vector is None:
                v_score = 0.0
            else:
                if dept.dept_id not in _dept_vectors:
                    _dept_vectors[dept.dept_id] = np.asarray(
                        encoder.encode(_dept_text(dept)), dtype=float)
                v_score = max(0.0, _cosine(query_vector, _dept_vectors[dept.dept_id]))

        if semantic_ok:
            score = WEIGHT_KG * k_score + WEIGHT_SEMANTIC * v_score
            channel = '知识图谱+语义向量融合'
        else:
            score = k_score
            channel = '知识图谱/关键词（语义模型降级）'

        # 无图谱/关键词证据时，纯语义弱相关科室不保留，避免否定/无关主诉被兜底排上
        if k_score == 0 and (v_score is None or v_score < SEMANTIC_STRONG_THRESHOLD):
            continue

        if score < SCORE_THRESHOLD:
            continue

        # 关系路径：优先展示到本院科室的完整锚点路径，其次“症状→类别→通用科室”短路径
        paths = list(anchor_paths)
        for sym in matched:
            if not any(sym in p for p in paths):
                short_path = medical_kg.kg_path(sym)
                if short_path:
                    paths.append(short_path)
        primary_path = paths[0] if paths else None

        reason_parts = []
        if anchor_paths:
            reason_parts.append('知识图谱映射：' + anchor_paths[0])
        elif matched:
            reason_parts.append(
                '症状词「%s」与科室诊疗范围匹配' % '、'.join(matched[:4]))
        if v_score is not None:
            reason_parts.append('语义相似度 %.2f' % v_score)
        reason = '；'.join(reason_parts) or '与科室诊疗范围相关'

        results.append({
            'dept_id': dept.dept_id,
            'dept_name': dept.dept_name,
            'score': round(score, 4),
            'k_score': round(k_score, 4),
            'v_score': round(v_score, 4) if v_score is not None else None,
            'matched_keywords': matched,
            'kg_path': primary_path,
            'kg_paths': paths,
            'kg_anchor': bool(anchor_paths),
            'reason': reason,
            'channel': channel,
        })

    # 综合分降序；分数持平时有明确 KG 锚点路径的科室优先，用于模糊主诉的歧义消解
    results.sort(key=lambda x: (-x['score'], 0 if x['kg_anchor'] else 1))
    results = results[:top_n]

    return {
        'results': results,
        'symptoms': symptoms,
        'risk': risk,
        'semantic_available': semantic_ok,
        'model_label': MODEL_NAME if semantic_ok else None,
        'degraded': not semantic_ok,
        'empty_reason': None if results else '没有足够匹配证据，请补充更具体的症状描述或选择线下就诊。',
    }
