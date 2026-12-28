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
    # 耳鼻咽喉常见口语说法
    '声音沙哑': '声音嘶哑',
    '声音哑': '声音嘶哑',
    '沙哑': '声音嘶哑',
    '嗓子哑': '声音嘶哑',
    '喉咙痛': '咽痛',
    '嗓子疼': '咽痛',
    '嗓子痛': '咽痛',
}

# 症状词 → 疾病类别（三元组：症状 belongs_to 疾病类别）
SYMPTOM_TO_CATEGORY = {
    '腹痛': '消化系统疾病', '腹泻': '消化系统疾病', '反酸': '消化系统疾病',
    '腹胀': '消化系统疾病', '恶心': '消化系统疾病', '便秘': '消化系统疾病',
    '腰痛': '运动系统疾病', '关节痛': '运动系统疾病', '扭伤': '运动系统疾病',
    '骨折': '运动系统疾病', '颈肩痛': '运动系统疾病',
    '头痛': '神经系统疾病', '头晕': '神经系统疾病', '失眠': '神经系统疾病',
    '肢体麻木': '神经系统疾病', '眩晕': '神经系统疾病',
    '声音嘶哑': '耳鼻咽喉疾病', '咽痛': '耳鼻咽喉疾病',
}

# 疾病类别 → 通用科室（三元组：类别 refers_to 通用科室）
CATEGORY_TO_GENERIC = {
    '消化系统疾病': '消化内科',
    '运动系统疾病': '骨科',
    '神经系统疾病': '神经内科',
    '耳鼻咽喉疾病': '耳鼻咽喉科',
}

# 通用科室 → 本院科室名称/别名核心匹配词（“中间锚点”的最后一跳）。
# 用于解决患者口语/旧科室名与本院标准科室名的异构，例如“胃肠科/脾胃科”→“消化内科”。
GENERIC_DEPT_TERMS = {
    '消化内科': ('消化', '胃肠', '脾胃', '肝胆'),
    '骨科': ('骨科', '骨伤', '运动医学', '创伤', '关节', '颈肩', '腰腿'),
    '神经内科': ('神经内科', '神经科', '脑病', '脑血管'),
    '耳鼻咽喉科': ('耳鼻咽喉', '耳鼻喉', '咽喉', '声带'),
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


def generic_for_symptom(symptom: str) -> str | None:
    """症状对应的通用科室锚点；未收录的症状返回 None。"""
    category = SYMPTOM_TO_CATEGORY.get(symptom)
    return CATEGORY_TO_GENERIC.get(category) if category else None


def match_generic_dept(generic: str, dept_text: str) -> bool:
    """判断通用科室锚点能否落到某个本院科室文本（名称/别名/简介）上。

    优先使用 GENERIC_DEPT_TERMS 的异构同义词；未配置词表时退化为通用名直接匹配。
    """
    if not generic:
        return False
    text = dept_text or ''
    terms = GENERIC_DEPT_TERMS.get(generic) or (generic,)
    return any(term and term in text for term in terms)


def resolve_dept_path(symptom: str, dept_name: str, dept_alias: str = '') -> str | None:
    """返回“症状→疾病类别→通用科室→本院科室”的完整图谱路径。

    若该症状无法经中间锚点映射到给定本院科室，返回 None。该路径用于
    推荐理由展示，以及多科室语义接近时的歧义消解。
    """
    category = SYMPTOM_TO_CATEGORY.get(symptom)
    generic = CATEGORY_TO_GENERIC.get(category) if category else None
    if not generic:
        return None
    dept_text = f'{dept_name or ""} {dept_alias or ""}'
    if not match_generic_dept(generic, dept_text):
        return None
    nodes = [symptom, category, generic, dept_name]
    deduped: list[str] = []
    for node in nodes:
        if node and (not deduped or deduped[-1] != node):
            deduped.append(node)
    return ' → '.join(deduped)
