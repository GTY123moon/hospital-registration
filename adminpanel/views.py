"""管理员后台视图：首页概览、账号管理（三端账号开通与启停）与操作日志审计回溯。

账号口径：sys_user 是唯一账号来源，role_type 为 0 管理员、1 患者、2 医师；
医生、患者、管理员三张档案子表与 sys_user 共享主键。管理员按人员权限放权：
开通时指定角色与档案，停用即收回该账号的全部登录权限。
日志口径：所有账号写操作统一通过 core.log_service.write_log 落 operation_log，
日志只增不改，管理员只能开通、编辑与启停，不提供物理删除入口。
会话口径：独立槽位 session['staff_admin_id']（兼容旧共享 staff_id + role_type == 0）。
"""
from datetime import datetime, time, timedelta
from functools import wraps

from django.core.paginator import Paginator
from django.db import IntegrityError, connection, transaction
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_date

from core.log_service import write_log
from core.models import (
    Admin, Appointment, Department, Doctor, OperationLog, Patient, PreAssessment,
    ScheduleSlot, SysUser,
)

from .models import DeptAnchor, DeptRecommendation, SlotRecommendation, SymptomTerm

ROLE_ADMIN, ROLE_PATIENT, ROLE_DOCTOR = 0, 1, 2
ROLE_CN = {ROLE_ADMIN: '管理员', ROLE_PATIENT: '患者', ROLE_DOCTOR: '医师'}
ROLE_OPTIONS = [(ROLE_PATIENT, '患者'), (ROLE_DOCTOR, '医师'), (ROLE_ADMIN, '管理员')]
# 登录账号（sys_user.phone）按角色分段：1 患者、2 医师、4 管理员，均为 8 位数字
ROLE_PREFIX = {ROLE_ADMIN: '4', ROLE_PATIENT: '1', ROLE_DOCTOR: '2'}

# 操作人类型与日志表内既有取值一致（患者 / 医生 / 管理员）
OPERATOR_TYPES = ['患者', '医生', '管理员']
OPERATOR_CN = {'患者': '患者', '医生': '医师', '管理员': '管理员'}
TARGET_TYPES = ['sys_user', 'patient', 'doctor', 'appointment', 'slot', 'dept',
                'anchor', 'symptom', 'pre']
TARGET_CN = {
    'sys_user': '账号', 'patient': '患者档案', 'doctor': '医师档案',
    'appointment': '预约单', 'slot': '号源时段', 'dept': '科室',
    'anchor': '图谱锚点', 'symptom': '症状词', 'pre': '预问诊记录',
}

# 图谱关系类型与词类型：与建表脚本的取值约束一致
RELATION_TYPES = ['直接对应', '近义合并', '上级归属']
TERM_TYPES = ['症状', '疾病', '部位', '人群限定']

# 表单字段清单，用于回填与逐字段校验
FORM_KEYS = ['name', 'phone', 'password', 'gender', 'id_card', 'age', 'allergy',
             'address', 'medical_history', 'dept_id', 'title', 'skill',
             'is_expert', 'account']


# --------------------------------------------------------------------------
# 公共：登录态与上下文
# --------------------------------------------------------------------------
def _current_admin(request):
    """校验会话为管理员角色且档案存在；返回 (user, admin) 或 None。"""
    uid = request.session.get('staff_admin_id')
    if uid is None and request.session.get('role_type') == ROLE_ADMIN:
        uid = request.session.get('staff_id')
    if not isinstance(uid, int):
        return None
    admin = Admin.objects.filter(admin_id=uid).first()
    if not admin:
        return None
    user = SysUser.objects.filter(user_id=uid).first()
    return user, admin


def admin_required(view):
    """未登录或非管理员时跳回管理员登录页，并把当前管理员挂到 request 上。"""
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        staff = _current_admin(request)
        if not staff:
            return redirect(reverse('accounts:staff_login', args=['admin']))
        request.admin_user, request.admin_profile = staff
        return view(request, *args, **kwargs)
    return wrapper


def _common(request, active):
    """侧边栏高亮与顶部管理员信息。"""
    return {
        'active': active,
        'staff_name': request.admin_user.name if request.admin_user else '管理员',
        'staff_account': request.admin_profile.account,
        'staff_id': request.admin_profile.admin_id,
    }


def _names(user_ids):
    """批量取 sys_user 姓名，避免逐行查询。"""
    ids = [i for i in user_ids if i]
    if not ids:
        return {}
    return dict(SysUser.objects.filter(user_id__in=ids).values_list('user_id', 'name'))


def _fmt_show(dt):
    """展示用时间字符串。"""
    if not dt:
        return ''
    if timezone.is_aware(dt):
        dt = timezone.localtime(dt)
    return dt.strftime('%Y-%m-%d %H:%M')


def _day_range(day):
    """把某一天换成本机时区下的 [当天0点, 次日0点) 时间区间。"""
    start = timezone.make_aware(
        datetime.combine(day, time.min), timezone.get_current_timezone()
    )
    return start, start + timedelta(days=1)


def _department_options():
    return list(Department.objects.all().order_by('dept_id'))


def _paginate(request, queryset, size=20):
    """按 ?page= 分页，返回 (当前页对象, 去掉 page 之后的查询串)。"""
    paginator = Paginator(queryset, size)
    page = paginator.get_page(request.GET.get('page'))
    params = request.GET.copy()
    params.pop('page', None)
    return page, params.urlencode()


