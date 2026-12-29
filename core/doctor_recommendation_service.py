"""医生—时段智能推荐服务（core，实验第 8 项）。

在第 7 项科室推荐的基础上，以 **号源时段（ScheduleSlot）** 为推荐单元，
从真实数据库召回「未来可约、未停诊、医生/科室有效、仍有剩余名额」的排班，
结合医生擅长方向语义匹配、号源充裕度、历史履约情况融合排序，按医生聚合后输出最多 3 位
医生（每位给出综合分最高的主时段及少量其他可约时段），可直接跳转预约。

融合评分（初始方案，权重待评测样本验证，不宣称最优）：

    S = 0.65·M + 0.25·Q + 0.10·H

- ``M``：主诉与医生擅长方向的语义匹配（多语言 MPNet → MiniLM → 关键词降级链）；
- ``Q``：号源充裕度 = remaining_quota / total_quota；
- ``H``：历史履约率 = (已就诊 + 1) / (已就诊 + 爽约 + 2)，与爽约率 R 互补，
  不重复加权；无历史样本时取中性 0.5 并标注「历史样本不足」。

边界：
- 推荐本身**只做排序展示，不生成预约、不扣减号源**；真正下单仍走
  ``create_appointment`` 重新校验并发与名额。
- 已取消、未来预约不计入爽约；历史履约率只反映预约履约，不代表医疗水平。
- 缺少科室推荐证据、风险触发高危或主诉无关时，不强行输出医生推荐。
- 不把主诉或患者敏感资料写入调试日志；不调用远程大模型。
"""

from pathlib import Path

import numpy as np
from django.utils import timezone

from core import medical_kg
from core.models import (
    SysUser, Department, Doctor, ScheduleSlot, Appointment,
)
from core.recommendation_service import recommend as recommend_dept
from core.recommendation_service import _load_encoder as load_minilm
from core.recommendation_service import MODEL_NAME as MINILM_NAME

# 医生擅长方向语义模型：多语言 MPNet（768 维），本地缓存目录
DOCTOR_MODEL_NAME = 'sentence-transformers/paraphrase-multilingual-mpnet-base-v2'
_DOCTOR_LOCAL_DIR = Path(__file__).resolve().parent.parent / 'local_models' / 'doctor_encoder'

# 融合初始权重
WEIGHT_M = 0.65   # 擅长方向语义匹配
WEIGHT_Q = 0.25   # 号源充裕度
WEIGHT_H = 0.10   # 历史履约

# 无关键词/图谱证据时，语义相似度达到该门槛才视为强证据，避免无关医生被兜底排上
SEMANTIC_STRONG_THRESHOLD = 0.5

# 历史终态：仅已就诊、爽约计入履约统计；已取消/预约/已取号不计入
DONE_STATUS = '已就诊'
NOSHOW_STATUS = '爽约'

# 懒加载编码器与失败标记
_mpnet_encoder = None
_mpnet_failed = False
# 医生擅长方向向量缓存：{doctor_id: np.ndarray}
_doctor_vectors: dict[int, np.ndarray] = {}
# 已选定的编码器来源标签
_encoder_source: str | None = None


# ---------------------------------------------------------------------------
# 模型懒加载与降级链
# ---------------------------------------------------------------------------

def _load_mpnet():
    """懒加载本地 MPNet；失败标记降级，不抛异常打断主流程。"""
    global _mpnet_encoder, _mpnet_failed
    if _mpnet_encoder is not None or _mpnet_failed:
        return _mpnet_encoder
    try:
        from sentence_transformers import SentenceTransformer
        if _DOCTOR_LOCAL_DIR.exists():
            _mpnet_encoder = SentenceTransformer(str(_DOCTOR_LOCAL_DIR))
        else:
            _mpnet_encoder = SentenceTransformer(DOCTOR_MODEL_NAME)
            _DOCTOR_LOCAL_DIR.mkdir(parents=True, exist_ok=True)
            _mpnet_encoder.save(str(_DOCTOR_LOCAL_DIR))
    except Exception:
        _mpnet_encoder = None
        _mpnet_failed = True
    return _mpnet_encoder


