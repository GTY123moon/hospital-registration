"""管理员后台视图：首页概览、账号管理、操作日志审计回溯与履约/号源统计。

账号口径：sys_user 是唯一账号来源，role_type 为 0 管理员、1 患者、2 医师；
医生、患者、管理员三张档案子表与 sys_user 共享主键。账号由患者与医师自助注册，
管理端只做查看、改资料与停用启用，不提供代建账号的入口，停用即收回全部登录权限。
日志口径：所有写操作统一通过 core.log_service.write_log 落 operation_log，
日志只增不改，管理端不提供物理删除入口。
排班口径：管理员按“医师—日期—时段”建号源，同一医师同一天同一时段只允许一条，
停诊只改号源状态，不动已有预约。
会话口径：独立槽位 session['staff_admin_id']（兼容旧共享 staff_id + role_type == 0）。
"""
from datetime import datetime, time, timedelta
from functools import wraps

from django.db import IntegrityError, ProgrammingError, connection, transaction
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_date

from core.log_service import write_log
from core.message_service import notify_account_status
from core.account_security import (
    validate_account, validate_password_strength, validate_id_card, hash_password,
)
from core.account_service import change_own_password, AccountError
from core.identity_service import duplicate_id_card_message
from core.models import (
    Admin, Appointment, Department, Doctor, OperationLog, Patient,
    ScheduleSlot, SysUser,
)
from .paging import paginate, qs_with  # 列表分页（与号源/预约单列表同一套）

ROLE_ADMIN, ROLE_PATIENT, ROLE_DOCTOR = 0, 1, 2
ROLE_CN = {ROLE_ADMIN: '管理员', ROLE_PATIENT: '患者', ROLE_DOCTOR: '医师'}
ROLE_OPTIONS = [(ROLE_PATIENT, '患者'), (ROLE_DOCTOR, '医师'), (ROLE_ADMIN, '管理员')]
# 登录账号（sys_user.phone）按角色分段：1 患者、2 医师、3 管理员，均为 8 位数字
ROLE_PREFIX = {ROLE_ADMIN: '3', ROLE_PATIENT: '1', ROLE_DOCTOR: '2'}

