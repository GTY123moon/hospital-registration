"""AI 预问诊与结构化病史采集服务（core，实验第 10 项）。

职责边界：
- 采集主诉、现病史、过敏史、既往史，生成结构化病史报告与简洁摘要，写入
  ``pre_assessment`` 表，并关联对应预约单；
- 复用 ``core.ai_provider`` 通用 OpenAI 兼容接入层，不重复建设 API 接入；
- 远程不可用、未配置凭据或返回异常 JSON 时，降级为本地结构化整理，并在结果中标注
  实际生成来源；
- 只规整患者原始陈述，**不编造病史、诊断、检查结果或治疗建议**；患者未提供的项
  统一标记「未提供」，不以 AI 结果覆盖患者原始陈述；
- 报告只关联本人有效预约；医生复核后患者不可覆盖复核结果；预问诊不生成预约、
  不扣减号源；操作日志不记录主诉、病史等敏感文本。

风险等级复用第 7 项分级规则（高危 / 中低危），仅作辅助警示，不替代医生评估；
未命中警示关键词不代表没有医疗风险。
"""

import json
import re

from django.db import transaction
from django.utils import timezone

from core.ai_provider import chat_completion, provider_label, is_configured
from core.ai_service import assess_risk, guide_history_text
from core.recommendation_service import recommend as recommend_dept
from core.models import SysUser, Appointment, PreAssessment
from core.log_service import write_log
from core.pre_assessment_format import doctor_has_acted


# 旧版医生复核枚举（仅对应历史数据与建表 CHECK 约束）。
# 新流程不再写入这些值：医生接诊意见保存在 review_comment，review_result 新记录保持 NULL。
REVIEW_ACCEPTED = '已采纳'
REVIEW_FIXED = '已修正'
REVIEW_REJECTED = '已否决'
REVIEW_STATES = {REVIEW_ACCEPTED, REVIEW_FIXED, REVIEW_REJECTED}

# 允许患者新增 / 更新预问诊的预约状态
EDITABLE_STATUS = {'预约', '已取号'}
# 终态预约：历史报告保留查看，但不可新增或覆盖
CLOSED_STATUS = {'已取消', '已就诊', '爽约'}

# 采集字段 -> 中文标签
FIELD_LABELS = {
    'chief_complaint': '主诉',
    'present_illness': '现病史',
    'allergy_history': '过敏史',
    'past_history': '既往史',
}

MISSING = '未提供'


class PreAssessmentError(Exception):
    """预问诊业务异常。"""
    pass


# ---------------------------------------------------------------------------
# 采集信息规整
# ---------------------------------------------------------------------------

def _clean(value) -> str:
    return str(value or '').strip()


def normalize_records(raw: dict) -> dict:
    """按白名单提取采集字段并去空白；只取患者填写的原始陈述。"""
    raw = raw or {}
    return {key: _clean(raw.get(key)) for key in FIELD_LABELS}


def _display(value: str) -> str:
    return value if value else MISSING


# ---------------------------------------------------------------------------
# 模型返回解析与本地整理
# ---------------------------------------------------------------------------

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


def _summarize_local(records: dict) -> str:
    """本地摘要：仅拼接患者原话，不推断病情。"""
    parts = [f'{FIELD_LABELS[k]}：{_display(v)}' for k, v in records.items() if v]
    return '；'.join(parts) if parts else '患者未填写病史信息'


def _local_structured(records: dict) -> dict:
    """本地结构化整理：只规整原始陈述，不补充未提及的信息。"""
    return {'records': dict(records), 'ai_summary': _summarize_local(records)}


