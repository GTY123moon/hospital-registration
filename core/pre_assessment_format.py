"""预问诊结构化报告的展示与医生意见口径（core）。

- ``structured_report`` 是 AI 服务落库的 JSON 文本，形如
  ``{"raw": {...}, "structured": {...}, "summary": ..., "source": ..., "generated_at": ...}``。
  业务页面只允许展示解析后的可读字段，不能把整段 JSON / raw / source 等技术字段直接渲染。
- 医生端已取消“采纳 / 修正 / 否决”复核动作，新口径以 ``review_comment`` 是否有内容
  作为“是否已填写接诊意见”的依据；``review_result`` 仅作为历史数据保留，
  新保存不再写入该字段，也不伪造“已采纳”。
"""

import json

from django.utils.dateparse import parse_datetime


def parse_report_json(raw):
    """安全解析 structured_report；非 JSON / 空值返回空 dict。"""
    if not raw:
        return {}
    if isinstance(raw, dict):
        return raw
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _text(value):
    if value is None:
        return ''
    text = str(value).strip()
    if text in ('None', 'null'):
        return ''
    return text


def _fmt_generated_at(value):
    """把 ISO 时间转成 ``YYYY-MM-DD HH:MM``；无法解析时返回空串。"""
    if not value:
        return ''
    dt = parse_datetime(str(value))
    if dt is None:
        return ''
    if timezone_is_aware(dt):
        from django.utils import timezone
        dt = timezone.localtime(dt)
    return dt.strftime('%Y-%m-%d %H:%M')


def timezone_is_aware(dt):
    try:
        from django.utils.timezone import is_aware
        return is_aware(dt)
    except Exception:
        return getattr(dt, 'tzinfo', None) is not None


def display_pre_assessment(pre):
    """汇总模板可直接展示的预问诊字段。

    原始陈述优先取 JSON 里的 ``raw``（患者原话），缺省回退到已落库的标准列；
    结构化字段取 ``structured``，缺省同样回退到标准列。
    返回值不含 raw JSON 字符串本身。
    """
    if pre is None:
        return {}

    data = parse_report_json(getattr(pre, 'structured_report', None))
    raw = data.get('raw') if isinstance(data.get('raw'), dict) else {}
    structured = data.get('structured') if isinstance(data.get('structured'), dict) else {}

    def pick(key, source):
        return _text(source.get(key))

    def field(key):
        # 患者原话 → 结构化结果 → 落库标准列
        return (pick(key, raw) or pick(key, structured)
                or _text(getattr(pre, key, None)))

    summary = (_text(data.get('summary')) or _text(getattr(pre, 'ai_summary', None)))
    risk = _text(data.get('risk_level')) or _text(getattr(pre, 'risk_level', None))
    dept = (_text(data.get('matched_dept')) or _text(getattr(pre, 'matched_dept', None)))
    source = _text(data.get('source'))
    generated_at = _fmt_generated_at(data.get('generated_at'))

    source_line = ''
    if source and generated_at:
        source_line = f'由 AI 服务（{source}）生成于 {generated_at}'
    elif source:
        source_line = f'由 AI 服务（{source}）生成'
    elif generated_at:
        source_line = f'AI 报告生成于 {generated_at}'

    return {
        'chief': field('chief_complaint'),
        'present': field('present_illness'),
        'allergy': field('allergy_history'),
        'past': field('past_history'),
        'summary': summary,
        'risk': risk,
        'dept': dept,
        'source_line': source_line,
    }


def has_doctor_comment(pre) -> bool:
    """医生是否已填写接诊意见（新口径：只看 review_comment 文本）。"""
    if pre is None:
        return False
    return bool(_text(getattr(pre, 'review_comment', None)))


def doctor_has_legacy_result(pre) -> bool:
    """是否存在旧版复核结论（仅用于历史兼容与患者报告锁定）。"""
    if pre is None:
        return False
    return bool(_text(getattr(pre, 'review_result', None)))


def doctor_has_acted(pre) -> bool:
    """医生是否已产生过接诊动作：新意见或旧复核记录（用于禁止患者覆盖报告）。"""
    return has_doctor_comment(pre) or doctor_has_legacy_result(pre)
