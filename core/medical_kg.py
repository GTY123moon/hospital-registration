"""轻量级症状—疾病类别—科室知识图谱（core）。

说明：本课设演示用的**规则型知识图谱**，由 Python 字典与关系三元组邻接表表示，
不是训练得到的知识图谱嵌入（KGE）模型。层级关系：

    症状节点 → 疾病类别节点 → 通用科室节点 → 本院实际科室节点

- 本院科室从 ``department`` 表读取（名称 / 别名 / 关键词 / 简介）；
- 通用科室与本院科室按科室名或别名匹配；
- 否定描述（如"不疼、没有头晕"）保留为阴性，不计为阳性命中。
"""

import re

# 症状前紧邻的否定标记：命中即视为阴性症状，不作为阳性证据
NEGATION_MARKERS = ('没有', '未见', '不', '没', '无', '未', '别')

# 患者口语 → 图谱标准症状词（同义词归一）
SYNONYMS = {
    '烧心': '反酸',
    '胃疼': '腹痛',
    '腰疼': '腰痛',
    '脖子痛': '颈肩痛',
    '手麻': '肢体麻木',
    '脚麻': '肢体麻木',
    '头晕': '头晕',
}

# 症状词 → 疾病类别（三元组：症状 belongs_to 疾病类别）
SYMPTOM_TO_CATEGORY = {
    '腹痛': '消化系统疾病', '腹泻': '消化系统疾病', '反酸': '消化系统疾病',
    '腹胀': '消化系统疾病', '恶心': '消化系统疾病', '便秘': '消化系统疾病',
    '腰痛': '运动系统疾病', '关节痛': '运动系统疾病', '扭伤': '运动系统疾病',
    '骨折': '运动系统疾病', '颈肩痛': '运动系统疾病',
    '头痛': '神经系统疾病', '头晕': '神经系统疾病', '失眠': '神经系统疾病',
    '肢体麻木': '神经系统疾病', '眩晕': '神经系统疾病',
}

# 疾病类别 → 通用科室（三元组：类别 refers_to 通用科室）
CATEGORY_TO_GENERIC = {
    '消化系统疾病': '消化内科',
    '运动系统疾病': '骨科',
    '神经系统疾病': '神经内科',
}

# 图谱中已知的全部症状词（标准词 + 同义词）
KNOWN_SYMPTOMS = sorted(
    set(SYMPTOM_TO_CATEGORY.keys()) | set(SYNONYMS.keys()),
    key=len, reverse=True,
)

_PUNCT_RE = re.compile(r'[，。！？、；：,.!?;:\s]+')


def _normalize(text: str) -> str:
    """去掉标点与空白，便于子串匹配。"""
    return _PUNCT_RE.sub('', text or '')


def _is_negated(flat: str, start: int) -> bool:
    """判断 flat[start:start+len] 这个症状前是否带否定标记。"""
    prefix = flat[max(0, start - 2):start]
    return any(marker in prefix for marker in NEGATION_MARKERS)


def standard_symptom(raw: str) -> str:
    """同义词归一到图谱标准症状词；未收录原样返回。"""
    return SYNONYMS.get(raw, raw)


def extract_positive_symptoms(text: str) -> list[str]:
    """抽取主诉中的阳性标准症状词；被否定的症状剔除。

    :return: 去重后的标准症状词列表，按在原文中出现顺序排列
    """
    flat = _normalize(text)
    if not flat:
        return []

    positives, seen = [], set()
    for sym in KNOWN_SYMPTOMS:
        idx = flat.find(sym)
        if idx == -1:
            continue
        if _is_negated(flat, idx):
            continue
        std = standard_symptom(sym)
        if std not in seen:
            seen.add(std)
            positives.append(std)
    return positives


def kg_path(symptom: str) -> str | None:
    """返回某症状在图谱中的关系路径，如：症状 → 消化系统疾病 → 消化内科。"""
    category = SYMPTOM_TO_CATEGORY.get(symptom)
    if not category:
        return None
    generic = CATEGORY_TO_GENERIC.get(category)
    if not generic:
        return f'{symptom} → {category}'
    return f'{symptom} → {category} → {generic}'


def categories_for_symptoms(symptoms: list[str]) -> dict[str, list[str]]:
    """按症状聚合疾病类别与通用科室。

    :return: {通用科室: [命中的标准症状词]}
    """
    mapping: dict[str, list[str]] = {}
    for sym in symptoms:
        category = SYMPTOM_TO_CATEGORY.get(sym)
        generic = CATEGORY_TO_GENERIC.get(category) if category else None
        if not generic:
            continue
        mapping.setdefault(generic, [])
        if sym not in mapping[generic]:
            mapping[generic].append(sym)
    return mapping
