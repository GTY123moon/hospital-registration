"""管理员后台视图：首页概览、日志审计、医生账号管理（骨架）。

会话口径：独立槽位 session['staff_admin_id']（兼容旧共享 staff_id + role_type == 0）。
所有写操作统一通过 core.log_service.write_log 落 operation_log。
"""
from datetime import datetime, time, timedelta
from functools import wraps

from django.db import IntegrityError, transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_date

from core.log_service import write_log
from core.models import (
    Admin, Appointment, Department, Doctor, OperationLog, Patient,
    ScheduleSlot, SysUser,
)
from .paging import paginate  # 列表分页（与号源/预约单列表同一套，30 条一页）

ROLE_ADMIN, ROLE_PATIENT, ROLE_DOCTOR = 0, 1, 2
ROLE_CN = {ROLE_ADMIN: '管理员', ROLE_PATIENT: '患者', ROLE_DOCTOR: '医生'}

OPERATOR_TYPES = ['患者', '医生', '管理员']
TARGET_TYPES = ['sys_user', 'patient', 'doctor', 'appointment', 'slot', 'dept']
TARGET_CN = {
    'sys_user': '账号', 'patient': '患者档案', 'doctor': '医生档案',
    'appointment': '预约单', 'slot': '号源', 'dept': '科室',
}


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