def _remote_structured(records: dict, timeout: int = 18) -> dict | None:
    """调用远程大模型整理结构化病史；未配置凭据、失败或结果异常时返回 None。

    仅要求模型归纳 / 规整患者已陈述内容，不允许补造病史、诊断、检查与治疗建议；
    模型缺失或留空的字段一律回填患者原始陈述，不采用其补造内容。
    """
    if not is_configured():
        return None

    system_prompt = (
        '你是门诊预问诊辅助助手，只对患者已陈述的病史做结构化整理，不做疾病诊断，'
        '不补充患者未提及的病史、检查结果或用药、治疗建议。'
        '根据患者填写内容，仅输出 JSON：chief_complaint（主诉）、present_illness'
        '（现病史：持续时间与伴随情况）、allergy_history（过敏史）、past_history（既往史）、'
        'ai_summary（100 字以内病史摘要）；患者未提及的字段填“未提供”，不得编造。'
    )
    user_lines = [f'{FIELD_LABELS[k]}：{_display(v)}' for k, v in records.items()]
    content = chat_completion(
        messages=[
            {'role': 'system', 'content': system_prompt},
            {'role': 'user', 'content': '\n'.join(user_lines)},
        ],
        temperature=0.2, timeout=timeout)

    parsed = _parse_model_json(content)
    if not parsed:
        return None

    out = {}
    for key in FIELD_LABELS:
        value = _clean(parsed.get(key))
        # 模型留空 / 缺失时回填原始陈述，避免把空缺当成模型结论
        out[key] = value if value else records.get(key, '')
    summary = _clean(parsed.get('ai_summary')) or _summarize_local(records)
    return {'records': out, 'ai_summary': summary}


# ---------------------------------------------------------------------------
# 报告生成（事务外，不占用数据库行锁）
# ---------------------------------------------------------------------------

def build_report(raw: dict) -> dict:
    """统一入口：远程优先，失败降级本地。返回待落库的报告内容。

    :return: dict
        ``fields`` 落库字段；``structured_report`` 结构化 JSON 字符串；
        ``source`` 实际生成来源；``risk_level`` 风险等级
    """
    records = normalize_records(raw)
    chief = records['chief_complaint']
    if not chief:
        raise PreAssessmentError('主诉不能为空，请描述本次就诊的主要症状')

    risk = assess_risk(chief)
    dept_result = recommend_dept(chief)
    matched_dept = None
    if dept_result.get('results'):
        matched_dept = dept_result['results'][0].get('dept_name')

    remote = _remote_structured(records)
    if remote:
        source = provider_label()
        generated = remote
    else:
        source = '本地规则降级'
        generated = _local_structured(records)

    g = generated['records']
    fields = {
        'chief_complaint': g['chief_complaint'] or MISSING,
        'present_illness': _display(g['present_illness']),
        'allergy_history': _display(g['allergy_history']),
        'past_history': _display(g['past_history']),
        'matched_dept': matched_dept,
        'risk_level': risk['risk_level'],
        'ai_summary': generated['ai_summary'],
    }
    structured = {
        'raw': records,
        'structured': g,
        'summary': generated['ai_summary'],
        'risk_level': risk['risk_level'],
        'matched_dept': matched_dept,
        'source': source,
        'generated_at': timezone.now().isoformat(),
    }
    return {
        'fields': fields,
        'structured_report': json.dumps(structured, ensure_ascii=False),
        'source': source,
        'risk_level': risk['risk_level'],
    }


# ---------------------------------------------------------------------------
# 预约 / 报告校验与入库
# ---------------------------------------------------------------------------

def _get_appointment(patient_id, appointment_id, lock=False) -> Appointment:
    qs = Appointment.objects.filter(
        appointment_id=appointment_id, patient_id=patient_id)
    if lock:
        qs = qs.select_for_update()
    appointment = qs.first()
    if not appointment:
        raise PreAssessmentError('预约记录不存在或无权操作')
    return appointment


def get_my_report(patient_id: int, appointment_id: int) -> PreAssessment | None:
    """查询本人预约的预问诊报告；无报告返回 None。权限：仅限本人。"""
    appointment = _get_appointment(patient_id, appointment_id)
    return PreAssessment.objects.filter(
        appointment_id=appointment.appointment_id).first()


