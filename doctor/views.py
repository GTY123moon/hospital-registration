"""医生端视图：工作台、个人中心（骨架）。

登录口径：独立会话槽位 staff_doctor_id，未登录一律跳 accounts:staff_login(role='doctor')；
关键动作统一通过 core.log_service.write_log 写入 operation_log。
"""

from functools import wraps

from django.db import transaction
from django.shortcuts import render, redirect, reverse
from django.utils import timezone

from core.log_service import write_log
from core.models import Doctor, SysUser

DOCTOR_STATUS_TEXT = {0: '离线', 1: '在线', 2: '忙碌'}
DOCTOR_STATUS_BADGE = {0: 'badge-gray', 1: 'badge-green', 2: 'badge-orange'}


def _doctor_session_id(request):
    """取医生登录槽位：优先 staff_doctor_id，兼容旧共享 staff_id/role_type 会话。"""
    sid = request.session.get('staff_doctor_id')
    if sid is None and request.session.get('role_type') == 2:
        sid = request.session.get('staff_id')
    return sid if isinstance(sid, int) else None


def doctor_required(view_func):
    """医生身份守卫：未登录或非医生角色跳统一职工登录页。"""
    @wraps(view_func)
    def wrapper(request, *args, **kwargs):
        if _doctor_session_id(request) is None:
            return redirect('accounts:staff_login', role='doctor')
        return view_func(request, *args, **kwargs)
    return wrapper


def _current_doctor(request):
    """取当前登录医生档案；档案不存在视为未登录。"""
    staff_id = _doctor_session_id(request)
    if staff_id is None:
        return None
    try:
        return Doctor.objects.get(doctor_id=staff_id)
    except Doctor.DoesNotExist:
        return None


def _fmt_time(dt):
    if not dt:
        return ''
    if timezone.is_aware(dt):
        dt = timezone.localtime(dt)
    return dt.strftime('%Y-%m-%d %H:%M')


def _user_name(user_id):
    if not user_id:
        return '待分配'
    user = SysUser.objects.filter(user_id=user_id).first()
    return user.name if user else '待分配'


@doctor_required
def workbench(request):
    """医生工作台：展示本人档案与预约患者列表（列表后续接入 Appointment）。"""
    doctor = _current_doctor(request)
    if not doctor:
        return redirect('accounts:staff_login', role='doctor')

    work_status = getattr(doctor, 'work_status', 0)
    context = {
        'doctor': {
            'name': _user_name(doctor.doctor_id),
            'title': doctor.title or '医师',
            'skill': doctor.skill or '',
            'work_status': work_status,
            'status_text': DOCTOR_STATUS_TEXT.get(work_status, '离线'),
            'status_badge': DOCTOR_STATUS_BADGE.get(work_status, 'badge-gray'),
            'online': work_status in (1, 2),
        },
        'appointments': [],
    }
    return render(request, 'doctor/workbench.html', context)


@doctor_required
def profile(request):
    """医生个人中心：维护姓名、性别、职称、擅长方向（科室由管理员维护）。"""
    doctor = _current_doctor(request)
    if not doctor:
        return redirect('accounts:staff_login', role='doctor')
    user = SysUser.objects.filter(user_id=doctor.doctor_id).first()

    if request.method == 'POST':
        name = request.POST.get('name', '').strip()
        phone = request.POST.get('phone', '').strip()
        gender = request.POST.get('gender', '').strip() or None
        title = request.POST.get('title', '').strip() or None
        skill = request.POST.get('skill', '').strip() or None

        errors = []
        if not name:
            errors.append('姓名不能为空')
        if not phone or len(phone) != 8:
            errors.append('请输入 8 位手机号')
        elif SysUser.objects.filter(phone=phone).exclude(user_id=doctor.doctor_id).exists():
            errors.append('该手机号已被其他账号使用')
        if gender and gender not in ('男', '女', '其他'):
            gender = None

        if errors:
            return render(request, 'doctor/profile.html', {
                'nav': 'profile',
                'form': request.POST, 'errors': errors,
                'doctor': {'name': name, 'title': title or '',
                           'skill': skill or '', 'gender': gender or ''},
            })

        with transaction.atomic():
            if user:
                user.name = name
                user.phone = phone
                user.save(update_fields=['name', 'phone'])
            Doctor.objects.filter(doctor_id=doctor.doctor_id).update(
                gender=gender, title=title, skill=skill)
        write_log(doctor.doctor_id, '医生', '修改个人资料',
                  target_type='doctor', target_id=doctor.doctor_id)
        return redirect(reverse('doctor:profile') + '?saved=1')

    form = {
        'name': user.name if user else '',
        'phone': user.phone if user else '',
        'gender': doctor.gender or '',
        'title': doctor.title or '',
        'skill': doctor.skill or '',
    }
    return render(request, 'doctor/profile.html', {
        'nav': 'profile',
        'form': form,
        'doctor': {'name': form['name'], 'title': form['title'], 'skill': form['skill']},
        'saved': request.GET.get('saved') == '1',
    })