# --------------------------------------------------------------------------
# 首页概览
# --------------------------------------------------------------------------
@admin_required
def dashboard(request):
    today = timezone.localdate()
    day_start, day_end = _day_range(today)
    logs = list(OperationLog.objects.order_by('-log_id')[:8])
    log_names = _names({l.operator_id for l in logs})
    for l in logs:
        l.operator_name = log_names.get(l.operator_id, '账号#%s' % l.operator_id)
        l.time_text = _fmt_show(l.created_at)

    role_counts = dict(
        SysUser.objects.values_list('role_type').annotate(n=Count('user_id'))
    )

    ctx = _common(request, 'home')
    ctx.update({
        'doctor_total': Doctor.objects.count(),
        'patient_total': Patient.objects.count(),
        'dept_total': Department.objects.count(),
        'admin_total': Admin.objects.count(),
        'today_log': OperationLog.objects.filter(
            created_at__gte=day_start, created_at__lt=day_end).count(),
        'disabled_total': SysUser.objects.filter(status=0).count(),
        'patient_accounts': role_counts.get(ROLE_PATIENT, 0),
        'doctor_accounts': role_counts.get(ROLE_DOCTOR, 0),
        'admin_accounts': role_counts.get(ROLE_ADMIN, 0),
        'account_total': SysUser.objects.count(),
        'recent_logs': logs,
    })
    return render(request, 'adminpanel/dashboard.html', ctx)


# --------------------------------------------------------------------------
# 日志审计
# --------------------------------------------------------------------------
@admin_required
def log_list(request):
    operator_type = request.GET.get('operator_type', '').strip()
    target_type = request.GET.get('target_type', '').strip()
    action = request.GET.get('action', '').strip()
    sort = request.GET.get('sort', '').strip()
    date_raw = request.GET.get('date', '').strip()
    date_from_raw = request.GET.get('date_from', '').strip() or date_raw
    date_to_raw = request.GET.get('date_to', '').strip() or date_raw

    logs = OperationLog.objects.all().order_by('log_id' if sort == 'time_asc' else '-log_id')
    if operator_type in OPERATOR_TYPES:
        logs = logs.filter(operator_type=operator_type)
    if target_type in TARGET_TYPES:
        logs = logs.filter(target_type=target_type)
    if action:
        logs = logs.filter(action__icontains=action)

    date_from = parse_date(date_from_raw) if date_from_raw else None
    date_to = parse_date(date_to_raw) if date_to_raw else None
    if date_from:
        logs = logs.filter(created_at__gte=_day_range(date_from)[0])
    if date_to:
        logs = logs.filter(created_at__lt=_day_range(date_to)[1])

    total = logs.count()
    page, query = _paginate(request, logs, 30)
    rows = list(page.object_list)
    names = _names({l.operator_id for l in rows})
    for l in rows:
        l.operator_name = names.get(l.operator_id, '账号#%s（已删除）' % l.operator_id)
        l.operator_cn = OPERATOR_CN.get(l.operator_type, l.operator_type or '—')
        l.time_text = _fmt_show(l.created_at)
        l.target_cn = TARGET_CN.get(l.target_type, l.target_type or '—')

    ctx = _common(request, 'logs')
    ctx.update({
        'rows': rows,
        'page': page,
        'query': query,
        'total': total,
        'operator_type': operator_type,
        'target_type': target_type,
        'action': action,
        'sort': sort,
        'date_from': date_from_raw,
        'date_to': date_to_raw,
        'operator_types': [{'code': t, 'label': OPERATOR_CN[t]} for t in OPERATOR_TYPES],
        'target_options': [{'code': c, 'label': TARGET_CN[c]} for c in TARGET_TYPES],
    })
    return render(request, 'adminpanel/log_list.html', ctx)


def _target_detail(log):
    """按 target_type + target_id 还原被操作对象，用于日志回溯。"""
    if not log.target_type or not log.target_id:
        return []
    if log.target_type == 'sys_user':
        obj = SysUser.objects.filter(pk=log.target_id).first()
        if obj:
            return [('姓名', obj.name), ('登录账号', obj.phone),
                    ('角色', ROLE_CN.get(obj.role_type, obj.role_type)),
                    ('账号状态', '启用' if obj.status == 1 else '停用'),
                    ('最近登录', _fmt_show(obj.last_login) or '从未登录')]
    if log.target_type == 'doctor':
        obj = Doctor.objects.filter(pk=log.target_id).first()
        if obj:
            dept = Department.objects.filter(dept_id=obj.dept_id).first()
            name = _names({obj.doctor_id}).get(obj.doctor_id, '—')
            return [('医师ID', obj.doctor_id), ('姓名', name),
                    ('科室', dept.dept_name if dept else '—'),
                    ('职称', obj.title or '—'),
                    ('擅长', obj.skill or '—'),
                    ('在岗状态', '在岗' if obj.work_status == 1 else '离岗'),
                    ('号别', '专家' if obj.is_expert == 1 else '普通')]
    if log.target_type == 'patient':
        obj = Patient.objects.filter(pk=log.target_id).first()
        if obj:
            name = _names({obj.patient_id}).get(obj.patient_id, '—')
            return [('患者ID', obj.patient_id), ('姓名', name),
                    ('病历号', obj.medical_no or '—'),
                    ('身份证号', obj.id_card_no or '—'),
                    ('性别 / 年龄', '%s / %s' % (obj.gender or '—',
                                                 obj.age if obj.age is not None else '—')),
                    ('过敏史', obj.allergy or '—'),
                    ('档案建立时间', _fmt_show(obj.created_at))]
    if log.target_type == 'appointment':
        obj = Appointment.objects.filter(pk=log.target_id).first()
        if obj:
            patient_name = _names({obj.patient_id}).get(obj.patient_id, '—')
            doctor_name = _names({obj.doctor_id}).get(obj.doctor_id, '—')
            dept = Department.objects.filter(pk=obj.dept_id).first()
            return [('预约单号', obj.appointment_id), ('挂号单号', obj.order_no),
                    ('患者', patient_name), ('医师', doctor_name),
                    ('科室', dept.dept_name if dept else '—'),
                    ('就诊日期 / 时段', '%s / %s' % (obj.visit_date, obj.period)),
                    ('号别 / 挂号费', '%s / %s' % (obj.reg_type, obj.fee)),
                    ('就诊序号', obj.queue_no if obj.queue_no is not None else '—'),
                    ('状态', obj.status),
                    ('取消时间', _fmt_show(obj.cancel_time) or '—')]
    if log.target_type == 'slot':
        obj = ScheduleSlot.objects.filter(pk=log.target_id).first()
        if obj:
            doctor_name = _names({obj.doctor_id}).get(obj.doctor_id, '—')
            return [('号源ID', obj.slot_id), ('医师', doctor_name),
                    ('出诊日期 / 时段', '%s / %s' % (obj.work_date, obj.period)),
                    ('号别', obj.reg_type),
                    ('总量 / 已约 / 剩余', '%s / %s / %s' % (
                        obj.total_quota, obj.booked_qty, obj.remaining_quota)),
                    ('挂号费', obj.fee),
                    ('状态', '可约' if obj.status == 1 else '停诊')]
    if log.target_type == 'dept':
        obj = Department.objects.filter(pk=log.target_id).first()
        if obj:
            return [('科室ID', obj.dept_id), ('科室名称', obj.dept_name),
                    ('别名', obj.alias or '—'),
                    ('擅长描述', obj.description or '—'),
                    ('疾病关键词', obj.disease_keywords or '—'),
                    ('状态', '正常' if obj.status == 1 else '停诊')]
    if log.target_type == 'anchor':
        obj = DeptAnchor.objects.filter(pk=log.target_id).first()
        if obj:
            dept = Department.objects.filter(pk=obj.dept_id).first()
            return [('锚点编号', obj.anchor_id), ('疾病名称', obj.disease_name),
                    ('通用科室', obj.generic_dept),
                    ('本院科室', dept.dept_name if dept else '—'),
                    ('关系类型', obj.relation_type),
                    ('依据说明', obj.evidence or '—'),
                    ('状态', '启用' if obj.status == 1 else '停用')]
    if log.target_type == 'symptom':
        obj = SymptomTerm.objects.filter(pk=log.target_id).first()
        if obj:
            return [('症状词编号', obj.term_id), ('症状词', obj.term_name),
                    ('别名', obj.alias or '—'),
                    ('词类型', obj.term_type),
                    ('所属锚点', obj.anchor.disease_name if obj.anchor_id else '—'),
                    ('权重', obj.weight),
                    ('状态', '启用' if obj.status == 1 else '停用')]
    if log.target_type == 'pre':
        obj = PreAssessment.objects.filter(pk=log.target_id).first()
        if obj:
            return [('预问诊编号', obj.pre_id), ('预约编号', obj.appointment_id),
                    ('主诉', obj.chief_complaint or '—'),
                    ('风险分级', obj.risk_level or '—'),
                    ('摘要', obj.ai_summary or '—'),
                    ('复核结果', obj.review_result or '未复核'),
                    ('生成时间', _fmt_show(obj.created_at))]
    return []


