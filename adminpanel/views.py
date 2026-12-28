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
from django.db import IntegrityError, transaction
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_date

from core.log_service import write_log
from core.models import (
    Admin, Appointment, Department, Doctor, OperationLog, Patient, ScheduleSlot, SysUser,
)

ROLE_ADMIN, ROLE_PATIENT, ROLE_DOCTOR = 0, 1, 2
ROLE_CN = {ROLE_ADMIN: '管理员', ROLE_PATIENT: '患者', ROLE_DOCTOR: '医师'}
ROLE_OPTIONS = [(ROLE_PATIENT, '患者'), (ROLE_DOCTOR, '医师'), (ROLE_ADMIN, '管理员')]
# 登录账号（sys_user.phone）按角色分段：1 患者、2 医师、4 管理员，均为 8 位数字
ROLE_PREFIX = {ROLE_ADMIN: '4', ROLE_PATIENT: '1', ROLE_DOCTOR: '2'}

# 操作人类型与日志表内既有取值一致（患者 / 医生 / 管理员）
OPERATOR_TYPES = ['患者', '医生', '管理员']
OPERATOR_CN = {'患者': '患者', '医生': '医师', '管理员': '管理员'}
TARGET_TYPES = ['sys_user', 'patient', 'doctor', 'appointment', 'slot', 'dept']
TARGET_CN = {
    'sys_user': '账号', 'patient': '患者档案', 'doctor': '医师档案',
    'appointment': '预约单', 'slot': '号源时段', 'dept': '科室',
}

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