# 操作人类型与日志表内既有取值一致（患者 / 医生 / 管理员）
OPERATOR_TYPES = ['患者', '医生', '管理员']
TARGET_TYPES = ['sys_user', 'patient', 'doctor', 'appointment', 'slot', 'dept']
OPERATOR_CN = {'患者': '患者', '医生': '医生', '管理员': '管理员'}
TARGET_CN = {
    'sys_user': '账号', 'patient': '患者档案', 'doctor': '医生档案',
    'appointment': '预约单', 'slot': '号源', 'dept': '科室',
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


def _paginate(request, queryset, size=20, **kwargs):
    """按 ?page= 分页，复用 adminpanel.paging 的页码窗口与「保留筛选条件」查询串。"""
    return paginate(request, queryset, page_size=size, **kwargs)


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

    today_slots = ScheduleSlot.objects.filter(work_date=today)
    today_appts = Appointment.objects.filter(visit_date=today).exclude(status='已取消')
    week_slots = ScheduleSlot.objects.filter(
        work_date__gte=today, work_date__lt=today + timedelta(days=7))

    ctx = _common(request, 'home')
    ctx.update({
        'today_slot': today_slots.count(),
        'today_slot_open': today_slots.filter(status=1, remaining_quota__gt=0).count(),
        'today_appt': today_appts.count(),
        'today_picked': today_appts.filter(status='已取号').count(),
        'week_slot': week_slots.count(),
        'log_total': OperationLog.objects.count(),
        'doctor_total': Doctor.objects.count(),
        'expert_total': Doctor.objects.filter(is_expert=1).count(),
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

    page_obj = paginate(request, logs)
    rows = list(page_obj.object_list)
    names = _names({l.operator_id for l in rows})
    for l in rows:
        l.operator_name = names.get(l.operator_id, '账号#%s（已删除）' % l.operator_id)
        l.operator_cn = OPERATOR_CN.get(l.operator_type, l.operator_type or '—')
        l.time_text = _fmt_show(l.created_at)
        l.target_cn = TARGET_CN.get(l.target_type, l.target_type or '—')

    ctx = _common(request, 'logs')
    ctx.update({
        'rows': rows,
        'page_obj': page_obj,
        'total': page_obj.paginator.count,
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
                audit_state = getattr(profile, 'audit_status', '已通过') or '已通过'
                if audit_state != '已通过':
                    u.extra += ' · 注册%s' % audit_state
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
    page = _paginate(request, users, 20, size_choices=(20, 30, 50))
    rows = _account_rows(list(page.object_list))
    for u in rows:
        u.is_self = (u.user_id == request.admin_profile.admin_id)

    role_counts = {r: 0 for r in ROLE_CN}
    for r, n in SysUser.objects.values_list('role_type').annotate(n=Count('user_id')):
        role_counts[r] = n

    ctx = _common(request, 'accounts')
    ctx.update({
        'rows': rows,
        'page_obj': page,
        'page': page,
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
    account_error = validate_account(role, phone)
    if account_error:
        errors.append(account_error)
    else:
        duplicated = SysUser.objects.filter(phone=phone)
        if user is not None:
            duplicated = duplicated.exclude(pk=user.pk)
        if duplicated.exists():
            errors.append('登录账号 %s 已被占用，请换一个' % phone)

    password = data['password']
    if user is None or password:
        password_error = validate_password_strength(password)
        if password_error:
            errors.append(password_error + ('（留空表示不修改）' if user is not None else ''))

    if role == ROLE_DOCTOR:
        if not data['dept_id'].isdigit():
            errors.append('请选择所属科室')
        elif not Department.objects.filter(pk=int(data['dept_id'])).exists():
            errors.append('所选科室不存在，请重新选择')

        id_card = data['id_card']
        if user is not None and not id_card:
            id_card = Doctor.objects.filter(pk=user.pk).values_list(
                'id_card_no', flat=True).first() or ''
            data['id_card'] = id_card
        id_ok, id_error, normalized_id = validate_id_card(id_card)
        data['id_card'] = normalized_id
        if not id_ok:
            errors.append(id_error)
        else:
            duplicate_message = duplicate_id_card_message(
                normalized_id, ROLE_DOCTOR, user.pk if user is not None else None
            )
            if duplicate_message:
                errors.append(duplicate_message)

    if role == ROLE_PATIENT:
        id_card = data['id_card']
        if user is not None and not id_card:
            id_card = Patient.objects.filter(pk=user.pk).values_list(
                'id_card_no', flat=True).first() or ''
            data['id_card'] = id_card
        id_ok, id_error, normalized_id = validate_id_card(id_card)
        data['id_card'] = normalized_id
        if not id_ok:
            errors.append(id_error)
        else:
            duplicate_message = duplicate_id_card_message(
                normalized_id, ROLE_PATIENT, user.pk if user is not None else None
            )
            if duplicate_message:
                errors.append(duplicate_message)
        age = data['age']
        if age and (not age.isdigit() or not 0 <= int(age) <= 200):
            errors.append('年龄需在 0–200 之间')

    if role == ROLE_ADMIN:
        # 实际登录统一使用 sys_user.phone；admin.account 仅作镜像字段，
        # 不再允许维护第二套登录名，避免同一管理员出现两个登录账号。
        data['account'] = phone

    return data, errors


def _fill_form(post):
    """把提交内容回填到表单字典，供校验失败时重新渲染。"""
    form = {k: post.get(k, '') for k in FORM_KEYS}
    if not form['is_expert']:
        form['is_expert'] = ''
    return form


def _apply_account_status(user, new_status):
    """改 sys_user.status 并同步医师在岗状态，返回是否启用。

    停用 / 启用都会给本人发一条「账号通知」站内消息（患者、医生都能收到）；
    医生只有在审核「已通过」时才随启用改为在岗，避免把待审核账号的 work_status 打开。
    """
    user.status = new_status
    user.save(update_fields=['status'])
    if user.role_type == ROLE_DOCTOR:
        doctor = Doctor.objects.filter(doctor_id=user.user_id).first()
        audit = getattr(doctor, 'audit_status', '已通过') or '已通过'
        if new_status == 1 and audit != '已通过':
            Doctor.objects.filter(doctor_id=user.user_id).update(work_status=0)
        else:
            Doctor.objects.filter(doctor_id=user.user_id).update(
                work_status=1 if new_status == 1 else 0)
    notify_account_status(user.user_id, user.role_type, new_status == 1)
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
                        update_fields = ['name', 'phone']
                        if data['password']:
                            user.password = hash_password(data['password'])
                            update_fields.append('password')
                        user.save(update_fields=update_fields)
                        if role == ROLE_DOCTOR:
                            profile = doctor_profile or Doctor(
                                doctor_id=user.user_id, work_status=1)
                            profile.dept_id = int(data['dept_id'])
                            profile.id_card_no = data['id_card'] or None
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
                            # 与实际登录账号保持同一来源
                            profile.account = user.phone
                            profile.save(update_fields=['account'])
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
            'id_card': (
                patient_profile.id_card_no if patient_profile
                else doctor_profile.id_card_no if doctor_profile else ''
            ),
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


@admin_required
def change_password(request):
    """管理员本人修改密码；成功后旧会话失效并重新登录。"""
    error = None
    if request.method == 'POST':
        try:
            change_own_password(
                request.admin_user,
                request.POST.get('old_password', ''),
                request.POST.get('new_password', ''),
                request.POST.get('confirm_password', ''),
            )
        except AccountError as exc:
            error = str(exc)
        else:
            request.session.flush()
            return redirect(reverse('accounts:staff_login', args=['admin'])
                            + '?password_changed=1')

    ctx = _common(request, 'password')
    ctx['error'] = error
    return render(request, 'adminpanel/change_password.html', ctx)


# --------------------------------------------------------------------------
# 履约质量与号源利用（第 8 项打分的两个内生变量，管理员据此调配资源）
# --------------------------------------------------------------------------
def _fetch(sql, params=None):
    """执行只读统计 SQL，返回字典列表（列名取自游标描述）。"""
    with connection.cursor() as cur:
        cur.execute(sql, params or [])
        cols = [c[0] for c in cur.description]
        return [dict(zip(cols, row)) for row in cur.fetchall()]


STATS_TABS = [('doctor', '医生履约'), ('dept', '科室号源利用'), ('patient', '患者就诊与爽约')]
STATS_RANGES = [('today', '今日'), ('7d', '近 7 天'), ('30d', '近 30 天'), ('month', '本月')]


def _preset_range(key, today):
    """快捷区间的起止日；非快捷值返回 None。"""
    if key == 'today':
        return today, today
    if key == '7d':
        return today - timedelta(days=6), today
    if key == '30d':
        return today - timedelta(days=29), today
    if key == 'month':
        return today.replace(day=1), today
    return None


def _rate(part, whole):
    """百分数，保留一位小数；分母为 0 时返回 None（页面显示横线）。"""
    part = float(part or 0)
    whole = float(whole or 0)
    if not whole:
        return None
    return round(part * 100.0 / whole, 1)


STATS_BANDS = {
    'doctor': [('all', '全部履约率'), ('good', '≥ 90%'), ('mid', '60% – 90%'), ('low', '< 60%')],
    'dept': [('all', '全部使用率'), ('good', '≥ 90%'), ('mid', '60% – 90%'), ('low', '< 60%')],
    'patient': [('all', '全部爽约率'), ('risk', '≥ 20%'), ('watch', '5% – 20%'), ('low', '< 5%')],
}
STATS_SORTS = {
    'doctor': [('appt', '预约数最多'), ('rate_asc', '履约率最低'), ('no_show', '爽约最多'),
               ('fee', '挂号费最高')],
    'dept': [('quota', '总号源最多'), ('rate_desc', '使用率最高'), ('rate_asc', '使用率最低'),
             ('slot', '时段数最多')],
    'patient': [('rate_desc', '爽约率最高'), ('appt', '预约数最多'), ('no_show', '爽约次数最多'),
                ('rate_asc', '爽约率最低')],
}
STATS_METRIC = {'doctor': '履约率', 'dept': '使用率', 'patient': '爽约率'}
STATS_KEYWORD_HINT = {'doctor': '医生姓名或科室', 'dept': '科室名称', 'patient': '患者姓名或病历号'}


def _band_ok(tab, rate, band):
    """按当前页签的百分比指标卡区间；无数据（None）只在“全部”时保留。"""
    if not band or band == 'all':
        return True
    if rate is None:
        return False
    if tab == 'patient':
        if band == 'risk':
            return rate >= 20
        if band == 'watch':
            return 5 <= rate < 20
        if band == 'low':
            return rate < 5
        return True
    if band == 'good':
        return rate >= 90
    if band == 'mid':
        return 60 <= rate < 90
    if band == 'low':
        return rate < 60
    return True


def _match(kw, *fields):
    """关键字模糊匹配，空关键字视为不过滤。"""
    if not kw:
        return True
    key = kw.lower()
    return any(key in str(field or '').lower() for field in fields)


def _apply_sort(tab, rows, sort):
    """按当前页签的排序口径重排；未指定时沿用默认顺序。"""
    if tab == 'doctor':
        keys = {
            'appt': lambda r: (-r['appt_cnt'], r['doctor_id']),
            'rate_asc': lambda r: (r['fulfill_rate'] is None, r['fulfill_rate'] or 0, -r['appt_cnt']),
            'no_show': lambda r: (-r['no_show_cnt'], -r['appt_cnt'], r['doctor_id']),
            'fee': lambda r: (-float(r['fee_sum'] or 0), -r['appt_cnt']),
        }
    elif tab == 'dept':
        keys = {
            'quota': lambda r: (-r['total_quota'], r['dept_id']),
            'slot': lambda r: (-r['slot_cnt'], r['dept_id']),
            'rate_desc': lambda r: (r['use_rate'] is None, -(r['use_rate'] or 0), -r['total_quota']),
            'rate_asc': lambda r: (r['use_rate'] is None, r['use_rate'] or 0, -r['total_quota']),
        }
    else:
        keys = {
            'rate_desc': lambda r: (r['no_show_rate'] is None, -(r['no_show_rate'] or 0), -r['appt_cnt']),
            'rate_asc': lambda r: (r['no_show_rate'] is None, r['no_show_rate'] or 0, -r['appt_cnt']),
            'appt': lambda r: (-r['appt_cnt'], -(r['no_show_rate'] or 0)),
            'no_show': lambda r: (-r['no_show_cnt'], -r['appt_cnt']),
        }
    key_fn = keys.get(sort)
    return sorted(rows, key=key_fn) if key_fn else rows


# 统计页状态分布口径：预约/已取号/已就诊/已取消/爽约（取消与爽约分开，不合并）
STATUS_META = [
    ('预约', '#1683ac'),
    ('已取号', '#0ea5b7'),
    ('已就诊', '#16a085'),
    ('已取消', '#94a3b8'),
    ('爽约', '#dc2626'),
]


def _status_chart(date_from, date_to):
    """区间内预约单按真实状态分组，返回环形图样式与图例数据。"""
    rows = _fetch(
        'SELECT status, COUNT(*) AS c FROM appointment '
        'WHERE visit_date BETWEEN %s AND %s GROUP BY status',
        [date_from, date_to])
    counts = {r['status']: r['c'] for r in rows}
    items = [{'label': label, 'value': int(counts.get(label, 0) or 0), 'color': color}
             for label, color in STATUS_META]
    # 兼容库里可能存在的其他状态值，统一归入“其他”，避免环形图漏块
    known = {label for label, _ in STATUS_META}
    other = sum(int(c or 0) for st, c in counts.items() if st not in known)
    if other:
        items.append({'label': '其他', 'value': other, 'color': '#cbd5e1'})
    total = sum(i['value'] for i in items)
    acc, stops = 0.0, []
    for i in items:
        start = (acc / total * 100) if total else 0
        acc += i['value']
        end = (acc / total * 100) if total else 0
        stops.append(f"{i['color']} {start:.2f}% {end:.2f}%")
    return {
        'items': items,
        'total': total,
        'donut_css': 'conic-gradient(' + ', '.join(stops) + ')' if total else '#e9eef3',
    }


def _trend_chart(date_from, date_to):
    """按计划就诊日期聚合预约量与实际就诊量，生成内联 SVG 折线坐标（不引外部图表库）。"""
    rows = _fetch(
        'SELECT visit_date AS d, COUNT(*) AS total, '
        "       COALESCE(SUM(CASE WHEN status='已就诊' THEN 1 ELSE 0 END),0) AS visit_cnt "
        'FROM appointment WHERE visit_date BETWEEN %s AND %s GROUP BY visit_date',
        [date_from, date_to])
    by_day = {r['d']: r for r in rows}
    days, cur = [], date_from
    while cur <= date_to:
        days.append(cur)
        cur += timedelta(days=1)

    W, H = 560, 260
    pl, pr, pt, pb = 38, 14, 16, 30
    iw, ih = W - pl - pr, H - pt - pb
    totals = [int((by_day.get(d) or {}).get('total', 0) or 0) for d in days]
    visits = [int((by_day.get(d) or {}).get('visit_cnt', 0) or 0) for d in days]
    peak = max(totals + visits + [1])
    # y 轴取整到合适刻度
    step = max(1, int(peak / 3) + (1 if peak % 3 else 0))
    y_max = step * 3

    def xy(idx, val):
        x = pl + (iw * idx / max(1, len(days) - 1))
        y = pt + ih * (1 - val / y_max)
        return round(x, 1), round(y, 1)

    def line(vals):
        return ' '.join(f"{x},{y}" for x, y in (xy(i, v) for i, v in enumerate(vals)))

    labels = []
    tick_n = min(6, len(days))
    for k in range(tick_n):
        idx = round(k * (len(days) - 1) / max(1, tick_n - 1)) if tick_n > 1 else 0
        x, _ = xy(idx, 0)
        labels.append({'x': x, 'text': days[idx].strftime('%m-%d')})
    grid = []
    for g in range(4):
        val = y_max * g / 3
        y = pt + ih * (1 - val / y_max)
        grid.append({'y': round(y, 1), 'text': int(round(val))})
    return {
        'has_data': sum(totals) > 0,
        'line_total': line(totals),
        'line_visit': line(visits),
        'labels': labels,
        'grid': grid,
        'base_y': round(pt + ih, 1),
        'area_total': (f"{pl},{pt + ih} " + line(totals) +
                       f" {pl + iw},{pt + ih}"),
    }


def _bar_chart(rows, value_key, name_key='name', limit=10, color=''):
    """通用横向条形图：返回 Top N 的名称、数值与相对最大值百分比。"""
    picked = sorted(rows, key=lambda r: -(float(r.get(value_key) or 0)))[:limit]
    peak = max([float(r.get(value_key) or 0) for r in picked] + [1])
    return [{
        'name': r.get(name_key),
        'value': r.get(value_key),
        'pct': round(float(r.get(value_key) or 0) / peak * 100, 1),
    } for r in picked]


@admin_required
def workload(request):
    today = timezone.localdate()
    tab = request.GET.get('tab', 'doctor')
    if tab not in [key for key, _ in STATS_TABS]:
        tab = 'doctor'

    preset = request.GET.get('range', '').strip()
    preset_range = _preset_range(preset, today)
    if preset_range:
        date_from, date_to = preset_range
    else:
        preset = ''
        raw_from = request.GET.get('date_from', '').strip()
        raw_to = request.GET.get('date_to', '').strip()
        date_from = parse_date(raw_from or '') or today
        date_to = parse_date(raw_to or '') or today
        # 校验：开始日期晚于结束日期时给出明确提示，并交换后继续查询，避免空结果误导
        date_invalid = bool(raw_from and raw_to and date_from > date_to)
        if date_from > date_to:
            date_from, date_to = date_to, date_from
    if preset_range:
        date_invalid = False

    # 页内筛选条件：科室、关键字、百分比区间、排序，仅在当前页签内生效
    dept_options = _fetch('SELECT dept_id, dept_name FROM department ORDER BY dept_id')
    dept_sel = request.GET.get('dept', '').strip()
    if dept_sel not in {str(r['dept_id']) for r in dept_options}:
        dept_sel = ''
    kw = request.GET.get('kw', '').strip()[:30]
    band_keys = [key for key, _ in STATS_BANDS[tab]]
    band = request.GET.get('band', '').strip()
    if band not in band_keys:
        band = 'all'
    sort_keys = [key for key, _ in STATS_SORTS[tab]]
    sort = request.GET.get('sort', '').strip()
    if sort not in sort_keys:
        sort = ''

    doctor_rows = _fetch(
        'SELECT d.doctor_id, u.name AS doctor_name, d.dept_id, dp.dept_name, '
        '       COUNT(a.appointment_id) AS appt_cnt, '
        "       COALESCE(SUM(CASE WHEN a.status IN ('已取号', '已就诊') THEN 1 ELSE 0 END), 0) AS checked_cnt, "
        "       COALESCE(SUM(CASE WHEN a.status = '已就诊' THEN 1 ELSE 0 END), 0) AS visit_cnt, "
        "       COALESCE(SUM(CASE WHEN a.status = '已取消' THEN 1 ELSE 0 END), 0) AS cancel_cnt, "
        "       COALESCE(SUM(CASE WHEN a.status = '爽约' THEN 1 ELSE 0 END), 0) AS no_show_cnt, "
        "       COALESCE(SUM(CASE WHEN a.status <> '已取消' THEN a.fee ELSE 0 END), 0) AS fee_sum "
        'FROM doctor d '
        'JOIN sys_user u ON u.user_id = d.doctor_id '
        'JOIN department dp ON dp.dept_id = d.dept_id '
        'LEFT JOIN appointment a ON a.doctor_id = d.doctor_id '
        '     AND a.visit_date BETWEEN %s AND %s '
        'GROUP BY d.doctor_id, u.name, dp.dept_id, dp.dept_name '
        'ORDER BY appt_cnt DESC, d.doctor_id',
        [date_from, date_to])
    for row in doctor_rows:
        row['fulfill_rate'] = _rate(row['visit_cnt'], row['visit_cnt'] + row['no_show_cnt'])

    slot_rows = _fetch(
        "SELECT s.dept_id, dp.dept_name, COUNT(*) AS slot_cnt, SUM(s.total_quota) AS total_quota, "
        "       SUM(s.booked_qty) AS booked_qty, SUM(s.remaining_quota) AS remaining_quota, "
        "       SUM(CASE WHEN s.status = 0 THEN 1 ELSE 0 END) AS stop_cnt "
        'FROM schedule_slot s JOIN department dp ON dp.dept_id = s.dept_id '
        'WHERE s.work_date BETWEEN %s AND %s '
        'GROUP BY s.dept_id, dp.dept_name ORDER BY total_quota DESC, s.dept_id',
        [date_from, date_to])
    for row in slot_rows:
        row['use_rate'] = _rate(row['booked_qty'], row['total_quota'])

    try:
        dept_rows = _fetch(
            'SELECT * FROM v_dept_daily_stats WHERE work_date BETWEEN %s AND %s '
            'ORDER BY work_date DESC, dept_id LIMIT 60',
            [date_from, date_to])
    except ProgrammingError:
        # 视图尚未按 docs/sql/create_views_stats.sql 建好时，退回等价聚合，页面不至于整页报错
        dept_rows = _fetch(
            'SELECT s.dept_id, dp.dept_name, s.work_date, COUNT(*) AS slot_cnt, '
            '       SUM(s.total_quota) AS total_quota, SUM(s.booked_qty) AS booked_qty, '
            '       SUM(s.remaining_quota) AS remaining_quota '
            'FROM schedule_slot s JOIN department dp ON dp.dept_id = s.dept_id '
            'WHERE s.work_date BETWEEN %s AND %s '
            'GROUP BY s.dept_id, dp.dept_name, s.work_date '
            'ORDER BY s.work_date DESC, s.dept_id LIMIT 60',
            [date_from, date_to])
    for row in dept_rows:
        row['use_rate'] = _rate(row['booked_qty'], row['total_quota'])

    patient_rows = _fetch(
        'SELECT p.patient_id, u.name AS patient_name, p.medical_no, '
        '       COUNT(a.appointment_id) AS appt_cnt, '
        "       COALESCE(SUM(CASE WHEN a.status = '已就诊' THEN 1 ELSE 0 END), 0) AS visit_cnt, "
        "       COALESCE(SUM(CASE WHEN a.status = '爽约' THEN 1 ELSE 0 END), 0) AS no_show_cnt, "
        "       COALESCE(SUM(CASE WHEN a.status = '已取消' THEN 1 ELSE 0 END), 0) AS cancel_cnt "
        'FROM patient p '
        'JOIN sys_user u ON u.user_id = p.patient_id '
        'LEFT JOIN appointment a ON a.patient_id = p.patient_id '
        '     AND a.visit_date BETWEEN %s AND %s '
        'GROUP BY p.patient_id, u.name, p.medical_no',
        [date_from, date_to])
    for row in patient_rows:
        row['no_show_rate'] = _rate(row['no_show_cnt'], row['appt_cnt'] - row['cancel_cnt'])
    patient_rows.sort(key=lambda r: (r['no_show_rate'] is not None and r['no_show_rate'] > 0,
                                     r['no_show_rate'] or 0, r['appt_cnt']), reverse=True)

    # 区间全量指标：不受页内筛选影响，指标条与分块标题始终反映整个区间
    summary = {
        'appt': sum(r['appt_cnt'] for r in doctor_rows),
        'visit': sum(r['visit_cnt'] for r in doctor_rows),
        'no_show': sum(r['no_show_cnt'] for r in doctor_rows),
        'slot': sum(r['slot_cnt'] for r in slot_rows),
        'total_quota': sum(r['total_quota'] for r in slot_rows),
        'booked': sum(r['booked_qty'] for r in slot_rows),
        'doctor': len(doctor_rows),
        'dept': len(slot_rows),
        'patient': len([r for r in patient_rows if r['appt_cnt']]),
        'days': (date_to - date_from).days + 1,
    }
    total_shown = {'doctor': summary['doctor'], 'dept': summary['dept'],
                   'patient': summary['patient']}

    # 图表只受全局日期区间影响（科室筛选保留），不受关键字/履约区间/排序/分页影响，
    # 因此在页内筛选之前基于完整区间结果计算。
    chart_doctor_top = _bar_chart(doctor_rows, 'appt_cnt', 'doctor_name', 10)
    chart_dept_use = []
    for r in sorted(slot_rows, key=lambda x: -(x['use_rate'] or 0))[:8]:
        chart_dept_use.append({
            'name': r['dept_name'],
            'rate': r['use_rate'],
            'booked': int(r['booked_qty'] or 0),
            'total': int(r['total_quota'] or 0),
            'use_pct': r['use_rate'] or 0,
            'book_pct': round(float(r['booked_qty'] or 0) / float(r['total_quota'] or 1) * 100, 1),
        })
    chart_status = _status_chart(date_from, date_to)
    chart_trend = _trend_chart(date_from, date_to)

    # 分类页签与快捷日期链接：切换时保留全局日期（及科室），丢弃页内搜索/排序/页码
    tab_urls = {
        key: '?' + qs_with(request, tab=key, page=None, kw=None, band=None, sort=None)
        for key, _ in STATS_TABS
    }
    quick_urls = {
        key: '?' + qs_with(request, range=key, date_from=None, date_to=None, page=None)
        for key, _ in STATS_RANGES
    }
    tab_items = [(key, label, tab_urls[key]) for key, label in STATS_TABS]
    range_items = [(key, label, quick_urls[key]) for key, label in STATS_RANGES]

    # 页内筛选：科室、关键字作用于当前页签相关的行，百分比区间只作用于当前页签
    if dept_sel:
        doctor_rows = [r for r in doctor_rows if str(r['dept_id']) == dept_sel]
        slot_rows = [r for r in slot_rows if str(r['dept_id']) == dept_sel]
        dept_rows = [r for r in dept_rows if str(r['dept_id']) == dept_sel]
    if kw:
        doctor_rows = [r for r in doctor_rows if _match(kw, r['doctor_name'], r['dept_name'])]
        slot_rows = [r for r in slot_rows if _match(kw, r['dept_name'])]
        dept_rows = [r for r in dept_rows if _match(kw, r['dept_name'])]
        patient_rows = [r for r in patient_rows
                        if _match(kw, r['patient_name'], r['medical_no'])]

    if tab == 'doctor':
        doctor_rows = [r for r in doctor_rows if _band_ok('doctor', r['fulfill_rate'], band)]
        doctor_rows = _apply_sort('doctor', doctor_rows, sort)
    elif tab == 'dept':
        slot_rows = [r for r in slot_rows if _band_ok('dept', r['use_rate'], band)]
        dept_rows = [r for r in dept_rows if _band_ok('dept', r['use_rate'], band)]
        slot_rows = _apply_sort('dept', slot_rows, sort)
    else:
        patient_rows = [r for r in patient_rows
                        if _band_ok('patient', r['no_show_rate'], band)]
        patient_rows = _apply_sort('patient', patient_rows, sort)

    # 当前分类明细分页（默认 10 条，可切 10/20/50）；汇总与图表不受分页影响
    active_rows = {'doctor': doctor_rows, 'dept': slot_rows,
                   'patient': patient_rows}[tab]
    page_obj = paginate(request, active_rows, page_size=10, size_choices=(10, 20, 50))
    page_rows = page_obj.object_list

    shown_count = {'doctor': len(doctor_rows), 'dept': len(slot_rows),
                   'patient': len(patient_rows)}[tab]
    filters_on = bool(dept_sel or kw or band != 'all' or sort)

    ctx = _common(request, 'stats')
    ctx.update({
        'tab': tab,
        'tabs': STATS_TABS,
        'tab_items': tab_items,
        'ranges': STATS_RANGES,
        'range_items': range_items,
        'quick_urls': quick_urls,
        'range': preset,
        'date_from': date_from,
        'date_to': date_to,
        'date_from_iso': date_from.isoformat(),
        'date_to_iso': date_to.isoformat(),
        'date_invalid': date_invalid,
        'dept_options': dept_options,
        'dept_sel': dept_sel,
        'kw': kw,
        'kw_hint': STATS_KEYWORD_HINT[tab],
        'bands': STATS_BANDS[tab],
        'band': band,
        'sorts': STATS_SORTS[tab],
        'sort': sort,
        'metric_label': STATS_METRIC[tab],
        'shown_count': shown_count,
        'total_count': total_shown[tab],
        'filters_on': filters_on,
        'doctor_rows': doctor_rows,
        'slot_rows': slot_rows,
        'dept_rows': dept_rows,
        'patient_rows': patient_rows,
        'page_obj': page_obj,
        'page_rows': page_rows,
        'chart_doctor_top': chart_doctor_top,
        'chart_dept_use': chart_dept_use,
        'chart_status': chart_status,
        'chart_trend': chart_trend,
        'summary': summary,
    })
    return render(request, 'adminpanel/workload.html', ctx)