@admin_required
def log_detail(request, log_id):
    log = get_object_or_404(OperationLog, pk=log_id)
    names = _names({log.operator_id})
    ctx = _common(request, 'logs')
    ctx.update({
        'log': log,
        'operator_name': names.get(log.operator_id, '账号#%s（已删除）' % log.operator_id),
        'operator_cn': OPERATOR_CN.get(log.operator_type, log.operator_type or '—'),
        'time_text': _fmt_show(log.created_at),
        'target_cn': TARGET_CN.get(log.target_type, log.target_type or '—'),
        'target_detail': _target_detail(log),
        'target_types': TARGET_TYPES,
    })
    return render(request, 'adminpanel/log_detail.html', ctx)


# --------------------------------------------------------------------------
# 账号管理（三端开通 / 编辑 / 启停）
# --------------------------------------------------------------------------
def _account_rows(users):
    """给账号列表补角色、档案摘要与在岗状态，批量取档案避免逐行查询。"""
    ids = [u.user_id for u in users]
    dept_map = dict(Department.objects.values_list('dept_id', 'dept_name'))
    doctor_map = {d.doctor_id: d for d in Doctor.objects.filter(doctor_id__in=ids)}
    patient_map = {p.patient_id: p for p in Patient.objects.filter(patient_id__in=ids)}
    admin_map = {a.admin_id: a for a in Admin.objects.filter(admin_id__in=ids)}

    for u in users:
        u.role_cn = ROLE_CN.get(u.role_type, '未知角色')
        u.status_cn = '启用' if u.status == 1 else '停用'
        u.is_self = False
        if u.role_type == ROLE_DOCTOR:
            profile = doctor_map.get(u.user_id)
            if profile:
                u.extra = '%s · %s' % (
                    dept_map.get(profile.dept_id, '未分配科室'), profile.title or '医师')
                if profile.is_expert == 1:
                    u.extra += ' · 专家'
                u.work_status = profile.work_status
            else:
                u.extra = '未建医师档案'
                u.work_status = None
        elif u.role_type == ROLE_PATIENT:
            profile = patient_map.get(u.user_id)
            u.extra = ('病历号 %s' % profile.medical_no) if profile else '未建患者档案'
            u.work_status = None
        elif u.role_type == ROLE_ADMIN:
            profile = admin_map.get(u.user_id)
            u.extra = ('登录名 %s' % profile.account) if profile else '未建管理员档案'
            u.work_status = None
        else:
            u.extra = '角色未知'
            u.work_status = None
    return users