def _resolve_encoder():
    """按 MPNet → MiniLM → 关键词顺序选定可用编码器。

    :return: (encoder 或 None, source_label)；encoder 为 None 表示退到关键词通道。
    """
    global _encoder_source
    mpnet = _load_mpnet()
    if mpnet is not None:
        _encoder_source = DOCTOR_MODEL_NAME
        return mpnet, _encoder_source

    # MPNet 失败：复用第 7 项已加载的 MiniLM 编码器
    minilm = load_minilm()
    if minilm is not None:
        _encoder_source = MINILM_NAME
        return minilm, _encoder_source

    _encoder_source = '关键词规则降级'
    return None, _encoder_source


def _cosine(a: np.ndarray, b: np.ndarray) -> float:
    na, nb = np.linalg.norm(a), np.linalg.norm(b)
    if na == 0 or nb == 0:
        return 0.0
    return float(np.dot(a, b) / (na * nb))


# ---------------------------------------------------------------------------
# 候选数据准备（可注入，便于离线测试）
# ---------------------------------------------------------------------------

def _default_slots():
    """默认从库中召回未来可约号源（未做医生/科室有效性的二次过滤，见过滤步骤）。"""
    today = timezone.localdate()
    return list(
        ScheduleSlot.objects.filter(
            work_date__gt=today,
            status=1,
            remaining_quota__gt=0,
        ).select_related('doctor', 'dept')
    )


def _default_attendance(doctor_ids: list[int]) -> dict[int, dict[str, int]]:
    """默认按医生聚合历史终态履约记录。"""
    stats: dict[int, dict[str, int]] = {
        did: {'done': 0, 'noshow': 0} for did in doctor_ids
    }
    if not doctor_ids:
        return stats
    rows = Appointment.objects.filter(
        doctor_id__in=doctor_ids,
        status__in=[DONE_STATUS, NOSHOW_STATUS],
    ).values_list('doctor_id', 'status')
    for did, status in rows:
        if status == DONE_STATUS:
            stats[did]['done'] += 1
        elif status == NOSHOW_STATUS:
            stats[did]['noshow'] += 1
    return stats


def _default_occupied_slot_ids(patient_id):
    """当前患者尚未取消预约占用的号源（不可再次推荐）。"""
    if not patient_id:
        return set()
    return set(
        Appointment.objects.filter(
            patient_id=patient_id
        ).exclude(status='已取消').values_list('slot_id', flat=True)
    )


def _attendance_score(done: int, noshow: int) -> dict:
    """计算履约率 H 与爽约率 R；无历史样本时中性 0.5。"""
    total = done + noshow
    if total == 0:
        return {'h': 0.5, 'r': 0.5, 'neutral': True, 'total': 0}
    h = (done + 1) / (total + 2)
    r = (noshow + 1) / (total + 2)
    return {'h': round(h, 4), 'r': round(r, 4), 'neutral': False, 'total': total}


# ---------------------------------------------------------------------------
# 主入口
# ---------------------------------------------------------------------------

