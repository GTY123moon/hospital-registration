"""
AI 风险分级服务（core）。

接入说明：
- 远程：走 core.ai_provider 的通用 OpenAI 兼容接口（火山方舟 / 硅基流动 /
  阿里百炼等均可）；API Key 与模型走环境变量或不进 Git 的 local_settings.py。
  未配置 Key / 模型，或接口超时、报错时，自动降级到本地关键词规则，保证课设离线可跑。
- AI 仅做预约前风险分级与病情摘要，不替代医生诊断；结果在 pre_assessment 表留痕，
  由医生复核。
"""

import json
import re

from core.ai_provider import chat_completion, provider_label

# 高危关键词：命中任一即判高危，用于本地降级规则与远程结果兜底对照
HIGH_RISK_KEYWORDS = [
    '胸痛', '胸闷', '呼吸困难', '喘憋', '咯血', '呕血', '黑便', '大出血',
    '意识模糊', '昏迷', '意识障碍', '抽搐', '休克', '紫绀', '半身不遂',
    '言语不清', '剧烈腹痛', '高热不退', '过敏性休克', '喉头水肿',
]


def _local_assess(symptom: str) -> dict:
    """本地关键词规则分级（无外部依赖，离线可用）。"""
    hits = [kw for kw in HIGH_RISK_KEYWORDS if kw in symptom]
    risk_level = '高危' if hits else '中低危'
    summary = symptom[:200] if symptom else '患者未填写病情描述'
    return {
        'risk_level': risk_level,
        'ai_summary': summary,
        'matched_keyword': '、'.join(hits) if hits else None,
    }


def _parse_model_json(content: str) -> dict | None:
    """从模型返回文本中提取首个 JSON 对象，容错代码块包裹。"""
    if not content:
        return None
    match = re.search(r'\{.*\}', content, re.S)
    if not match:
        return None
    try:
        return json.loads(match.group(0))
    except json.JSONDecodeError:
        return None


def _normalize_level(value) -> str | None:
    """把模型返回的近义分级归一化到枚举：高危 / 中低危。"""
    if not value:
        return None
    v = str(value).strip()
    if v in ('高危', '中低危'):
        return v
    if any(k in v for k in ('高危', '高风险', '急症', '紧急', '危重')):
        return '高危'
    if any(k in v for k in ('中低危', '中危', '低危', '中风险', '低风险', '普通')):
        return '中低危'
    return None


def _remote_assess(symptom: str, timeout: int = 18) -> dict | None:
    """调用远程大模型；未配置凭据或失败时返回 None。"""
    system_prompt = (
        '你是在线问诊平台的预问诊辅助助手，只做风险分级和病情摘要，不做疾病诊断。'
        '根据患者描述，仅输出 JSON：risk_level（高危/中低危）、'
        'ai_summary（100 字以内病情摘要）、matched_keyword（命中的高危关键词，无则空字符串）。'
    )
    content = chat_completion(
        messages=[
            {'role': 'system', 'content': system_prompt},
            {'role': 'user', 'content': symptom},
        ],
        temperature=0.2, timeout=timeout)
    parsed = _parse_model_json(content)
    if not parsed:
        return None

    risk_level = _normalize_level(parsed.get('risk_level'))
    if not risk_level:
        # 远程结果与枚举不一致时回退本地规则
        return None
    raw_keyword = parsed.get('matched_keyword') or None
    if raw_keyword:
        raw_keyword = str(raw_keyword).replace(',', '、').replace('，', '、').strip('、 ')
        raw_keyword = raw_keyword or None
    return {
        'risk_level': risk_level,
        'ai_summary': (parsed.get('ai_summary') or symptom)[:200],
        'matched_keyword': raw_keyword,
    }


def assess_risk(symptom: str) -> dict:
    """统一入口：优先远程大模型，失败降级本地规则。

    返回：risk_level / ai_summary / matched_keyword / source（远程平台名 或 本地规则降级）
    """
    symptom = (symptom or '').strip()
    remote = _remote_assess(symptom)

    if remote:
        return {**remote, 'source': provider_label()}
    return {**_local_assess(symptom), 'source': '本地规则降级'}


# ---------------------------------------------------------------------
# 多轮引导式问诊：AI 按维度逐轮追问，信息足够或达到上限后收尾
# ---------------------------------------------------------------------