@admin_required
def account_list(request):
    role_raw = request.GET.get('role', '').strip()
    status = request.GET.get('status', '').strip()
    keyword = request.GET.get('q', '').strip()
    role = int(role_raw) if role_raw.isdigit() and int(role_raw) in ROLE_CN else None

    users = SysUser.objects.all().order_by('user_id')
    if role is not None:
        users = users.filter(role_type=role)
    if status in ('0', '1'):
        users = users.filter(status=int(status))
    if keyword:
        # 档案子表与 sys_user 只共享主键、没有外键，按病历号 / 登录名检索先取 ID 集合
        patient_ids = Patient.objects.filter(
            medical_no__icontains=keyword).values_list('patient_id', flat=True)
        admin_ids = Admin.objects.filter(
            account__icontains=keyword).values_list('admin_id', flat=True)
        users = users.filter(
            Q(name__icontains=keyword) | Q(phone__icontains=keyword)
            | Q(user_id__in=list(patient_ids)) | Q(user_id__in=list(admin_ids))
        )

    total = users.count()
    page, query = _paginate(request, users, 20)
    rows = _account_rows(list(page.object_list))
    for u in rows:
        u.is_self = (u.user_id == request.admin_profile.admin_id)

    role_counts = {r: 0 for r in ROLE_CN}
    for r, n in SysUser.objects.values_list('role_type').annotate(n=Count('user_id')):
        role_counts[r] = n

    ctx = _common(request, 'accounts')
    ctx.update({
        'rows': rows,
        'page': page,
        'query': query,
        'total': total,
        'role': role,
        'role_raw': role_raw,
        'role_options': ROLE_OPTIONS,
        'count_patient': role_counts.get(ROLE_PATIENT, 0),
        'count_doctor': role_counts.get(ROLE_DOCTOR, 0),
        'count_admin': role_counts.get(ROLE_ADMIN, 0),
        'count_all': SysUser.objects.count(),
        'status': status,
        'keyword': keyword,
        'ok': request.GET.get('ok', ''),
        'err': request.GET.get('err', ''),
    })
    return render(request, 'adminpanel/account_list.html', ctx)


def _next_medical_no():
    """生成下一个病历号：BL + 年份 + 4 位序号，与患者自助注册口径一致。"""
    year = timezone.localdate().year
    seq = Patient.objects.count() + 1
    while Patient.objects.filter(medical_no='BL%d%04d' % (year, seq)).exists():
        seq += 1
    return 'BL%d%04d' % (year, seq)


def _read_account_form(role, post, user=None):
    """逐字段校验开通/编辑账号表单，返回 (数据字典, 错误列表)。user 为空表示开通。"""
    errors = []
    data = {k: post.get(k, '').strip() for k in FORM_KEYS}
    data['is_expert'] = 1 if post.get('is_expert') in ('1', 'on') else 0

    if not data['name']:
        errors.append('姓名不能为空')

    phone = data['phone']
    if not (phone.isdigit() and len(phone) == 8):
        errors.append('登录账号必须是 8 位数字')
    else:
        prefix = ROLE_PREFIX[role]
        if not phone.startswith(prefix):
            errors.append('%s账号首位必须是 %s，例如 %s0000015'
                          % (ROLE_CN[role], prefix, prefix))
        duplicated = SysUser.objects.filter(phone=phone)
        if user is not None:
            duplicated = duplicated.exclude(pk=user.pk)
        if duplicated.exists():
            errors.append('登录账号 %s 已被占用，请换一个' % phone)

    password = data['password']
    if user is None:
        if len(password) < 6:
            errors.append('登录密钥至少 6 位')
    elif password and len(password) < 6:
        errors.append('登录密钥至少 6 位，留空表示不修改')

    if role == ROLE_DOCTOR:
        if not data['dept_id'].isdigit():
            errors.append('请选择所属科室')
        elif not Department.objects.filter(pk=int(data['dept_id'])).exists():
            errors.append('所选科室不存在，请重新选择')

    if role == ROLE_PATIENT:
        id_card = data['id_card']
        if user is not None and not id_card:
            id_card = Patient.objects.filter(pk=user.pk).values_list(
                'id_card_no', flat=True).first() or ''
            data['id_card'] = id_card
        if not (len(id_card) == 18 and id_card[:17].isdigit()
                and (id_card[17].isdigit() or id_card[17] in ('X', 'x'))):
            errors.append('身份证号必须是 18 位，末位可为 X')
        else:
            duplicated = Patient.objects.filter(id_card_no=id_card)
            if user is not None:
                duplicated = duplicated.exclude(pk=user.pk)
            if duplicated.exists():
                errors.append('身份证号 %s 已被登记' % id_card)
        age = data['age']
        if age and (not age.isdigit() or not 0 <= int(age) <= 200):
            errors.append('年龄需在 0–200 之间')

    if role == ROLE_ADMIN:
        account = data['account']
        if user is None and not account:
            account = 'admin'
        duplicated = Admin.objects.filter(account=account)
        if user is not None:
            duplicated = duplicated.exclude(pk=user.pk)
        if account and duplicated.exists():
            errors.append('登录名 %s 已被占用，请换一个' % account)
        data['account'] = account

    return data, errors


def _fill_form(post):
    """把提交内容回填到表单字典，供校验失败时重新渲染。"""
    form = {k: post.get(k, '') for k in FORM_KEYS}
    if not form['is_expert']:
        form['is_expert'] = ''
    return form


@admin_required
def account_form(request):
    role_raw = request.POST.get('role') or request.GET.get('role') or str(ROLE_DOCTOR)
    role = int(role_raw) if role_raw.isdigit() and int(role_raw) in ROLE_CN else ROLE_DOCTOR
    errors = []
    form = {k: '' for k in FORM_KEYS}

    if request.method == 'POST':
        data, errors = _read_account_form(role, request.POST)
        form = _fill_form(request.POST)
        if not errors:
            try:
                with transaction.atomic():
                    user = SysUser.objects.create(
                        name=data['name'], phone=data['phone'],
                        password=data['password'], role_type=role, status=1)
                    if role == ROLE_DOCTOR:
                        Doctor.objects.create(
                            doctor_id=user.user_id, dept_id=int(data['dept_id']),
                            title=data['title'] or None, skill=data['skill'] or None,
                            gender=data['gender'] or None, work_status=1,
                            is_expert=data['is_expert'])
                    elif role == ROLE_PATIENT:
                        Patient.objects.create(
                            patient_id=user.user_id, id_card_no=data['id_card'],
                            gender=data['gender'] or None,
                            age=int(data['age']) if data['age'] else None,
                            allergy=data['allergy'] or None,
                            address=data['address'] or None,
                            medical_history=data['medical_history'] or None,
                            medical_no=_next_medical_no(),
                            created_at=timezone.now())
                    else:
                        Admin.objects.create(
                            admin_id=user.user_id,
                            account=data['account'] or 'admin%s' % user.user_id,
                            created_at=timezone.now())
                    write_log(request.admin_profile.admin_id, '管理员',
                              '开通账号', 'sys_user', user.user_id)
            except IntegrityError:
                errors.append('开通失败：登录账号、身份证号或登录名重复，请检查后重试')
            else:
                return redirect(reverse('adminpanel:account_list')
                                + '?ok=created&role=%d' % role)

    ctx = _common(request, 'accounts')
    ctx.update({
        'form': form,
        'errors': errors,
        'role': role,
        'role_options': ROLE_OPTIONS,
        'role_cn': ROLE_CN[role],
        'departments': _department_options(),
        'is_create': True,
    })
    return render(request, 'adminpanel/account_form.html', ctx)