# --------------------------------------------------------------------------
# 首页概览
# --------------------------------------------------------------------------
@admin_required
def dashboard(request):
    today = timezone.localdate()
    day_start, day_end = _day_range(today)
    logs = list(OperationLog.objects.order_by('-created_at', '-log_id')[:8])
    log_names = _names({l.operator_id for l in logs})
    for l in logs:
        l.operator_name = log_names.get(l.operator_id, '未知')
        l.time_text = _fmt_show(l.created_at)

    today_slots = ScheduleSlot.objects.filter(work_date=today)
    today_appts = Appointment.objects.filter(visit_date=today).exclude(status='已取消')

    ctx = _common(request, 'home')
    ctx.update({
        'doctor_total': Doctor.objects.count(),
        'patient_total': Patient.objects.count(),
        'today_slot': today_slots.count(),
        'today_slot_open': today_slots.filter(status=1, remaining_quota__gt=0).count(),
        'today_appt': today_appts.count(),
        'today_picked': today_appts.filter(status='已取号').count(),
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
    date_value = parse_date(date_raw) if date_raw else None

    logs = OperationLog.objects.all().order_by('log_id' if sort == 'time_asc' else '-log_id')
    if operator_type:
        logs = logs.filter(operator_type=operator_type)
    if target_type:
        logs = logs.filter(target_type=target_type)
    if action:
        logs = logs.filter(action__icontains=action)
    if date_value:
        day_start, day_end = _day_range(date_value)
        logs = logs.filter(created_at__gte=day_start, created_at__lt=day_end)

    page_obj = paginate(request, logs)

    rows = list(page_obj.object_list)
    names = _names({l.operator_id for l in rows})
    for l in rows:
        l.operator_name = names.get(l.operator_id, '未知')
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
        'date': date_raw,
        'operator_types': OPERATOR_TYPES,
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
            return [('姓名', obj.name), ('手机号', obj.phone),
                    ('角色', ROLE_CN.get(obj.role_type, obj.role_type)),
                    ('账号状态', '启用' if obj.status == 1 else '停用')]
    if log.target_type == 'doctor':
        obj = Doctor.objects.filter(pk=log.target_id).first()
        if obj:
            dept = Department.objects.filter(dept_id=obj.dept_id).first()
            return [('医生ID', obj.doctor_id),
                    ('科室', dept.dept_name if dept else '—'),
                    ('职称', obj.title or '—'),
                    ('擅长', obj.skill or '—')]
    if log.target_type == 'patient':
        obj = Patient.objects.filter(pk=log.target_id).first()
        if obj:
            return [('患者ID', obj.patient_id),
                    ('病历号', obj.medical_no or '—'),
                    ('档案建立时间', _fmt_show(obj.created_at))]
    return []


@admin_required
def log_detail(request, log_id):
    log = get_object_or_404(OperationLog, pk=log_id)
    names = _names({log.operator_id})
    ctx = _common(request, 'logs')
    ctx.update({
        'log': log,
        'operator_name': names.get(log.operator_id, '未知'),
        'time_text': _fmt_show(log.created_at),
        'target_cn': TARGET_CN.get(log.target_type, log.target_type or '—'),
        'target_detail': _target_detail(log),
    })
    return render(request, 'adminpanel/log_detail.html', ctx)


# --------------------------------------------------------------------------
# 医生账号管理（开通 / 编辑 / 停用）
# --------------------------------------------------------------------------
@admin_required
def account_list(request):
    status = request.GET.get('status', '').strip()
    keyword = request.GET.get('q', '').strip()

    users = SysUser.objects.filter(role_type=ROLE_DOCTOR).order_by('user_id')
    if status in ('0', '1'):
        users = users.filter(status=int(status))
    if keyword:
        users = users.filter(Q(name__icontains=keyword) | Q(phone__icontains=keyword))

    rows = list(users[:300])
    dept_map = dict(Department.objects.values_list('dept_id', 'dept_name'))
    for u in rows:
        profile = Doctor.objects.filter(doctor_id=u.user_id).first()
        if profile:
            u.extra = '%s · %s' % (dept_map.get(profile.dept_id, '未分配科室'),
                                   profile.title or '医师')
        else:
            u.extra = '未建医生档案'

    ctx = _common(request, 'accounts')
    ctx.update({
        'rows': rows,
        'total': users.count(),
        'status': status,
        'keyword': keyword,
        'ok': request.GET.get('ok', ''),
        'err': request.GET.get('err', ''),
    })
    return render(request, 'adminpanel/account_list.html', ctx)


def _read_doctor_form(post):
    """校验开通/编辑医生表单，返回 (数据字典, 错误列表)。"""
    errors = []
    name = post.get('name', '').strip()
    phone = post.get('phone', '').strip()
    password = post.get('password', '').strip()
    gender = post.get('gender', '').strip()
    dept_id = post.get('dept_id', '').strip()
    title = post.get('title', '').strip()
    skill = post.get('skill', '').strip()

    if not name:
        errors.append('姓名不能为空')
    if not (phone.isdigit() and len(phone) == 8):
        errors.append('工作账号必须是 8 位数字')
    elif not phone.startswith('2'):
        errors.append('医生账号首位必须是 2，例如 20000015')
    if len(password) < 6:
        errors.append('内部密钥至少 6 位')
    if not dept_id.isdigit():
        errors.append('请选择所属科室')

    if phone.isdigit() and len(phone) == 8 and SysUser.objects.filter(phone=phone).exists():
        errors.append('工作账号 %s 已被占用，请换一个' % phone)

    return {
        'name': name,
        'phone': phone,
        'password': password,
        'gender': gender or None,
        'dept_id': int(dept_id) if dept_id.isdigit() else None,
        'title': title or None,
        'skill': skill or None,
    }, errors


@admin_required
def account_form(request):
    errors = []
    form = {'name': '', 'phone': '', 'password': '', 'gender': '',
            'dept_id': '', 'title': '', 'skill': ''}

    if request.method == 'POST':
        data, errors = _read_doctor_form(request.POST)
        form = {
            'name': request.POST.get('name', ''),
            'phone': request.POST.get('phone', ''),
            'password': request.POST.get('password', ''),
            'gender': request.POST.get('gender', ''),
            'dept_id': request.POST.get('dept_id', ''),
            'title': request.POST.get('title', ''),
            'skill': request.POST.get('skill', ''),
        }
        if not errors:
            try:
                with transaction.atomic():
                    user = SysUser.objects.create(
                        name=data['name'], phone=data['phone'],
                        password=data['password'], role_type=ROLE_DOCTOR, status=1)
                    Doctor.objects.create(
                        doctor_id=user.user_id, dept_id=data['dept_id'],
                        title=data['title'], skill=data['skill'],
                        gender=data['gender'], work_status=1)
                    write_log(request.admin_profile.admin_id, '管理员',
                              '开通账号', 'sys_user', user.user_id)
            except IntegrityError:
                errors.append('开通失败：手机号重复或档案表主键冲突，请重试')
            else:
                return redirect(reverse('adminpanel:account_list') + '?ok=created')

    ctx = _common(request, 'accounts')
    ctx.update({'form': form, 'errors': errors, 'departments': _department_options()})
    return render(request, 'adminpanel/account_form.html', ctx)


def _apply_account_status(user, new_status):
    """改 sys_user.status 并同步医生在岗状态，返回是否启用。"""
    user.status = new_status
    user.save(update_fields=['status'])
    Doctor.objects.filter(doctor_id=user.user_id).update(
        work_status=1 if new_status == 1 else 0)
    return new_status == 1


@admin_required
def account_edit(request, user_id):
    """医生账号编辑页：改资料、停用/启用。"""
    user = get_object_or_404(SysUser, pk=user_id, role_type=ROLE_DOCTOR)
    profile = Doctor.objects.filter(pk=user_id).first()

    errors = []
    ok = request.GET.get('ok', '')

    if request.method == 'POST':
        action = request.POST.get('action', 'save')
        if action == 'toggle':
            enabled = _apply_account_status(user, 0 if user.status == 1 else 1)
            write_log(request.admin_profile.admin_id, '管理员',
                      '启用账号' if enabled else '停用账号', 'sys_user', user.user_id)
            return redirect(reverse('adminpanel:account_edit', args=[user.user_id]) + '?ok=toggled')
        elif action == 'save':
            data, errors = _read_doctor_form(request.POST)
            if not errors:
                with transaction.atomic():
                    user.name = data['name']
                    user.phone = data['phone']
                    if data['password']:
                        user.password = data['password']
                    user.save(update_fields=['name', 'phone', 'password'])
                    if profile:
                        profile.dept_id = data['dept_id']
                        profile.title = data['title']
                        profile.skill = data['skill']
                        profile.gender = data['gender']
                        profile.save(update_fields=['dept_id', 'title', 'skill', 'gender'])
                    write_log(request.admin_profile.admin_id, '管理员', '修改账号资料',
                              'sys_user', user.user_id)
                return redirect(reverse('adminpanel:account_edit', args=[user.user_id]) + '?ok=saved')

    form = {
        'name': user.name,
        'phone': user.phone,
        'gender': (profile.gender if profile else '') or '',
        'dept_id': str(profile.dept_id) if profile else '',
        'title': (profile.title if profile else '') or '',
        'skill': (profile.skill if profile else '') or '',
    }
    if request.method == 'POST':
        form.update({
            'name': request.POST.get('name', form['name']),
            'phone': request.POST.get('phone', form['phone']),
            'gender': request.POST.get('gender', form['gender']),
            'dept_id': request.POST.get('dept_id', form['dept_id']),
            'title': request.POST.get('title', form['title']),
            'skill': request.POST.get('skill', form['skill']),
        })

    ctx = _common(request, 'accounts')
    ctx.update({
        'target': user,
        'form': form,
        'errors': errors,
        'ok': ok,
        'departments': _department_options(),
        'work_status': profile.work_status if profile else None,
    })
    return render(request, 'adminpanel/account_edit.html', ctx)


@admin_required
def account_toggle(request, user_id):
    """停用 / 启用医生账号。"""
    user = get_object_or_404(SysUser, pk=user_id, role_type=ROLE_DOCTOR)
    if request.method != 'POST':
        return redirect(reverse('adminpanel:account_list'))

    enabled = _apply_account_status(user, 0 if user.status == 1 else 1)
    write_log(request.admin_profile.admin_id, '管理员',
              '启用账号' if enabled else '停用账号', 'sys_user', user.user_id)
    return redirect(reverse('adminpanel:account_list') + '?ok=toggled')