def _assert_appointment_editable(appointment: Appointment) -> None:
    """校验预约是否允许新增 / 更新预问诊（事务内可重复调用）。"""
    if appointment.status in CLOSED_STATUS:
        raise PreAssessmentError('该预约已结束，不能新增或修改预问诊报告')
    if appointment.status not in EDITABLE_STATUS:
        raise PreAssessmentError('当前预约状态不支持填写预问诊')
    if appointment.visit_date <= timezone.localdate():
        raise PreAssessmentError('就诊当天或已过期的预约不能填写预问诊')


@transaction.atomic
def _persist(patient_id: int, appointment_id: int, built: dict) -> PreAssessment:
    """事务内重新校验并落库：重新锁定预约与报告，防止并发覆盖。"""
    appointment = Appointment.objects.select_for_update().filter(
        appointment_id=appointment_id, patient_id=patient_id).first()
    if not appointment:
        raise PreAssessmentError('预约记录不存在或无权操作')
    _assert_appointment_editable(appointment)

    report = PreAssessment.objects.select_for_update().filter(
        appointment_id=appointment.appointment_id).first()

    if report is not None:
        # 医生已保存接诊意见（或存在历史复核记录）：患者不可覆盖医生已看到的报告
        if doctor_has_acted(report):
            raise PreAssessmentError('医生已填写接诊意见，报告不能再覆盖')
        action = '修改预问诊'
        fields = built['fields']
        report.chief_complaint = fields['chief_complaint']
        report.present_illness = fields['present_illness']
        report.allergy_history = fields['allergy_history']
        report.past_history = fields['past_history']
        report.matched_dept = fields['matched_dept']
        report.risk_level = fields['risk_level']
        report.ai_summary = fields['ai_summary']
        report.structured_report = built['structured_report']
        report.save()
    else:
        action = '提交预问诊'
        fields = built['fields']
        report = PreAssessment.objects.create(
            appointment=appointment,
            chief_complaint=fields['chief_complaint'],
            present_illness=fields['present_illness'],
            allergy_history=fields['allergy_history'],
            past_history=fields['past_history'],
            matched_dept=fields['matched_dept'],
            risk_level=fields['risk_level'],
            ai_summary=fields['ai_summary'],
            structured_report=built['structured_report'],
            created_at=timezone.now(),
        )

    # 日志只记录动作与对象，不写主诉、病史等敏感文本
    write_log(
        patient_id, '患者', action,
        target_type='appointment', target_id=appointment.appointment_id)
    return report


def submit_or_update(patient_id: int, appointment_id: int, raw: dict) -> PreAssessment:
    """提交（或在未复核时更新）本人预约的预问诊报告。

    流程：先在事务外校验身份与预约可编辑、完成 AI 整理；再进入事务重新校验并落库，
    避免大模型网络请求长时间占用数据库行锁。
    """
    if not SysUser.objects.filter(
        user_id=patient_id, role_type=1, status=1).exists():
        raise PreAssessmentError('患者账号无效或已停用')

    appointment = _get_appointment(patient_id, appointment_id)
    _assert_appointment_editable(appointment)

    existing = PreAssessment.objects.filter(
        appointment_id=appointment.appointment_id).first()
    if existing and doctor_has_acted(existing):
        raise PreAssessmentError('医生已填写接诊意见，报告不能再覆盖')

    # 事务外完成 AI 结构化整理（含可能的远程调用）
    built = build_report(raw)

    # 事务内重新校验预约与复核状态，再写入 / 更新
    return _persist(patient_id, appointment_id, built)


# ---------------------------------------------------------------------------
# 多轮对话采集：从问答历史抽取四段病史
# ---------------------------------------------------------------------------

# 纯否定/无信息回答，作为主诉时视为无效
_EMPTY_ANSWERS = {'', '无', '没有', '没', '无不适', '没有不适', '暂无', '正常'}