def _apply_account_status(user, new_status):
    """改 sys_user.status 并同步医师在岗状态，返回是否启用。"""
    user.status = new_status
    user.save(update_fields=['status'])
    if user.role_type == ROLE_DOCTOR:
        Doctor.objects.filter(doctor_id=user.user_id).update(
            work_status=1 if new_status == 1 else 0)
    return new_status == 1


@admin_required
def account_edit(request, user_id):
    """账号编辑页：按角色展示档案字段，可改资料与停用/启用。"""
    user = get_object_or_404(SysUser, pk=user_id)
    role = user.role_type if user.role_type in ROLE_CN else ROLE_DOCTOR
    doctor_profile = Doctor.objects.filter(pk=user_id).first()
    patient_profile = Patient.objects.filter(pk=user_id).first()
    admin_profile = Admin.objects.filter(pk=user_id).first()
    is_self = (user.user_id == request.admin_profile.admin_id)

    errors = []
    ok = request.GET.get('ok', '')
    err = request.GET.get('err', '')

    if request.method == 'POST':
        action = request.POST.get('action', 'save')
        if action == 'toggle':
            if is_self:
                return redirect(reverse('adminpanel:account_edit', args=[user.user_id])
                                + '?err=self')
            enabled = _apply_account_status(user, 0 if user.status == 1 else 1)
            write_log(request.admin_profile.admin_id, '管理员',
                      '启用账号' if enabled else '停用账号', 'sys_user', user.user_id)
            return redirect(reverse('adminpanel:account_edit', args=[user.user_id])
                            + '?ok=toggled')
        elif action == 'save':
            data, errors = _read_account_form(role, request.POST, user=user)
            if not errors:
                try:
                    with transaction.atomic():
                        user.name = data['name']
                        user.phone = data['phone']
                        if data['password']:
                            user.password = data['password']
                        user.save(update_fields=['name', 'phone', 'password'])
                        if role == ROLE_DOCTOR:
                            profile = doctor_profile or Doctor(
                                doctor_id=user.user_id, work_status=1)
                            profile.dept_id = int(data['dept_id'])
                            profile.title = data['title'] or None
                            profile.skill = data['skill'] or None
                            profile.gender = data['gender'] or None
                            profile.is_expert = data['is_expert']
                            profile.save()
                        elif role == ROLE_PATIENT:
                            profile = patient_profile
                            if profile is None:
                                profile = Patient(
                                    patient_id=user.user_id,
                                    medical_no=_next_medical_no(),
                                    created_at=timezone.now())
                            profile.id_card_no = data['id_card']
                            profile.gender = data['gender'] or None
                            profile.age = int(data['age']) if data['age'] else None
                            profile.allergy = data['allergy'] or None
                            profile.address = data['address'] or None
                            profile.medical_history = data['medical_history'] or None
                            profile.save()
                        else:
                            profile = admin_profile
                            if profile is None:
                                profile = Admin(admin_id=user.user_id,
                                                created_at=timezone.now())
                            profile.account = (data['account'] or profile.account
                                               or 'admin%s' % user.user_id)
                            profile.save()
                        write_log(request.admin_profile.admin_id, '管理员',
                                  '修改账号资料', 'sys_user', user.user_id)
                except IntegrityError:
                    errors.append('保存失败：登录账号、身份证号或登录名重复，请检查后重试')
                else:
                    return redirect(reverse('adminpanel:account_edit', args=[user.user_id])
                                    + '?ok=saved')

    if request.method == 'POST' and errors:
        form = _fill_form(request.POST)
    else:
        form = {
            'name': user.name,
            'phone': user.phone,
            'password': '',
            'gender': '',
            'id_card': patient_profile.id_card_no if patient_profile else '',
            'age': str(patient_profile.age) if (patient_profile and patient_profile.age is not None) else '',
            'allergy': (patient_profile.allergy or '') if patient_profile else '',
            'address': (patient_profile.address or '') if patient_profile else '',
            'medical_history': (patient_profile.medical_history or '') if patient_profile else '',
            'dept_id': str(doctor_profile.dept_id) if doctor_profile else '',
            'title': (doctor_profile.title or '') if doctor_profile else '',
            'skill': (doctor_profile.skill or '') if doctor_profile else '',
            'is_expert': '1' if (doctor_profile and doctor_profile.is_expert == 1) else '',
            'account': admin_profile.account if admin_profile else '',
        }
        if doctor_profile and doctor_profile.gender:
            form['gender'] = doctor_profile.gender
        elif patient_profile and patient_profile.gender:
            form['gender'] = patient_profile.gender

    ctx = _common(request, 'accounts')
    ctx.update({
        'target': user,
        'role': role,
        'role_cn': ROLE_CN.get(role, '未知角色'),
        'form': form,
        'errors': errors,
        'ok': ok,
        'err': err,
        'is_self': is_self,
        'is_create': False,
        'departments': _department_options(),
        'work_status': doctor_profile.work_status if doctor_profile else None,
        'patient_profile': patient_profile,
        'admin_profile': admin_profile,
        'created_text': _fmt_show(patient_profile.created_at) if patient_profile else (
            _fmt_show(admin_profile.created_at) if admin_profile else ''),
        'last_login_text': _fmt_show(user.last_login) or '从未登录',
    })
    return render(request, 'adminpanel/account_edit.html', ctx)