# 兜底追问维度：(主题, 识别关键词, 问题)。远程模型不可用时按此清单推进。
GUIDE_TOPICS = [
    ('主诉部位', ['哪里', '部位', '位置', '哪个', '哪儿', '头', '胸', '腹', '胃', '肚子',
                '腰', '背', '肩', '颈', '腿', '膝', '喉', '咽', '鼻', '牙', '皮肤'],
     '您好，我是 AI 预问诊助手。请先描述一下本次最主要的不适，具体在什么位置？'),
    ('时长起病', ['多久', '几天', '小时', '持续', '起病', '时间', '开始', '昨天', '今天', '反复'],
     '这种情况持续多久了？是突然出现，还是时好时坏、反复发作？'),
    ('性质伴随', ['钝痛', '刺痛', '胀痛', '绞痛', '灼痛', '怎么个', '感觉', '疼', '痛', '麻',
                '胀', '酸', '痒', '晕', '咳', '喘', '痰', '恶心', '呕吐', '腹泻', '发热', '发烧'],
     '不适是什么性质（如胀痛、刺痛、灼痛）？有没有恶心、发热、咳嗽等伴随表现？'),
    ('诱因外伤', ['吃', '饮食', '诱因', '劳累', '食物', '饮酒', '喝酒', '受凉', '运动', '熬夜',
                '外伤', '磕碰', '摔', '扭'],
     '发病前后有没有特殊饮食、受凉、劳累、熬夜，或磕碰、剧烈运动等诱因？'),
    ('过敏史', ['过敏', '青霉素', '头孢', '海鲜', '花粉', '药物', '皮疹'],
     '您有已知的药物或食物过敏史吗？没有可以直接回复“无”。'),
    ('既往史', ['既往', '病史', '慢性病', '高血压', '糖尿病', '心脏病', '胃炎', '手术',
              '长期用药', '吃药', '作息'],
     '既往有没有慢性病、手术史或长期用药？近期作息怎么样？没有可以回复“无”。'),
]

# 最多追问轮数（按患者发言计），达到后强制收尾，避免无限追问
MAX_GUIDE_ROUNDS = len(GUIDE_TOPICS)

# 收尾提示：后端判定信息已足够时返回给前端的固定话术
GUIDE_FINISH_TEXT = ('病史信息已基本收集完整。请点击下方「生成预问诊报告」，'
                     '我会把我们的对话整理成结构化病史，供接诊医生参考。')


def guide_history_text(qa: list[dict]) -> str:
    """把问答历史拼成可读文本；qa=[{'role':'患者'/'AI','text':...}, ...]。"""
    lines = []
    for item in qa:
        role = '患者' if item.get('role') == '患者' else 'AI'
        lines.append(f"{role}：{item.get('text', '')}")
    return '\n'.join(lines)


def _as_bool(value) -> bool:
    """把模型返回的布尔值归一化；字符串 "false"/"0" 不能被当成 True。"""
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    if isinstance(value, (int, float)):
        return value != 0
    return str(value).strip().lower() in ('true', '1', 'yes', 'y', '是')


def _local_guide_next(qa: list[dict]) -> dict:
    """本地兜底：按维度清单顺序推进，跳过患者已答、AI 已问过的维度。"""
    patient_text = ' '.join(i.get('text', '') for i in qa if i.get('role') == '患者')
    ai_text = ' '.join(i.get('text', '') for i in qa if i.get('role') == 'AI')
    for _topic, keywords, question in GUIDE_TOPICS:
        if any(k in patient_text for k in keywords):
            continue  # 该维度患者回答中已出现相关信息
        if question in ai_text:
            continue  # 该题已经问过，不重复追问
        return {'question': question, 'done': False, 'source': '本地清单兜底'}
    return {'question': '', 'done': True, 'source': '本地清单兜底'}


def _remote_guide_next(qa: list[dict], timeout: int = 10) -> dict | None:
    """远程模型结合完整问答历史决定下一问；失败或返回异常时返回 None。"""
    system_prompt = (
        '你是门诊预问诊助手，通过多轮对话逐步收集病史，只做信息采集，不做诊断、不开药。'
        '需要关注的维度：不适部位、持续时间与起病、性质与伴随症状、诱因/饮食/外伤、'
        '过敏史、既往史与长期用药。先通读问答历史，患者已经回答清楚的维度不要重复追问，'
        '每轮只针对仍缺失的最关键一项，用一句口语化中文提问。'
        '仅输出 JSON：{"question": "下一个问题", "done": true或false, '
        '"missing": ["仍缺失维度"]}。信息已足够或患者明确表示没有更多补充时，'
        '令 done=true 且 question 留空。'
    )
    content = chat_completion(
        messages=[
            {'role': 'system', 'content': system_prompt},
            {'role': 'user', 'content': guide_history_text(qa) or '（尚无回答）'},
        ],
        temperature=0.3, timeout=timeout)
    parsed = _parse_model_json(content)
    if not parsed:
        return None
    done = _as_bool(parsed.get('done'))
    question = str(parsed.get('question') or '').strip()
    if not done and not question:
        return None
    return {'question': question, 'done': done, 'source': provider_label()}


def next_guide_question(qa: list[dict]) -> dict:
    """逐轮下一问统一入口：远程动态追问优先，失败降级本地维度清单。

    返回 question / done / source。
    """
    remote = _remote_guide_next(qa)
    if remote:
        return remote
    return _local_guide_next(qa)