def _classify_topic(ai_question: str) -> str:
    """根据上一条 AI 问题判断患者回答属于哪个病史字段。"""
    q = ai_question or ''
    if '过敏' in q:
        return 'allergy_history'
    if any(k in q for k in ('既往', '慢性病', '手术', '长期用药', '作息', '用药')):
        return 'past_history'
    if any(k in q for k in ('多久', '持续', '性质', '伴随', '诱因', '饮食',
                            '外伤', '起病', '反复发作', '表现')):
        return 'present_illness'
    return 'chief_complaint'


def _extract_records_local(qa: list[dict]) -> dict:
    """无模型时按“AI 问的维度”把患者回答归并到四段；只做归类，不编造内容。"""
    buckets = {key: [] for key in FIELD_LABELS}
    last_question = ''
    for item in qa:
        role = item.get('role')
        text = _clean(item.get('text'))
        if not text:
            continue
        if role == 'AI':
            last_question = text
            continue
        if role != '患者':
            continue
        field = _classify_topic(last_question)
        buckets[field].append(text)

    records = {}
    for key, parts in buckets.items():
        value = '；'.join(parts).strip('； ')
        records[key] = value

    # 主诉若只有“无/没有”，视为未提供有效主诉，交给上层报错提示补充
    chief = records['chief_complaint'].strip('。.!！?？ ')
    if chief in _EMPTY_ANSWERS:
        records['chief_complaint'] = ''
    return records


def _extract_records_remote(qa: list[dict], timeout: int = 18) -> dict | None:
    """让模型从完整对话中抽取四段病史；未配置或解析失败返回 None。"""
    if not is_configured():
        return None
    system_prompt = (
        '你是门诊预问诊信息抽取助手。下面是患者与预问诊助手的多轮对话，'
        '请只依据患者明确说过的内容，抽取为四个字段：'
        'chief_complaint（主诉：最主要的不适与部位）、'
        'present_illness（现病史：持续时间、性质、诱因、伴随表现）、'
        'allergy_history（过敏史）、past_history（既往史、慢性病、手术、长期用药）。'
        '患者未提及的字段填空字符串，不要推断、不要编造，不要输出诊断或用药建议。'
        '仅输出 JSON。'
    )
    content = chat_completion(
        messages=[
            {'role': 'system', 'content': system_prompt},
            {'role': 'user', 'content': guide_history_text(qa)},
        ],
        temperature=0.1, timeout=timeout)
    parsed = _parse_model_json(content)
    if not parsed:
        return None

    result = {}
    for key in FIELD_LABELS:
        value = _clean(parsed.get(key))
        result[key] = value
    # 四个字段全空通常意味着返回异常，交给本地兜底
    if not any(result.values()):
        return None
    return result


def extract_records_from_chat(qa: list[dict]) -> dict:
    """对话历史 -> 四段病史；远程优先，缺失字段用本地归类补齐。"""
    qa = qa if isinstance(qa, list) else []
    local = _extract_records_local(qa)
    remote = _extract_records_remote(qa)
    if not remote:
        return local
    # 模型漏抽的字段用本地归类兜底，避免把已有信息误标成“未提供”
    for key in FIELD_LABELS:
        if not remote.get(key) and local.get(key):
            remote[key] = local[key]
    return remote


def submit_chat(patient_id: int, appointment_id: int, qa: list[dict]) -> PreAssessment:
    """多轮对话结束后提交：抽取四段病史，再走原有校验、结构化与落库流程。"""
    has_answer = any(
        item.get('role') == '患者' and _clean(item.get('text'))
        and _clean(item.get('text')).strip('。.!！?？ ') not in _EMPTY_ANSWERS
        for item in (qa or [])
    )
    if not has_answer:
        raise PreAssessmentError('请先描述您的不适，再生成预问诊报告。')

    records = extract_records_from_chat(qa)
    return submit_or_update(patient_id, appointment_id, records)