@admin_required
def account_toggle(request, user_id):
    """停用 / 启用账号；不允许停用当前登录的管理员账号。"""
    user = get_object_or_404(SysUser, pk=user_id)
    if request.method != 'POST':
        return redirect(reverse('adminpanel:account_list'))
    if user.user_id == request.admin_profile.admin_id:
        return redirect(reverse('adminpanel:account_list') + '?err=self')

    enabled = _apply_account_status(user, 0 if user.status == 1 else 1)
    write_log(request.admin_profile.admin_id, '管理员',
              '启用账号' if enabled else '停用账号', 'sys_user', user.user_id)
    role = request.GET.get('role', '')
    tail = '?ok=toggled' + ('&role=%s' % role if role in ('0', '1', '2') else '')
    return redirect(reverse('adminpanel:account_list') + tail)


# --------------------------------------------------------------------------
# 科室知识图谱（第 7 项智能排序的词典底座，由管理员维护）
#   疾病锚点：疾病 — 通用科室 — 本院科室，负责把异构叫法收敛到同一科室
#   症状词：标准写法与别名指向锚点，供关键词通道召回
# --------------------------------------------------------------------------
@admin_required
def kg_list(request):
    keyword = request.GET.get('q', '').strip()
    status = request.GET.get('status', '').strip()

    anchors = DeptAnchor.objects.all().order_by('anchor_id')
    terms = SymptomTerm.objects.all().select_related('anchor').order_by('anchor_id', 'term_id')
    if status in ('0', '1'):
        anchors = anchors.filter(status=int(status))
        terms = terms.filter(status=int(status))
    if keyword:
        anchors = anchors.filter(Q(disease_name__icontains=keyword)
                                 | Q(generic_dept__icontains=keyword))
        terms = terms.filter(Q(term_name__icontains=keyword)
                             | Q(alias__icontains=keyword))

    dept_map = dict(Department.objects.values_list('dept_id', 'dept_name'))
    anchor_rows = list(anchors)
    for a in anchor_rows:
        a.dept_name = dept_map.get(a.dept_id, '未分配科室')
    term_rows = list(terms)
    anchor_map = {a.anchor_id: a for a in anchor_rows}
    for t in term_rows:
        t.anchor_name = t.anchor.disease_name
        t.dept_name = dept_map.get(t.anchor.dept_id, '未分配科室')

    ctx = _common(request, 'kg')
    ctx.update({
        'anchor_rows': anchor_rows,
        'term_rows': term_rows,
        'anchor_total': DeptAnchor.objects.count(),
        'term_total': SymptomTerm.objects.count(),
        'anchor_on': DeptAnchor.objects.filter(status=1).count(),
        'term_on': SymptomTerm.objects.filter(status=1).count(),
        'covered_depts': DeptAnchor.objects.values('dept_id').distinct().count(),
        'dept_total': Department.objects.count(),
        'relation_types': RELATION_TYPES,
        'term_types': TERM_TYPES,
        'keyword': keyword,
        'status': status,
        'ok': request.GET.get('ok', ''),
    })
    return render(request, 'adminpanel/kg_list.html', ctx)


@admin_required
def anchor_form(request, anchor_id=None):
    anchor = get_object_or_404(DeptAnchor, pk=anchor_id) if anchor_id else None
    errors = []
    form = {
        'disease_name': anchor.disease_name if anchor else '',
        'generic_dept': anchor.generic_dept if anchor else '',
        'dept_id': str(anchor.dept_id) if anchor else '',
        'relation_type': anchor.relation_type if anchor else '直接对应',
        'evidence': (anchor.evidence or '') if anchor else '',
        'status': str(anchor.status) if anchor else '1',
    }

    if request.method == 'POST':
        form = {k: request.POST.get(k, '').strip() for k in
                ('disease_name', 'generic_dept', 'dept_id', 'relation_type',
                 'evidence', 'status')}
        if not form['disease_name']:
            errors.append('疾病名称不能为空')
        if not form['generic_dept']:
            errors.append('通用科室不能为空，如“消化内科”')
        duplicated = DeptAnchor.objects.filter(disease_name=form['disease_name'])
        if anchor is not None:
            duplicated = duplicated.exclude(pk=anchor.pk)
        if duplicated.exists():
            errors.append('疾病“%s”已在图谱中，请直接编辑该锚点' % form['disease_name'])
        if not form['dept_id'].isdigit() or not Department.objects.filter(
                pk=int(form['dept_id'])).exists():
            errors.append('请选择本院科室')
        if form['relation_type'] not in RELATION_TYPES:
            errors.append('关系类型只能是：%s' % '、'.join(RELATION_TYPES))

        if not errors:
            try:
                with transaction.atomic():
                    if anchor is None:
                        anchor = DeptAnchor.objects.create(
                            disease_name=form['disease_name'],
                            generic_dept=form['generic_dept'],
                            dept_id=int(form['dept_id']),
                            relation_type=form['relation_type'],
                            evidence=form['evidence'] or None,
                            status=1 if form['status'] != '0' else 0,
                            created_at=timezone.now())
                        write_log(request.admin_profile.admin_id, '管理员',
                                  '新增图谱锚点', 'anchor', anchor.anchor_id)
                        tail = '?ok=anchor_created'
                    else:
                        anchor.disease_name = form['disease_name']
                        anchor.generic_dept = form['generic_dept']
                        anchor.dept_id = int(form['dept_id'])
                        anchor.relation_type = form['relation_type']
                        anchor.evidence = form['evidence'] or None
                        anchor.status = 1 if form['status'] != '0' else 0
                        anchor.save()
                        write_log(request.admin_profile.admin_id, '管理员',
                                  '修改图谱锚点', 'anchor', anchor.anchor_id)
                        tail = '?ok=anchor_saved'
            except IntegrityError:
                errors.append('保存失败：疾病名称重复，请检查后重试')
            else:
                return redirect(reverse('adminpanel:kg_list') + tail)

    ctx = _common(request, 'kg')
    ctx.update({
        'form': form,
        'errors': errors,
        'target': anchor,
        'departments': _department_options(),
        'relation_types': RELATION_TYPES,
    })
    return render(request, 'adminpanel/anchor_form.html', ctx)


