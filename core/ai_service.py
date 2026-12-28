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