def recommend_doctors(text: str, patient_id=None, dept_id=None,
                      slots=None, attendance=None, occupied_slot_ids=None,
                      active_doctor_ids=None, active_dept_ids=None,
                      top_n: int = 3, allow_today: bool = False) -> dict:
    """返回 Top-N 医生—时段推荐结果。

    :param text: 患者主诉症状描述
    :param patient_id: 当前患者 ID（用于排除本人已占用号源）
    :param dept_id: 指定的推荐科室；缺省取科室推荐 Top-N 科室
    :param slots: 可注入号源列表（测试用），默认查库
    :param attendance: 可注入 {doctor_id: {'done','noshow'}}（测试用）
    :param occupied_slot_ids: 可注入本人占用号源集合（测试用）
    :param active_doctor_ids: 可注入有效医生账号 ID 集合（测试用），默认查库
    :param active_dept_ids: 可注入有效科室 ID 集合（测试用），默认查库
    :param top_n: 最多返回条数
    :param allow_today: 仅供患者端“当日挂号”使用，True 时把当天号源也纳入候选
    """
    text = (text or '').strip()

    # 1. 先走第 7 项科室推荐：确定候选科室范围与风险提示
    dept_result = recommend_dept(text) if text else {'results': [], 'risk': None,
                                                     'symptoms': []}
    risk = dept_result.get('risk') or {'level': '中低危', 'matched': None, 'notice': ''}
    symptoms = dept_result.get('symptoms', [])

    if risk['level'] == '高危':
        return _empty(risk, symptoms,
                      '描述中出现需紧急关注的表现，建议优先线下就诊或急诊，暂不推荐线上号源。')

    recommended_dept_ids = {r['dept_id'] for r in dept_result['results']}
    if dept_id is not None:
        # 指定科室：仅当它本身有效且落在推荐科室范围内才纳入
        if dept_id in recommended_dept_ids:
            candidate_dept_ids = {dept_id}
        else:
            candidate_dept_ids = recommended_dept_ids
    else:
        candidate_dept_ids = recommended_dept_ids

    if not text or not candidate_dept_ids:
        return _empty(risk, symptoms, '没有足够匹配的科室证据，请补充更具体的症状描述或选择线下就诊。')

    # 2. 召回并过滤号源候选
    slots = slots if slots is not None else _default_slots()
    occupied = occupied_slot_ids if occupied_slot_ids is not None else _default_occupied_slot_ids(patient_id)

    # 有效医生账号 / 科室账号集合（可注入，默认查库）
    if active_doctor_ids is None:
        active_doctor_ids = set(
            SysUser.objects.filter(role_type=2, status=1).values_list('user_id', flat=True)
        )
    if active_dept_ids is None:
        active_dept_ids = set(
            Department.objects.filter(status=1).values_list('dept_id', flat=True)
        )

    candidates = []
    doctor_ids = set()
    today = timezone.localdate()
    for slot in slots:
        if slot.slot_id in occupied:
            continue
        if slot.work_date < today or (slot.work_date == today and not allow_today):
            continue
        if slot.status != 1:
            continue
        if slot.dept_id not in candidate_dept_ids:
            continue
        if slot.dept_id not in active_dept_ids:
            continue
        if slot.doctor_id not in active_doctor_ids:
            continue
        if slot.doctor.dept_id != slot.dept_id:
            continue
        if slot.remaining_quota <= 0:
            continue
        doctor_ids.add(slot.doctor_id)
        candidates.append(slot)

    if attendance is None:
        attendance = _default_attendance(list(doctor_ids))

    # 3. 编码器降级链
    encoder, source_label = _resolve_encoder()
    semantic_ok = encoder is not None
    query_vector = None
    if semantic_ok and text:
        query_vector = np.asarray(encoder.encode(text), dtype=float)

    # 4. 逐条评分
    results = []
    for slot in candidates:
        doctor = slot.doctor
        dept = slot.dept
        info_insufficient = not (doctor.skill or '').strip()
        # 医生擅长方向关键词命中只在本人 skill 内匹配；科室相关性已由科室推荐保证
        skill_text = doctor.skill or ''
        hits = [s for s in symptoms if s in skill_text]
        k_score = len(hits) / len(symptoms) if symptoms else 0.0

        # 语义匹配分
        v_score = None
        if semantic_ok:
            if query_vector is None:
                v_score = 0.0
            else:
                if doctor.doctor_id not in _doctor_vectors:
                    doctor_text = '，'.join(p for p in [doctor.skill or '', dept.dept_name] if p)
                    _doctor_vectors[doctor.doctor_id] = np.asarray(
                        encoder.encode(doctor_text), dtype=float)
                v_score = max(0.0, _cosine(query_vector, _doctor_vectors[doctor.doctor_id]))

        # 证据门槛：无关键词/图谱证据时，纯语义弱相关医生不保留
        if k_score == 0 and (v_score is None or v_score < SEMANTIC_STRONG_THRESHOLD):
            continue

        # 擅长方向匹配分 M
        if semantic_ok:
            m_score = v_score
        else:
            m_score = k_score
        # 资料不足的医生不赋虚假高分
        if info_insufficient:
            m_score = 0.0

        # 充裕度 Q
        q_score = slot.remaining_quota / slot.total_quota if slot.total_quota > 0 else 0.0

        # 履约 H / R
        att = attendance.get(doctor.doctor_id, {'done': 0, 'noshow': 0})
        att_score = _attendance_score(att.get('done', 0), att.get('noshow', 0))

        score = WEIGHT_M * m_score + WEIGHT_Q * q_score + WEIGHT_H * att_score['h']

        results.append({
            'slot_id': slot.slot_id,
            'doctor_id': doctor.doctor_id,
            'doctor_name': getattr(doctor, 'name', None) or _doctor_name(doctor.doctor_id),
            'title': doctor.title or '医师',
            'skill': doctor.skill or '',
            'dept_id': dept.dept_id,
            'dept_name': dept.dept_name,
            'work_date': slot.work_date,
            'period': slot.period,
            'reg_type': slot.reg_type,
            'remaining_quota': slot.remaining_quota,
            'total_quota': slot.total_quota,
            'fee': slot.fee,
            'score': round(score, 4),
            'm_score': round(m_score, 4),
            'q_score': round(q_score, 4),
            'h_score': att_score['h'],
            'r_score': att_score['r'],
            'attendance_neutral': att_score['neutral'],
            'history_total': att_score['total'],
            'info_insufficient': info_insufficient,
            'matched_keywords': hits,
            'model_label': source_label,
            'reason': _build_reason(hits, q_score, att_score, info_insufficient),
        })

    # 5. 稳定排序：综合分降序，同分按日期、时段、slot_id
    period_order = {'上午': 0, '下午': 1}
    results.sort(key=lambda x: (
        -x['score'], x['work_date'], period_order.get(x['period'], 9), x['slot_id']
    ))

    # 6. 按医生聚合：同一医生的多个可约时段合并为一张医生卡，
    #    主时段取综合分最高（同分取日期更早）者，其余近期时段挂到 other_slots，
    #    避免 Top-N 被同一位医生的不同号源重复刷屏。
    grouped: list[dict] = []
    doctor_pos: dict[int, int] = {}
    for item in results:
        did = item['doctor_id']
        if did not in doctor_pos:
            item['other_slots'] = []
            doctor_pos[did] = len(grouped)
            grouped.append(item)
            continue
        main = grouped[doctor_pos[did]]
        if len(main['other_slots']) < 2:
            main['other_slots'].append({
                'slot_id': item['slot_id'],
                'work_date': item['work_date'],
                'period': item['period'],
                'reg_type': item['reg_type'],
                'remaining_quota': item['remaining_quota'],
                'total_quota': item['total_quota'],
                'fee': item['fee'],
            })

    results = grouped[:top_n]

    return {
        'results': results,
        'symptoms': symptoms,
        'risk': risk,
        'semantic_available': semantic_ok,
        'model_label': source_label,
        'degraded': not semantic_ok,
        'dept_results': dept_result['results'],
        'empty_reason': None if results else '当前没有匹配且仍有剩余名额的可预约号源，可更换症状描述或选择线下就诊。',
    }


def _doctor_name(doctor_id):
    """按账号 ID 取姓名；账号缺失返回待分配。"""
    user = SysUser.objects.filter(user_id=doctor_id).first()
    return user.name if user else '待分配'


def _build_reason(hits, q_score, att, info_insufficient) -> str:
    parts = []
    if hits:
        parts.append('擅长方向与「' + '、'.join(hits) + '」相关')
    if q_score >= 0.8:
        parts.append('号源充裕')
    elif q_score >= 0.4:
        parts.append('号源尚可')
    else:
        parts.append('剩余名额较少')
    if att['neutral']:
        parts.append('历史样本不足，履约/爽约分取中性值')
    else:
        parts.append(
            f"历史终态记录 {att['total']} 条，履约率 {att['h']:.0%}、"
            f"爽约率 {att['r']:.0%}")
    if info_insufficient:
        parts.append('医生擅长方向资料待补充')
    return '；'.join(p for p in parts if p)


def _empty(risk, symptoms, reason: str) -> dict:
    return {
        'results': [],
        'symptoms': symptoms,
        'risk': risk,
        'semantic_available': False,
        'model_label': None,
        'degraded': True,
        'dept_results': [],
        'empty_reason': reason,
    }