@admin_required
def anchor_toggle(request, anchor_id):
    anchor = get_object_or_404(DeptAnchor, pk=anchor_id)
    if request.method != 'POST':
        return redirect(reverse('adminpanel:kg_list'))
    anchor.status = 0 if anchor.status == 1 else 1
    anchor.save(update_fields=['status'])
    write_log(request.admin_profile.admin_id, '管理员',
              '启用图谱锚点' if anchor.status == 1 else '停用图谱锚点',
              'anchor', anchor.anchor_id)
    return redirect(reverse('adminpanel:kg_list') + '?ok=anchor_toggled')


@admin_required
def term_form(request, term_id=None):
    term = get_object_or_404(SymptomTerm, pk=term_id) if term_id else None
    errors = []
    form = {
        'term_name': term.term_name if term else '',
        'alias': (term.alias or '') if term else '',
        'term_type': term.term_type if term else '症状',
        'anchor_id': str(term.anchor_id) if term else '',
        'weight': str(term.weight) if term else '1.00',
        'status': str(term.status) if term else '1',
    }

    if request.method == 'POST':
        form = {k: request.POST.get(k, '').strip() for k in
                ('term_name', 'alias', 'term_type', 'anchor_id', 'weight', 'status')}
        if not form['term_name']:
            errors.append('症状词不能为空')
        duplicated = SymptomTerm.objects.filter(term_name=form['term_name'])
        if term is not None:
            duplicated = duplicated.exclude(pk=term.pk)
        if duplicated.exists():
            errors.append('症状词“%s”已存在，请直接编辑该词条' % form['term_name'])
        if form['term_type'] not in TERM_TYPES:
            errors.append('词类型只能是：%s' % '、'.join(TERM_TYPES))
        if not form['anchor_id'].isdigit() or not DeptAnchor.objects.filter(
                pk=int(form['anchor_id'])).exists():
            errors.append('请选择所属疾病锚点')
        try:
            weight = float(form['weight'])
        except ValueError:
            weight = -1
        if not 0 <= weight <= 1:
            errors.append('权重需在 0.00–1.00 之间')

        if not errors:
            try:
                with transaction.atomic():
                    if term is None:
                        term = SymptomTerm.objects.create(
                            term_name=form['term_name'],
                            alias=form['alias'] or None,
                            term_type=form['term_type'],
                            anchor_id=int(form['anchor_id']),
                            weight=round(weight, 2),
                            status=1 if form['status'] != '0' else 0,
                            created_at=timezone.now())
                        write_log(request.admin_profile.admin_id, '管理员',
                                  '新增症状词', 'symptom', term.term_id)
                        tail = '?ok=term_created'
                    else:
                        term.term_name = form['term_name']
                        term.alias = form['alias'] or None
                        term.term_type = form['term_type']
                        term.anchor_id = int(form['anchor_id'])
                        term.weight = round(weight, 2)
                        term.status = 1 if form['status'] != '0' else 0
                        term.save()
                        write_log(request.admin_profile.admin_id, '管理员',
                                  '修改症状词', 'symptom', term.term_id)
                        tail = '?ok=term_saved'
            except IntegrityError:
                errors.append('保存失败：症状词或别名重复，请检查后重试')
            else:
                return redirect(reverse('adminpanel:kg_list') + tail)

    ctx = _common(request, 'kg')
    ctx.update({
        'form': form,
        'errors': errors,
        'target': term,
        'anchors': DeptAnchor.objects.all().order_by('anchor_id'),
        'term_types': TERM_TYPES,
    })
    return render(request, 'adminpanel/term_form.html', ctx)


@admin_required
def term_toggle(request, term_id):
    term = get_object_or_404(SymptomTerm, pk=term_id)
    if request.method != 'POST':
        return redirect(reverse('adminpanel:kg_list'))
    term.status = 0 if term.status == 1 else 1
    term.save(update_fields=['status'])
    write_log(request.admin_profile.admin_id, '管理员',
              '启用症状词' if term.status == 1 else '停用症状词',
              'symptom', term.term_id)
    return redirect(reverse('adminpanel:kg_list') + '?ok=term_toggled')


# --------------------------------------------------------------------------
# AI 输出审计（第 7、8、10 项的留痕核对：推荐记录与预问诊报告）
# --------------------------------------------------------------------------
@admin_required
def ai_records(request):
    rec_type = request.GET.get('type', 'dept').strip()
    if rec_type not in ('dept', 'slot', 'pre'):
        rec_type = 'dept'
    dept_raw = request.GET.get('dept', '').strip()
    adopted = request.GET.get('adopted', '').strip()
    keyword = request.GET.get('q', '').strip()
    date_from_raw = request.GET.get('date_from', '').strip()
    date_to_raw = request.GET.get('date_to', '').strip()

    dept_map = dict(Department.objects.values_list('dept_id', 'dept_name'))
    ctx = _common(request, 'ai')
    ctx.update({
        'rec_type': rec_type,
        'departments': _department_options(),
        'dept_raw': dept_raw,
        'adopted': adopted,
        'keyword': keyword,
        'date_from': date_from_raw,
        'date_to': date_to_raw,
        'dept_total': DeptRecommendation.objects.count(),
        'slot_total': SlotRecommendation.objects.count(),
        'pre_total': PreAssessment.objects.count(),
    })

    if rec_type == 'pre':
        qs = PreAssessment.objects.all().order_by('-pre_id')
        date_from = parse_date(date_from_raw) if date_from_raw else None
        date_to = parse_date(date_to_raw) if date_to_raw else None
        if date_from:
            qs = qs.filter(created_at__gte=_day_range(date_from)[0])
        if date_to:
            qs = qs.filter(created_at__lt=_day_range(date_to)[1])
        if keyword:
            qs = qs.filter(Q(chief_complaint__icontains=keyword)
                           | Q(ai_summary__icontains=keyword))
        if adopted in ('高危', '中低危'):
            qs = qs.filter(risk_level=adopted)
        total = qs.count()
        page, query = _paginate(request, qs, 20)
        rows = list(page.object_list)
        names = _names({r.appointment.patient_id for r in rows})
        for r in rows:
            r.patient_name = names.get(r.appointment.patient_id, '—')
            r.time_text = _fmt_show(r.created_at)
        ctx.update({'rows': rows, 'page': page, 'query': query, 'total': total})
        return render(request, 'adminpanel/ai_records.html', ctx)

    if rec_type == 'slot':
        qs = SlotRecommendation.objects.all().order_by('-rec_slot_id')
        if dept_raw.isdigit():
            qs = qs.filter(dept_id=int(dept_raw))
        if adopted in ('0', '1'):
            qs = qs.filter(adopted=int(adopted))
        if keyword:
            qs = qs.filter(Q(symptom_text__icontains=keyword)
                           | Q(reason__icontains=keyword))
        date_from = parse_date(date_from_raw) if date_from_raw else None
        date_to = parse_date(date_to_raw) if date_to_raw else None
        if date_from:
            qs = qs.filter(created_at__gte=_day_range(date_from)[0])
        if date_to:
            qs = qs.filter(created_at__lt=_day_range(date_to)[1])
        total = qs.count()
        page, query = _paginate(request, qs, 20)
        rows = list(page.object_list)
        names = _names({r.doctor_id for r in rows} | {r.patient_id for r in rows})
        for r in rows:
            r.dept_name = dept_map.get(r.dept_id, '—')
            r.doctor_name = names.get(r.doctor_id, '—')
            r.patient_name = names.get(r.patient_id, '匿名') if r.patient_id else '匿名'
            r.time_text = _fmt_show(r.created_at)
            r.slot_text = '%s %s' % (r.slot.work_date, r.slot.period)
        ctx.update({'rows': rows, 'page': page, 'query': query, 'total': total})
        return render(request, 'adminpanel/ai_records.html', ctx)

    qs = DeptRecommendation.objects.all().order_by('-rec_id')
    if dept_raw.isdigit():
        qs = qs.filter(dept_id=int(dept_raw))
    if adopted in ('0', '1'):
        qs = qs.filter(adopted=int(adopted))
    if keyword:
        qs = qs.filter(reason__icontains=keyword)
    date_from = parse_date(date_from_raw) if date_from_raw else None
    date_to = parse_date(date_to_raw) if date_to_raw else None
    if date_from:
        qs = qs.filter(created_at__gte=_day_range(date_from)[0])
    if date_to:
        qs = qs.filter(created_at__lt=_day_range(date_to)[1])
    total = qs.count()
    page, query = _paginate(request, qs, 20)
    rows = list(page.object_list)
    pre_ids = {r.pre_id for r in rows}
    pre_map = {p.pre_id: p for p in PreAssessment.objects.filter(pre_id__in=pre_ids)}
    for r in rows:
        r.dept_name = dept_map.get(r.dept_id, '—')
        r.time_text = _fmt_show(r.created_at)
        r.pre = pre_map.get(r.pre_id)
    ctx.update({'rows': rows, 'page': page, 'query': query, 'total': total})
    return render(request, 'adminpanel/ai_records.html', ctx)


@admin_required
def pre_detail(request, pre_id):
    pre = get_object_or_404(PreAssessment, pk=pre_id)
    appointment = Appointment.objects.filter(pk=pre.appointment_id).first()
    names = _names({appointment.patient_id, appointment.doctor_id}) if appointment else {}
    recs = DeptRecommendation.objects.filter(pre_id=pre_id).order_by('rank_no')
    dept_map = dict(Department.objects.values_list('dept_id', 'dept_name'))
    for r in recs:
        r.dept_name = dept_map.get(r.dept_id, '—')

    ctx = _common(request, 'ai')
    ctx.update({
        'pre': pre,
        'appointment': appointment,
        'patient_name': names.get(appointment.patient_id, '—') if appointment else '—',
        'doctor_name': names.get(appointment.doctor_id, '—') if appointment else '—',
        'dept_name': dept_map.get(appointment.dept_id, '—') if appointment else '—',
        'time_text': _fmt_show(pre.created_at),
        'recs': recs,
        'risk_high': pre.risk_level == '高危',
    })
    return render(request, 'adminpanel/pre_detail.html', ctx)


# --------------------------------------------------------------------------
# 履约质量与号源利用（第 8 项打分的两个内生变量，管理员据此调配资源）
# --------------------------------------------------------------------------
def _fetch(sql, params=None):
    """执行只读统计 SQL，返回字典列表（列名取自游标描述）。"""
    with connection.cursor() as cur:
        cur.execute(sql, params or [])
        cols = [c[0] for c in cur.description]
        return [dict(zip(cols, row)) for row in cur.fetchall()]


@admin_required
def workload(request):
    date_from_raw = request.GET.get('date_from', '').strip()
    date_to_raw = request.GET.get('date_to', '').strip()
    date_from = parse_date(date_from_raw) if date_from_raw else None
    date_to = parse_date(date_to_raw) if date_to_raw else None

    doctor_rows = _fetch('SELECT * FROM v_doctor_reg_stats '
                         'ORDER BY appt_cnt DESC, doctor_id')
    sql = 'SELECT * FROM v_dept_daily_stats WHERE 1 = 1'
    params = []
    if date_from:
        sql += ' AND work_date >= %s'
        params.append(date_from)
    if date_to:
        sql += ' AND work_date <= %s'
        params.append(date_to)
    sql += ' ORDER BY work_date DESC, dept_id'
    dept_rows = _fetch(sql, params)
    patient_rows = _fetch('SELECT * FROM v_patient_visit_stats '
                          'ORDER BY no_show_rate DESC, appt_cnt DESC LIMIT 20')

    ctx = _common(request, 'stats')
    ctx.update({
        'doctor_rows': doctor_rows,
        'dept_rows': dept_rows,
        'patient_rows': patient_rows,
        'date_from': date_from_raw,
        'date_to': date_to_raw,
        'appt_total': Appointment.objects.count(),
        'slot_total': ScheduleSlot.objects.count(),
    })
    return render(request, 'adminpanel/workload.html', ctx)

