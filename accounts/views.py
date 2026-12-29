"""患者端视图：登录/注册、工作台、个人中心。

数据全部来自 MySQL（core.models 映射）；关键动作写 operation_log。
密码统一使用 Django PBKDF2 哈希校验，不再明文存储或比较。
"""

import json
from datetime import datetime, time

from django.db import transaction
from django.db.models import F
from django.shortcuts import render, redirect
from django.urls import reverse
from django.http import JsonResponse
from django.utils import timezone
from django.contrib import messages
from django.views.decorators.http import require_POST, require_http_methods

from core.models import (
    SysUser, Patient, Doctor, Admin,
    Department, ScheduleSlot, Appointment, PreAssessment
)
from core.log_service import write_log
from core.message_service import (
    notify_patient_cancelled, notify_patient_rescheduled, notify_booking_created,
)
from core.booking_service import (
    create_appointment, cancel_appointment, reschedule_appointment, BookingError
)
from core.recommendation_service import recommend
from core.doctor_recommendation_service import recommend_doctors
from core.clinic_directions import (
    rules_for_dept, match_direction_ids, direction_names_for_skills,
)
from core.ai_service import (
    GUIDE_TOPICS, GUIDE_FINISH_TEXT, MAX_GUIDE_ROUNDS, next_guide_question,
)
from core.pre_assessment_service import (
    PreAssessmentError, submit_or_update, submit_chat, get_my_report, MISSING
)
from core.pre_assessment_format import doctor_has_acted
from core.account_security import (
    verify_password, validate_account, validate_password_strength,
    validate_id_card, hash_password,
)
from core.identity_service import duplicate_id_card_message
from core.account_service import change_own_password, AccountError
from core.qr_utils import build_checkin_url, qrcode_data_uri
from core.schedule_utils import period_label


# 职工角色（医生 / 管理员）内部密钥登录口径：工作账号沿用手机号，
# 登录后按角色跳转各自工作台。
STAFF_ROLES = {
    'doctor': {
        'role_type': 2, 'role_cn': '医生', 'redirect': 'doctor:dashboard',
        'profile': Doctor, 'profile_key': 'doctor_id',
    },
    'admin': {
        'role_type': 0, 'role_cn': '管理员', 'redirect': 'adminpanel:dashboard',
        'profile': Admin, 'profile_key': 'admin_id',
    },
}


def _current_patient(request):
    """获取当前有效的患者身份。

    除校验患者档案外，还复查 sys_user 的角色与启用状态：
    账号被停用或会话角色异常时，一律视为未登录，避免旧会话继续挂号。
    """
    pid = request.session.get('patient_id')
    if not isinstance(pid, int):
        return None
    if request.session.get('role_type') != 1:
        return None
    if not SysUser.objects.filter(
        user_id=pid,
        role_type=1,
        status=1
    ).exists():
        return None
    return Patient.objects.filter(patient_id=pid).first()


def _current_patient_reader(request):
    """只读页面（消息、个人资料）用：停用患者也允许进入，不校验 status。

    业务页面仍走 _current_patient，停用患者无法挂号 / 取消 / 改约。
    """
    pid = request.session.get('patient_id')
    if not isinstance(pid, int):
        return None
    if request.session.get('role_type') != 1:
        return None
    if not SysUser.objects.filter(user_id=pid, role_type=1).exists():
        return None
    return Patient.objects.filter(patient_id=pid).first()


def _format_time(dt):
    return dt.strftime('%Y-%m-%d %H:%M') if dt else ''


def _user_name(uid):
    """按账号整数 ID 取姓名；无账号返回待分配。"""
    if not uid:
        return '待分配'
    u = SysUser.objects.filter(user_id=uid).first()
    return u.name if u else '待分配'


# ---------------------------------------------------------------------------
# 身份选择 / 职工内部密钥登录 / 退出 / 患者登录注册
# ---------------------------------------------------------------------------

def role_select_view(request):
    """平台入口：先选择身份（患者 / 医生 / 管理员）。"""
    return render(request, 'accounts/role_select.html')


def _authenticate_staff(role, phone, secret):
    """职工统一鉴权：按角色取档案校验工作账号与内部密钥。

    返回 ((user, meta), None) 成功；否则 (None, 错误提示)。
    """
    meta = STAFF_ROLES.get(role)
    if meta is None:
        return None, '登录角色无效，请重新选择'
    user = SysUser.objects.filter(
        phone=phone, role_type=meta['role_type']).first()

    if not user or not verify_password(secret, user.password):
        return None, '工作账号或密码错误，请重试'
    # 停用账号：医生 / 患者仍允许登录，但只开放消息与退出（见 core.middleware.DisabledAccountGate）；
    # 管理员停用即不能登录，避免停用管理员还能改数据。
    if user.status != 1 and meta['role_type'] == 0:
        return None, '该账号已停用，请联系管理员开通'
    # 校验对应角色档案存在，防止跨角色登录
    profile_exists = meta['profile'].objects.filter(
        **{meta['profile_key']: user.user_id}).exists()
    if not profile_exists:
        return None, f'该账号不是{meta["role_cn"]}档案，请使用对应职工账号登录'
    return (user, meta), None


def _login_staff_session(request, user, meta):
    """职工鉴权通过后写入会话、记日志并跳转工作台。"""
    role_slot = {2: 'staff_doctor_id', 0: 'staff_admin_id'}
    request.session[role_slot[user.role_type]] = user.user_id
    request.session['user_id'] = user.user_id
    request.session['name'] = user.name
    request.session['role_type'] = user.role_type
    request.session['staff_id'] = user.user_id
    request.session['role_cn'] = meta['role_cn']
    user.last_login = timezone.now()
    user.save(update_fields=['last_login'])
    write_log(user.user_id, meta['role_cn'], '登录',
              target_type='sys_user', target_id=user.user_id)
    return redirect(reverse(meta['redirect']))


def staff_entry_view(request):
    """职工统一入口：页内选择医生 / 管理员角色后密钥登录。"""
    if request.method == 'POST':
        role = request.POST.get('role', '').strip()
        phone = request.POST.get('phone', '').strip()
        secret = request.POST.get('secret', '')
        (auth, error) = _authenticate_staff(role, phone, secret)
        if error:
            return render(request, 'accounts/staff_login.html', {
                'role': role, 'role_cn': STAFF_ROLES.get(role, {}).get('role_cn', '职工'),
                'error': error, 'form': request.POST,
            })
        user, meta = auth
        return _login_staff_session(request, user, meta)

    return render(request, 'accounts/staff_login.html',
                  {'role': None, 'role_cn': '职工'})


def staff_login_view(request, role):
    """职工登录（按角色固定入口）：工作手机号 + 内部密钥。"""
    meta = STAFF_ROLES.get(role)
    if meta is None:
        return redirect('accounts:role_select')

    if request.method == 'POST':
        phone = request.POST.get('phone', '').strip()
        secret = request.POST.get('secret', '')
        (auth, error) = _authenticate_staff(role, phone, secret)
        if error:
            return render(request, 'accounts/staff_login.html', {
                'role': role, 'role_cn': meta['role_cn'],
                'error': error, 'form': request.POST,
            })
        user, meta = auth
        return _login_staff_session(request, user, meta)

    return render(request, 'accounts/staff_login.html',
                  {'role': role, 'role_cn': meta['role_cn']})


def logout_view(request):
    """退出登录：清空会话并回到身份选择页。"""
    request.session.flush()
    return redirect('accounts:role_select')


def login_view(request):
    """患者登录：校验手机号 + 密码，写入会话并记登录日志。仅患者角色可登录。"""
    if request.method == 'POST':
        phone = request.POST.get('phone', '').strip()
        password = request.POST.get('password', '')
        if validate_account(1, phone):
            return render(request, 'accounts/login.html',
                          {'error': '账号或密码错误，请重试'})
        user = SysUser.objects.filter(phone=phone, role_type=1).first()
        if user and verify_password(password, user.password):
            # 停用患者仍允许登录：只开放「消息」页与退出（见 core.middleware.DisabledAccountGate）
            try:
                Patient.objects.get(patient_id=user.user_id)
            except Patient.DoesNotExist:
                return render(request, 'accounts/login.html',
                              {'error': '该账号不是患者档案，请使用患者手机号登录'})
            request.session['user_id'] = user.user_id
            request.session['name'] = user.name
            request.session['role_type'] = user.role_type
            request.session['patient_id'] = user.user_id
            user.last_login = timezone.now()
            user.save(update_fields=['last_login'])
            write_log(user.user_id, '患者', '登录',
                      target_type='sys_user', target_id=user.user_id)
            return redirect('accounts:dashboard')
        return render(request, 'accounts/login.html',
                      {'error': '手机号或密码错误，请重试'})
    return render(request, 'accounts/login.html')


def register_view(request):
    """患者注册：事务内先建 sys_user(role=1)，再建 patient 档案。"""
    if request.method != 'POST':
        return render(request, 'accounts/register.html')

    name = request.POST.get('name', '').strip()
    phone = request.POST.get('phone', '').strip()
    password = request.POST.get('password', '')
    confirm_password = (request.POST.get('confirm_password', '')
                       or request.POST.get('password2', ''))
    gender = request.POST.get('gender', '').strip() or None
    age_raw = request.POST.get('age', '').strip()
    id_card = request.POST.get('id_card', '').strip()
    allergy = request.POST.get('allergy', '').strip() or None
    address = request.POST.get('address', '').strip() or None

    def fail(message):
        return render(request, 'accounts/register.html',
                      {'register_error': message, 'form': request.POST})

    if not name:
        return fail('姓名不能为空')
    account_error = validate_account(1, phone)
    if account_error:
        return fail(account_error)
    if SysUser.objects.filter(phone=phone).exists():
        return fail('该账号已注册，请直接登录或更换账号')

    password_error = validate_password_strength(password)
    if password_error:
        return fail(password_error)
    if password != confirm_password:
        return fail('两次输入的密码不一致')

    id_ok, id_error, id_card = validate_id_card(id_card)
    if not id_ok:
        return fail(id_error)
    duplicate_message = duplicate_id_card_message(id_card, current_role=1)
    if duplicate_message:
        return fail(duplicate_message)

    if gender not in ('男', '女', '其他'):
        return fail('请选择合法性别')
    age = None
    if age_raw:
        try:
            age = int(age_raw)
        except (TypeError, ValueError):
            return fail('年龄必须是整数')
        if not (0 <= age <= 150):
            return fail('年龄需在 0–150 之间')

    seq = Patient.objects.count() + 1
    medical_no = f'BL2026{seq:04d}'

    try:
        with transaction.atomic():
            user = SysUser.objects.create(
                name=name, phone=phone, password=hash_password(password), role_type=1)
            Patient.objects.create(
                patient_id=user.user_id, id_card_no=id_card, gender=gender, age=age,
                allergy=allergy, address=address, medical_no=medical_no,
                created_at=timezone.now())
            write_log(user.user_id, '患者', '注册',
                      target_type='patient', target_id=user.user_id)
    except Exception:
        return fail('注册失败：账号、身份证或病历号可能已存在，请核对后重试')

    return redirect('accounts:login')


# ---------------------------------------------------------------------------
# 工作台（骨架：后续接入我的预约列表）
# ---------------------------------------------------------------------------

# 预约状态分组：待就诊（未结束）/ 已完成（终态就诊）/ 已取消
WAITING_STATUS = {'预约', '已取号'}
DONE_STATUS = {'已就诊', '爽约'}
CANCELLED_STATUS = {'已取消'}

# 我的预约页筛选标签：key -> 中文名 / 所属分组
APPOINTMENT_TABS = {
    'waiting': '待就诊',
    'done': '已完成',
    'cancelled': '已取消',
    'all': '全部',
}


def _group_of(status: str) -> str:
    if status in WAITING_STATUS:
        return 'waiting'
    if status in DONE_STATUS:
        return 'done'
    return 'cancelled'


def _build_appointments(patient):
    """组装本人预约记录（含预问诊标记与可操作口径），首页与我的预约页共用。"""
    appointments = Appointment.objects.filter(
        patient_id=patient.patient_id,
        patient_deleted_at__isnull=True,
    ).select_related(
        'dept', 'doctor'
    ).order_by('-created_at', '-appointment_id')

    report_map = {
        r.appointment_id: r
        for r in PreAssessment.objects.filter(
            appointment_id__in=[a.appointment_id for a in appointments]
        )
    }

    appointment_list = []
    for appointment in appointments:
        report = report_map.get(appointment.appointment_id)
        reviewed = doctor_has_acted(report)
        can_pre_assess = (
            appointment.status in WAITING_STATUS
            and appointment.visit_date > timezone.localdate()
            and not reviewed
        )
        appointment_list.append({
            'appointment_id': appointment.appointment_id,
            'order_no': appointment.order_no,
            'doctor_name': _user_name(appointment.doctor_id),
            'dept_name': appointment.dept.dept_name,
            'visit_date': appointment.visit_date,
            'period': appointment.period,
            'reg_type': appointment.reg_type,
            'queue_no': appointment.queue_no,
            'fee': appointment.fee,
            'status': appointment.status,
            'group': _group_of(appointment.status),
            'cancel_time': appointment.cancel_time,
            'created_at': appointment.created_at,
            # 预问诊：是否已有报告 / 是否已被医生复核 / 是否可填写或修改
            'has_report': report is not None,
            'reviewed': reviewed,
            'can_pre_assess': can_pre_assess,
            # 只有未来日期且处于预约状态才可以取消
            'can_cancel': (
                appointment.status == '预约'
                and appointment.visit_date > timezone.localdate()
            ),
            # 仅已结束/已取消的历史单允许患者端隐藏；待取号、待接诊单不可删
            'can_delete': appointment.status in ('已取消', '已就诊', '爽约'),
            'can_show_qr': appointment.status in ('预约', '已取号'),
            'status_text': {
                '预约': '待取号',
                '已取号': '待接诊',
                '已就诊': '已完成',
                '已取消': '已取消',
                '爽约': '已爽约',
            }.get(appointment.status, appointment.status),
        })
    return appointment_list


def _patient_profile(patient, user):
    """汇总患者基础信息供页面展示。"""
    return {
        'name': _user_name(patient.patient_id),
        'phone': user.phone if user else '',
        'medical_no': patient.medical_no,
        'gender': patient.gender or '未填写',
        'age': patient.age if patient.age is not None else '未填写',
        'allergy': patient.allergy or '无记录',
        'address': patient.address or '未填写',
        'history': patient.medical_history or '无记录',
    }


def dashboard_view(request):
    """患者首页：欢迎信息、预约入口、待就诊概览与待就诊预约列表。"""
    patient = _current_patient(request)
    if not patient:
        return redirect('accounts:login')

    user = SysUser.objects.filter(user_id=patient.patient_id).first()
    appointment_list = _build_appointments(patient)

    waiting = [a for a in appointment_list if a['group'] == 'waiting']
    done = [a for a in appointment_list if a['group'] == 'done']
    cancelled = [a for a in appointment_list if a['group'] == 'cancelled']
    history = done + cancelled

    context = {
        'patient': _patient_profile(patient, user),
        'appointments': waiting,
        'waiting_count': len(waiting),
        'done_count': len(done),
        'cancelled_count': len(cancelled),
        'total_count': len(appointment_list),
        'history_count': len(history),
    }
    return render(request, 'accounts/dashboard.html', context)


def appointments_view(request):
    """我的预约独立页：按 待就诊 / 已完成 / 已取消 / 全部 筛选展示。"""
    patient = _current_patient(request)
    if not patient:
        return redirect('accounts:login')

    appointment_list = _build_appointments(patient)

    active_tab = request.GET.get('status', 'waiting')
    if active_tab not in APPOINTMENT_TABS:
        active_tab = 'waiting'

    counts = {
        'waiting': sum(1 for a in appointment_list if a['group'] == 'waiting'),
        'done': sum(1 for a in appointment_list if a['group'] == 'done'),
        'cancelled': sum(1 for a in appointment_list if a['group'] == 'cancelled'),
        'all': len(appointment_list),
    }

    if active_tab == 'all':
        filtered = appointment_list
    else:
        filtered = [a for a in appointment_list if a['group'] == active_tab]

    tabs = [
        {'key': key, 'label': label, 'count': counts[key]}
        for key, label in APPOINTMENT_TABS.items()
    ]

    return render(request, 'accounts/appointments.html', {
        'appointments': filtered,
        'active_tab': active_tab,
        'tabs': tabs,
        'counts': counts,
    })


# ---------------------------------------------------------------------------
# 个人中心 / 健康档案
# ---------------------------------------------------------------------------

def profile_view(request):
    """个人中心：查看并编辑本人基础信息与健康档案（病史、过敏史、住址等）。"""
    patient = _current_patient(request)
    if not patient:
        return redirect('accounts:login')
    user = SysUser.objects.filter(user_id=patient.patient_id).first()

    if request.method == 'POST':
        name = request.POST.get('name', '').strip()
        phone = request.POST.get('phone', '').strip()
        gender = request.POST.get('gender', '').strip() or None
        age_raw = request.POST.get('age', '').strip()
        allergy = request.POST.get('allergy', '').strip() or None
        address = request.POST.get('address', '').strip() or None
        history = request.POST.get('medical_history', '').strip() or None

        errors = []
        if not name:
            errors.append('姓名不能为空')
        account_error = validate_account(1, phone)
        if account_error:
            errors.append(account_error)
        elif SysUser.objects.filter(phone=phone).exclude(user_id=patient.patient_id).exists():
            errors.append('该账号已被其他用户使用')

        age = None
        if age_raw:
            try:
                age = int(age_raw)
                if not (0 <= age <= 200):
                    errors.append('年龄需在 0–200 之间')
            except ValueError:
                errors.append('年龄须为整数')
        if gender and gender not in ('男', '女', '其他'):
            gender = None

        if errors:
            return render(request, 'accounts/profile.html', {
                'form': request.POST, 'medical_no': patient.medical_no,
                'id_card_no': patient.id_card_no,
                'errors': errors, 'saved': False,
            })

        with transaction.atomic():
            if user:
                user.name = name
                user.phone = phone
                user.save(update_fields=['name', 'phone'])
            Patient.objects.filter(patient_id=patient.patient_id).update(
                gender=gender, age=age, allergy=allergy,
                address=address, medical_history=history)
        write_log(patient.patient_id, '患者', '修改个人资料',
                  target_type='patient', target_id=patient.patient_id)
        return redirect(reverse('accounts:profile') + '?saved=1')

    form = {
        'name': user.name if user else '',
        'phone': user.phone if user else '',
        'gender': patient.gender or '',
        'id_card': patient.id_card_no or '',
        'age': patient.age if patient.age is not None else '',
        'allergy': patient.allergy or '',
        'address': patient.address or '',
        'medical_history': patient.medical_history or '',
    }
    return render(request, 'accounts/profile.html', {
        'form': form, 'medical_no': patient.medical_no,
        'id_card_no': patient.id_card_no,
        'saved': request.GET.get('saved') == '1',
    })


def change_password_view(request):
    """患者本人修改密码；成功后清空会话并回到登录页。"""
    patient = _current_patient(request)
    if not patient:
        return redirect('accounts:login')
    user = SysUser.objects.filter(user_id=patient.patient_id).first()

    error = None
    if request.method == 'POST':
        try:
            change_own_password(
                user,
                request.POST.get('old_password', ''),
                request.POST.get('new_password', ''),
                request.POST.get('confirm_password', ''),
            )
        except AccountError as exc:
            error = str(exc)
        else:
            request.session.flush()
            return redirect(reverse('accounts:login') + '?password_changed=1')

    return render(request, 'accounts/change_password.html', {'error': error})


# ---------------------------------------------------------------------------
# 患者预约挂号：科室查询、医生号源查询
# ---------------------------------------------------------------------------

def booking_entry_view(request):
    """挂号方式选择：自主选科室挂号，或走 AI 智能导诊推荐科室/医生。

    ?mode=today 表示从“当日挂号”入口进入：流程与预约挂号完全一致，
    只是后续号源只取今天、时段未结束的那些。
    """
    patient = _current_patient(request)
    if not patient:
        return redirect('accounts:login')

    today_mode = request.GET.get('mode') == 'today'
    return render(request, 'accounts/booking_entry.html', {
        'today_mode': today_mode,
        'today': timezone.localdate(),
    })


# 当日挂号可接受的时段截止时间：过了截止时间不再开放当天该时段
PERIOD_END_TIME = {'上午': time(12, 0), '下午': time(17, 30)}


def _today_open_slots():
    """今天仍可挂的号源查询集：未停诊、有余号、且时段未结束。"""
    today = timezone.localdate()
    now_time = timezone.localtime().time()
    active_doctors = list(SysUser.objects.filter(
        role_type=2,
        status=1
    ).values_list('user_id', flat=True))
    qs = ScheduleSlot.objects.filter(
        work_date=today,
        status=1,
        remaining_quota__gt=0,
        doctor_id__in=active_doctors
    )
    slots = list(qs.select_related('doctor', 'dept'))
    return [
        s for s in slots
        if not (PERIOD_END_TIME.get(s.period) and now_time >= PERIOD_END_TIME[s.period])
        and s.doctor.dept_id == s.dept_id
    ]


def _today_slot_counts():
    """按科室统计今天仍可预约的剩余号源总数，供科室列表 / AI 推荐展示。"""
    counts = {}
    for slot in _today_open_slots():
        counts[slot.dept_id] = counts.get(slot.dept_id, 0) + slot.remaining_quota
    return counts


def departments_view(request):
    """查询正常开放的门诊科室，并附带每个科室的门诊方向标签。

    ?mode=today 为当日挂号：科室上额外标出今天可挂号源数量。
    """
    patient = _current_patient(request)
    if not patient:
        return redirect('accounts:login')

    today_mode = request.GET.get('mode') == 'today'
    departments = list(Department.objects.filter(
        status=1
    ).order_by('dept_id'))

    skills_by_dept = {}
    doctor_rows = Doctor.objects.filter(
        dept_id__in=[d.dept_id for d in departments]
    ).values('dept_id', 'skill')
    for row in doctor_rows:
        skills_by_dept.setdefault(row['dept_id'], []).append(
            row['skill'] or ''
        )

    today_counts = _today_slot_counts() if today_mode else {}
    for dept in departments:
        dept.clinic_names = direction_names_for_skills(
            dept.dept_name, skills_by_dept.get(dept.dept_id, [])
        )
        dept.today_count = today_counts.get(dept.dept_id, 0) if today_mode else None

    return render(request, 'accounts/departments.html', {
        'departments': departments,
        'today_mode': today_mode,
        'today': timezone.localdate(),
        'today_total': sum(today_counts.values()) if today_mode else 0,
    })


def schedules_view(request, dept_id):
    """科室号源工作台：日期横条 + 医生卡片 + 时段预约。

    与早期“只列有余号号源”不同，这里把未来的约满、停诊排班也查出来，
    由前端展示“约满/停号”禁用态；真正提交时 booking_service 仍会再次校验。
    支持 ?date=YYYY-MM-DD 切换日期，?date=all 查看全部出诊日期。
    """
    patient = _current_patient(request)
    if not patient:
        return redirect('accounts:login')

    department = Department.objects.filter(
        dept_id=dept_id,
        status=1
    ).first()

    if not department:
        return redirect('accounts:departments')

    active_doctors = list(SysUser.objects.filter(
        role_type=2,
        status=1
    ).values_list('user_id', flat=True))

    # 门诊方向（专病门诊）标签：按医生擅长匹配，只保留能匹配到医生的方向。
    dept_doctors = list(Doctor.objects.filter(
        dept_id=dept_id,
        doctor_id__in=active_doctors
    ))
    clinic_dirs = match_direction_ids(
        rules_for_dept(department.dept_name), dept_doctors
    )
    raw_clinic = request.GET.get('clinic', '').strip()
    active_clinic = ''
    clinic_ids = None
    for clinic in clinic_dirs:
        if clinic['name'] == raw_clinic:
            active_clinic = clinic['name']
            clinic_ids = clinic['ids']
            break

    weekdays = ['周一', '周二', '周三', '周四', '周五', '周六', '周日']
    today = timezone.localdate()
    today_mode = request.GET.get('mode') == 'today'

    if today_mode:
        # 当日挂号：只看今天，且只保留时段尚未结束的排班
        now_time = timezone.localtime().time()
        slots = [
            s for s in ScheduleSlot.objects.filter(
                dept_id=dept_id,
                doctor__dept_id=dept_id,
                doctor_id__in=active_doctors,
                work_date=today
            ).select_related('doctor', 'dept').order_by('period', 'slot_id')
            if not (PERIOD_END_TIME.get(s.period)
                    and now_time >= PERIOD_END_TIME[s.period])
        ]
    else:
        slots = list(ScheduleSlot.objects.filter(
            dept_id=dept_id,
            doctor__dept_id=dept_id,
            doctor_id__in=active_doctors,
            work_date__gt=today
        ).select_related(
            'doctor', 'dept'
        ).order_by('work_date', 'slot_id'))

    def period_order(period):
        return {'上午': 0, '下午': 1}.get(period, 2)

    def slot_state(slot):
        """返回 (状态键, 按钮文案)：停诊优先于约满。"""
        if slot.status != 1:
            return 'stopped', '停号'
        if slot.remaining_quota <= 0:
            return 'full', '约满'
        return 'bookable', '预约'

    # 日期横条：所有存在排班的日期；可约日期用于无参数时默认选中。
    date_objs = sorted({s.work_date for s in slots})
    bookable_dates = sorted({
        s.work_date for s in slots
        if s.status == 1 and s.remaining_quota > 0
    })

    raw_date = request.GET.get('date', '').strip()
    if today_mode:
        mode = 'day'
        selected_date = today
    elif raw_date == 'all':
        mode = 'all'
        selected_date = None
    else:
        parsed = None
        if raw_date:
            try:
                parsed = datetime.strptime(raw_date, '%Y-%m-%d').date()
            except ValueError:
                parsed = None
        if parsed in date_objs:
            selected_date = parsed
        elif bookable_dates:
            selected_date = bookable_dates[0]
        elif date_objs:
            selected_date = date_objs[0]
        else:
            selected_date = None
        mode = 'day' if selected_date else 'all'

    date_tabs = [{
        'key': 'all',
        'weekday': '全部',
        'md': '日期',
        'active': mode == 'all',
    }]
    for d in date_objs:
        date_tabs.append({
            'key': d.isoformat(),
            'weekday': weekdays[d.weekday()],
            'md': d.strftime('%m-%d'),
            'active': mode == 'day' and selected_date == d,
        })
    if today_mode:
        # 当日挂号只有今天一个日期，不需要日期横条
        date_tabs = []

    group_map = {}
    for slot in slots:
        state, state_text = slot_state(slot)
        item = {
            'slot_id': slot.slot_id,
            'work_date': slot.work_date,
            'weekday': weekdays[slot.work_date.weekday()],
            'period': slot.period,
            'reg_type': slot.reg_type,
            'fee': slot.fee,
            'remaining_quota': slot.remaining_quota,
            'state': state,
            'state_text': state_text,
        }
        group = group_map.setdefault(slot.doctor_id, {
            'doctor_id': slot.doctor_id,
            'doctor_name': _user_name(slot.doctor_id),
            'title': slot.doctor.title or '医师',
            'skill': slot.doctor.skill or '',
            'is_expert': bool(getattr(slot.doctor, 'is_expert', 0))
            or slot.reg_type == '专家',
            'by_date': {},
            'all': [],
        })
        group['all'].append(item)
        group['by_date'].setdefault(slot.work_date, []).append(item)

    doctor_groups = []
    for doctor_id, group in group_map.items():
        for day_items in group['by_date'].values():
            day_items.sort(key=lambda x: period_order(x['period']))

        if mode == 'day' and selected_date:
            day_slots = group['by_date'].get(selected_date, [])
            if not day_slots:
                # 该医生在选中日期没有排班，不在当日列表中出现空卡。
                continue
            scope = day_slots
        else:
            day_slots = []
            scope = group['all']

        date_chips = []
        for d in date_objs:
            day_items = group['by_date'].get(d)
            if not day_items:
                continue
            available_count = sum(
                1 for x in day_items if x['state'] == 'bookable'
            )
            date_chips.append({
                'date': d.isoformat(),
                'md': d.strftime('%m-%d'),
                'weekday': weekdays[d.weekday()],
                'available': available_count > 0,
                'count': available_count,
            })

        if any(x['state'] == 'bookable' for x in scope):
            badge_cls, badge_text = 'ok', '有号'
        elif all(x['state'] == 'stopped' for x in scope):
            badge_cls, badge_text = 'stop', '停诊'
        else:
            badge_cls, badge_text = 'full', '约满'

        fees = [x['fee'] for x in scope if x['fee'] is not None]
        doctor_groups.append({
            'doctor_id': doctor_id,
            'doctor_name': group['doctor_name'],
            'title': group['title'],
            'skill': group['skill'],
            'is_expert': group['is_expert'],
            'date_chips': date_chips,
            'day_slots': day_slots,
            'badge_cls': badge_cls,
            'badge_text': badge_text,
            'fee_min': min(fees) if fees else None,
        })

    # 有可约号的医生排在前面，组内按医生 ID 稳定排序。
    doctor_groups.sort(key=lambda g: (
        0 if g['badge_cls'] == 'ok' else 1, g['doctor_id']
    ))

    # 门诊方向筛选（与日期筛选叠加）。
    if clinic_ids is not None:
        doctor_groups = [
            g for g in doctor_groups if g['doctor_id'] in clinic_ids
        ]

    total_bookable = sum(
        1 for s in slots
        if s.status == 1 and s.remaining_quota > 0
    )

    departments = Department.objects.filter(
        status=1
    ).order_by('dept_id')

    current_date_key = (
        'all' if mode == 'all' or not selected_date
        else selected_date.isoformat()
    )

    return render(request, 'accounts/schedules.html', {
        'department': department,
        'departments': departments,
        'date_tabs': date_tabs,
        'mode': mode,
        'selected_date': selected_date,
        'selected_weekday': (
            weekdays[selected_date.weekday()] if selected_date else ''
        ),
        'current_date_key': current_date_key,
        'doctor_groups': doctor_groups,
        'total_bookable': total_bookable,
        'clinic_tabs': [
            {'name': c['name'], 'count': c['count']} for c in clinic_dirs
        ],
        'active_clinic': active_clinic,
        'today_mode': today_mode,
        'mode_qs': '&mode=today' if today_mode else '',
    })


# ---------------------------------------------------------------------------
# 预约确认 / 提交预约
# ---------------------------------------------------------------------------

def booking_view(request, slot_id):
    """预约确认页面。"""
    patient = _current_patient(request)
    if not patient:
        return redirect('accounts:login')

    # 当日挂号：?today=1 时放行当天号源，其余口径不变
    today_mode = request.GET.get('today') == '1'
    today = timezone.localdate()
    date_filter = {'work_date__gte': today} if today_mode else {'work_date__gt': today}

    slot = ScheduleSlot.objects.filter(
        slot_id=slot_id,
        status=1,
        remaining_quota__gt=0,
        **date_filter
    ).select_related('doctor', 'dept').first()

    if not slot:
        if today_mode:
            return redirect('accounts:booking_entry' + '?mode=today')
        return redirect('accounts:departments')

    if today_mode and slot.work_date == today:
        # 当日挂号：时段已结束的号不再给出确认页
        now_time = timezone.localtime().time()
        end_time = PERIOD_END_TIME.get(slot.period)
        if end_time and now_time >= end_time:
            return redirect('%s?mode=today' % reverse(
                'accounts:schedules', args=[slot.dept_id]
            ))

    # 同一医生、同一科室当前仍可约的其他时段，供确认页直接切换；
    # 过滤口径与号源/推荐一致：启用、有余号、就诊日期符合所选挂号方式；
    # 当日挂号只在今天内切换时段，不能跨到后续日期。
    option_qs = (
        ScheduleSlot.objects.filter(
            doctor_id=slot.doctor_id,
            dept_id=slot.dept_id,
            status=1,
            remaining_quota__gt=0,
            **({'work_date': today} if today_mode else date_filter)
        )
        .order_by('work_date', 'period', 'slot_id')
    )
    # 患者已用未取消预约占用的其他号源不再列为可切换项，避免重复下单被服务层拒绝；
    # 当前 slot 始终保留用于回显（重复提交仍由下单服务统一校验）。
    occupied_other_ids = set(
        Appointment.objects.filter(patient_id=patient.patient_id)
        .exclude(status='已取消')
        .exclude(slot_id=slot.slot_id)
        .values_list('slot_id', flat=True)
    )
    slot_options = [
        opt for opt in option_qs
        if opt.slot_id == slot.slot_id or opt.slot_id not in occupied_other_ids
    ]
    if today_mode:
        # 当日挂号：时段已结束的其他切换项不再列出
        now_time = timezone.localtime().time()
        slot_options = [
            opt for opt in slot_options
            if opt.slot_id == slot.slot_id
            or not (PERIOD_END_TIME.get(opt.period)
                    and now_time >= PERIOD_END_TIME[opt.period])
        ]

    return render(request, 'accounts/booking.html', {
        'patient': patient,
        'patient_name': _user_name(patient.patient_id),
        'slot': slot,
        'slot_options': slot_options,
        'doctor_name': _user_name(slot.doctor_id),
        'today_mode': today_mode,
    })


@require_POST
def booking_submit_view(request, slot_id):
    """提交预约挂号。"""
    patient = _current_patient(request)
    if not patient:
        return redirect('accounts:login')

    try:
        appointment = create_appointment(
            patient_id=patient.patient_id,
            slot_id=slot_id,
            allow_today=request.GET.get('today') == '1'
        )
    except BookingError as exc:
        return render(
            request,
            'accounts/booking_result.html',
            {
                'success': False,
                'message': str(exc),
            }
        )

    # 站内消息：患者收预约成功确认，医生收新预约提醒
    dept_name = (Department.objects.filter(dept_id=appointment.dept_id)
                 .values_list('dept_name', flat=True).first() or '科室')
    notify_booking_created(appointment, dept_name,
                           _user_name(appointment.doctor_id),
                           _user_name(appointment.patient_id))

    # 预约成功后引导填写 AI 预问诊：口径与“我的预约”按钮一致。
    # 医生已保存接诊意见或存在历史复核结论时，不再引导患者覆盖报告。
    existing_report = PreAssessment.objects.filter(
        appointment_id=appointment.appointment_id).first()
    already_reviewed = doctor_has_acted(existing_report)
    can_pre_assess = (
        appointment.status in WAITING_STATUS
        and appointment.visit_date > timezone.localdate()
        and not already_reviewed
    )

    checkin_url = build_checkin_url(appointment, request)
    return render(
        request,
        'accounts/booking_result.html',
        {
            'success': True,
            'appointment': appointment,
            'doctor_name': _user_name(appointment.doctor_id),
            'can_pre_assess': can_pre_assess,
            'checkin_url': checkin_url,
            'qr_data_uri': qrcode_data_uri(checkin_url),
            'period_text': period_label(appointment.period),
        }
    )


# ---------------------------------------------------------------------------
# 取消预约
# ---------------------------------------------------------------------------

@require_POST
def cancel_appointment_view(request, appointment_id):
    """提交患者取消预约申请。"""
    patient = _current_patient(request)
    if not patient:
        return redirect('accounts:login')

    try:
        # 取消前先取一份预约快照，用于给当事医生发「号已释放」的站内消息
        snapshot = Appointment.objects.filter(
            appointment_id=appointment_id, patient_id=patient.patient_id
        ).select_related('dept', 'doctor').first()
        cancel_appointment(
            patient_id=patient.patient_id,
            appointment_id=appointment_id
        )
        if snapshot:
            notify_patient_cancelled(
                snapshot,
                snapshot.dept.dept_name if snapshot.dept_id else '未分配科室',
                _user_name(snapshot.doctor_id),
                _user_name(snapshot.patient_id),
            )
        messages.success(
            request,
            '预约已取消，号源已恢复。'
        )
    except BookingError as exc:
        messages.error(request, str(exc))

    return redirect('accounts:dashboard')


@require_POST
def delete_appointment_view(request, appointment_id):
    """患者逻辑删除/隐藏历史预约。

    仅允许已取消、已就诊、爽约等不再占用号源的终态单；不恢复号源、
    不影响管理员/医生侧记录、不删除预问诊资料。
    """
    patient = _current_patient(request)
    if not patient:
        return redirect('accounts:login')

    appointment = Appointment.objects.filter(
        appointment_id=appointment_id,
        patient_id=patient.patient_id,
        patient_deleted_at__isnull=True,
    ).first()
    if not appointment:
        messages.error(request, '预约记录不存在或已删除')
        return redirect('accounts:appointments')

    if appointment.status not in ('已取消', '已就诊', '爽约'):
        messages.error(request, '待就诊或已取号的预约不能删除，可先按规则取消或完成就诊')
        return redirect('accounts:appointments')

    appointment.patient_deleted_at = timezone.now()
    appointment.save(update_fields=['patient_deleted_at'])
    write_log(
        patient.patient_id, '患者', '删除记录',
        target_type='appointment', target_id=appointment.appointment_id,
    )
    messages.success(request, '该历史记录已从我的预约中隐藏。')
    return redirect('accounts:appointments')


def appointment_status_json(request, appointment_id):
    """患者端轻量轮询：仅返回本人预约状态。"""
    patient = _current_patient_reader(request)
    if not patient:
        return JsonResponse({'ok': False, 'error': '未登录'}, status=401)
    appointment = Appointment.objects.filter(
        appointment_id=appointment_id,
        patient_id=patient.patient_id,
    ).first()
    if not appointment:
        return JsonResponse({'ok': False, 'error': '记录不存在'}, status=404)
    return JsonResponse({
        'ok': True,
        'status': appointment.status,
        'status_text': {
            '预约': '待取号', '已取号': '待接诊', '已就诊': '已完成',
            '已取消': '已取消', '爽约': '已爽约',
        }.get(appointment.status, appointment.status),
        'checkin_time': timezone.localtime(appointment.checkin_time).strftime('%Y-%m-%d %H:%M')
        if appointment.checkin_time else '',
    })


def appointment_qr_view(request, appointment_id):
    """我的预约中的二维码入口（需患者本人登录）。"""
    patient = _current_patient(request)
    if not patient:
        return redirect('accounts:login')
    appointment = Appointment.objects.select_related('dept').filter(
        appointment_id=appointment_id,
        patient_id=patient.patient_id,
        patient_deleted_at__isnull=True,
    ).first()
    if not appointment:
        messages.error(request, '预约记录不存在')
        return redirect('accounts:appointments')

    checkin_url = build_checkin_url(appointment, request)
    return render(request, 'accounts/appointment_qr.html', {
        'appointment': appointment,
        'doctor_name': _user_name(appointment.doctor_id),
        'checkin_url': checkin_url,
        'qr_data_uri': qrcode_data_uri(checkin_url),
        'period_text': period_label(appointment.period),
    })


# ---------------------------------------------------------------------------
# 修改预约（改约）
# ---------------------------------------------------------------------------

@require_http_methods(['GET', 'POST'])
def reschedule_view(request, appointment_id):
    """患者修改预约。"""
    patient = _current_patient(request)
    if not patient:
        return redirect('accounts:login')

    appointment = Appointment.objects.filter(
        appointment_id=appointment_id,
        patient_id=patient.patient_id
    ).select_related(
        'dept', 'doctor'
    ).first()

    if not appointment:
        messages.error(request, '预约不存在或无权操作')
        return redirect('accounts:dashboard')

    if (
        appointment.status != '预约'
        or appointment.visit_date <= timezone.localdate()
    ):
        messages.error(request, '当前预约不允许修改')
        return redirect('accounts:dashboard')

    # POST：提交改约
    if request.method == 'POST':
        try:
            new_slot_id = int(
                request.POST.get('new_slot_id', '')
            )
            if not 0 < new_slot_id <= 9223372036854775807:
                raise ValueError
        except (ValueError, TypeError):
            messages.error(request, '请选择有效的新号源')
            return redirect(
                'accounts:reschedule',
                appointment_id=appointment_id
            )

        try:
            new_appointment = reschedule_appointment(
                patient_id=patient.patient_id,
                appointment_id=appointment_id,
                new_slot_id=new_slot_id
            )
            # 站内消息：原时段医生收到「号已释放」，新时段医生收到「新增预约」
            notify_patient_rescheduled(
                appointment, new_appointment, _user_name(appointment.patient_id),
                appointment.dept.dept_name if appointment.dept_id else '未分配科室',
                _user_name(appointment.doctor_id),
                Department.objects.filter(dept_id=new_appointment.dept_id)
                .values_list('dept_name', flat=True).first() or '未分配科室',
                _user_name(new_appointment.doctor_id),
            )
            messages.success(
                request,
                '改约成功，新挂号单号：' + new_appointment.order_no
            )
        except BookingError as exc:
            messages.error(
                request,
                '改约失败：' + str(exc)
            )

        return redirect('accounts:dashboard')

    # GET：查询可以改约的新号源
    active_doctors = SysUser.objects.filter(
        role_type=2,
        status=1
    ).values_list('user_id', flat=True)

    occupied_slots = Appointment.objects.filter(
        patient_id=patient.patient_id
    ).exclude(
        status='已取消'
    ).values_list('slot_id', flat=True)

    slots = ScheduleSlot.objects.filter(
        status=1,
        dept__status=1,
        doctor_id__in=active_doctors,
        doctor__dept_id=F('dept_id'),
        remaining_quota__gt=0,
        work_date__gt=timezone.localdate()
    ).exclude(
        slot_id__in=occupied_slots
    ).select_related(
        'doctor', 'dept'
    ).order_by(
        'work_date', 'dept_id', 'period', 'slot_id'
    )

    slot_list = []
    for slot in slots:
        slot_list.append({
            'slot_id': slot.slot_id,
            'doctor_name': _user_name(slot.doctor_id),
            'dept_name': slot.dept.dept_name,
            'work_date': slot.work_date,
            'period': slot.period,
            'reg_type': slot.reg_type,
            'remaining_quota': slot.remaining_quota,
            'fee': slot.fee,
        })

    return render(
        request,
        'accounts/reschedule.html',
        {
            'appointment': appointment,
            'doctor_name': _user_name(
                appointment.doctor_id
            ),
            'slots': slot_list,
        }
    )


# ---------------------------------------------------------------------------
# AI 智能科室推荐（实验第 7 项）
# ---------------------------------------------------------------------------

def ai_recommend_view(request):
    """患者输入症状描述，返回 Top-N 科室推荐；仅作挂号辅助。

    ?mode=today 为当日挂号：推荐结果额外标出各科室今天可挂的号源数量。
    """
    patient = _current_patient(request)
    if not patient:
        return redirect('accounts:login')

    today_mode = request.GET.get('mode') == 'today'
    result = None
    symptom = ''
    if request.method == 'POST':
        symptom = request.POST.get('symptom', '').strip()
        result = recommend(symptom)
        if result and today_mode:
            counts = _today_slot_counts()
            for item in result.get('results') or []:
                item['today_count'] = counts.get(item['dept_id'], 0)

    return render(
        request,
        'accounts/ai_recommend.html',
        {
            'result': result,
            'symptom': symptom,
            'today_mode': today_mode,
            'today': timezone.localdate(),
        }
    )


# ---------------------------------------------------------------------------
# AI 医生—时段推荐（实验第 8 项）
# ---------------------------------------------------------------------------

@require_http_methods(['GET', 'POST'])
def ai_doctor_recommend_view(request):
    """患者输入症状（可附带推荐科室），返回融合排序的医生—时段号源推荐。

    主诉只通过 POST 提交，不放进 URL；推荐仅排序展示，不生成预约、不扣减号源。
    """
    patient = _current_patient(request)
    if not patient:
        return redirect('accounts:login')

    result = None
    symptom = ''
    dept_id = None
    today_mode = request.GET.get('mode') == 'today'

    if request.method == 'POST':
        symptom = request.POST.get('symptom', '').strip()
        dept_raw = request.POST.get('dept_id', '').strip()
        dept_id = int(dept_raw) if dept_raw.isdigit() else None
        extra = {}
        if today_mode:
            extra = {'slots': _today_open_slots(), 'allow_today': True}
        result = recommend_doctors(
            symptom,
            patient_id=patient.patient_id,
            dept_id=dept_id,
            **extra
        )
    else:
        # 从科室推荐页跳转时可带科室 ID（GET 查询参数仅传科室，不传主诉）
        dept_raw = request.GET.get('dept_id', '').strip()
        dept_id = int(dept_raw) if dept_raw.isdigit() else None

    return render(
        request,
        'accounts/ai_doctor_recommend.html',
        {'result': result, 'symptom': symptom, 'dept_id': dept_id,
         'today_mode': today_mode, 'today': timezone.localdate()}
    )


# ---------------------------------------------------------------------------
# AI 预问诊与结构化病史采集（实验第 10 项）
# ---------------------------------------------------------------------------

def _my_appointment(patient, appointment_id):
    """取本人名下预约，带科室、医生关联；不存在返回 None。"""
    return Appointment.objects.filter(
        appointment_id=appointment_id,
        patient_id=patient.patient_id
    ).select_related('dept', 'doctor').first()


def _pre_report_state(appointment, report):
    """汇总预约与报告的可编辑 / 复核状态，供页面与视图共用。"""
    closed = appointment.status in ('已取消', '已就诊', '爽约')
    expired = appointment.visit_date <= timezone.localdate()
    reviewed = doctor_has_acted(report)
    can_edit = (
        not closed and not expired and not reviewed
        and appointment.status in ('预约', '已取号')
    )
    return {'closed': closed, 'expired': expired, 'reviewed': reviewed,
            'can_edit': can_edit}


def _pre_qa_key(appointment_id):
    """进行中多轮问诊在 session 中的键（按预约隔离，不新增数据表）。"""
    return f'pre_qa_{appointment_id}'


@require_http_methods(['GET', 'POST'])
def pre_assessment_view(request, appointment_id):
    """填写 / 修改预问诊病史，生成并保存结构化报告。

    主诉等病史只通过 POST 提交；报告仅关联本人有效预约，已复核后不可覆盖。
    """
    patient = _current_patient(request)
    if not patient:
        return redirect('accounts:login')

    appointment = _my_appointment(patient, appointment_id)
    if not appointment:
        messages.error(request, '预约不存在或无权操作')
        return redirect('accounts:dashboard')

    report = get_my_report(patient.patient_id, appointment_id)
    state = _pre_report_state(appointment, report)
    doctor_name = _user_name(appointment.doctor_id)

    raw_fields = ['chief_complaint', 'present_illness', 'allergy_history', 'past_history']

    if request.method == 'POST':
        if not state['can_edit']:
            messages.error(request, '当前预约不能填写或修改预问诊报告')
            return redirect('accounts:pre_assessment_detail',
                            appointment_id=appointment_id)

        raw = {key: request.POST.get(key, '') for key in raw_fields}
        try:
            report = submit_or_update(patient.patient_id, appointment_id, raw)
            messages.success(request, '预问诊报告已生成，待医生复核。')
            return redirect('accounts:pre_assessment_detail',
                            appointment_id=appointment_id)
        except PreAssessmentError as exc:
            messages.error(request, str(exc))
            return render(
                request,
                'accounts/pre_assessment.html',
                {
                    'appointment': appointment, 'report': report,
                    'form': raw, 'state': state, 'error': str(exc),
                    'doctor_name': doctor_name,
                    'first_question': GUIDE_TOPICS[0][2],
                    'qa_seed': request.session.get(_pre_qa_key(appointment_id), []),
                })

    # GET：已有报告时回填原话，便于患者核对后修改
    form = {}
    if report:
        for key in raw_fields:
            value = getattr(report, key)
            form[key] = '' if value == MISSING else (value or '')

    return render(
        request,
        'accounts/pre_assessment.html',
        {
            'appointment': appointment, 'report': report,
            'form': form, 'state': state, 'error': None,
            'doctor_name': doctor_name,
            'first_question': GUIDE_TOPICS[0][2],
            'qa_seed': request.session.get(_pre_qa_key(appointment_id), []),
        }
    )


@require_http_methods(['POST'])
def pre_assessment_chat_view(request, appointment_id):
    """多轮预问诊逐轮接口（JSON）。

    - action=answer：存患者回答，返回后端动态生成的下一问（模型优先，规则兜底）；
    - action=finish：把整段对话抽取为四段病史并落库，返回报告详情地址；
    - action=reset：清空本轮进行中的会话。
    问答过程只存 session，不写操作日志（日志不记录病情原文）。
    """
    patient = _current_patient(request)
    if not patient:
        return JsonResponse({'ok': False, 'error': '登录已失效，请重新登录。'}, status=401)

    appointment = _my_appointment(patient, appointment_id)
    if not appointment:
        return JsonResponse({'ok': False, 'error': '预约不存在或无权操作。'}, status=404)

    report = get_my_report(patient.patient_id, appointment_id)
    state = _pre_report_state(appointment, report)
    if not state['can_edit']:
        return JsonResponse({'ok': False, 'error': '当前预约状态不能填写或修改预问诊。'},
                            status=403)

    try:
        payload = json.loads(request.body.decode('utf-8') or '{}')
    except (json.JSONDecodeError, UnicodeDecodeError):
        payload = request.POST

    action = (payload.get('action') or 'answer').strip()
    key = _pre_qa_key(appointment_id)

    if action == 'reset':
        request.session.pop(key, None)
        return JsonResponse({'ok': True})

    if action == 'finish':
        qa = request.session.get(key, [])
        try:
            submit_chat(patient.patient_id, appointment_id, qa)
        except PreAssessmentError as exc:
            return JsonResponse({'ok': False, 'error': str(exc)}, status=400)
        request.session.pop(key, None)
        return JsonResponse({
            'ok': True,
            'redirect': reverse('accounts:pre_assessment_detail',
                                args=[appointment_id]),
        })

    message = (payload.get('message') or '').strip()
    if not message:
        return JsonResponse({'ok': False, 'error': '请输入内容后再发送。'}, status=400)
    if len(message) > 2000:
        return JsonResponse({'ok': False, 'error': '单次描述请控制在 2000 字以内。'},
                            status=400)

    qa = request.session.get(key, [])
    if not qa:
        # 首轮补回落库的第一问，保证问答历史完整
        qa.append({'role': 'AI', 'text': GUIDE_TOPICS[0][2]})
    qa.append({'role': '患者', 'text': message})
    patient_turns = sum(1 for item in qa if item.get('role') == '患者')

    done = False
    if patient_turns >= MAX_GUIDE_ROUNDS:
        reply = GUIDE_FINISH_TEXT
        done = True
    else:
        nxt = next_guide_question(qa)
        question = (nxt.get('question') or '').strip()
        if nxt.get('done') or not question:
            reply = GUIDE_FINISH_TEXT
            done = True
        else:
            reply = question

    # 收尾提示作为最后一条 AI 消息入会话，刷新后仍能看到
    if not (qa and qa[-1].get('role') == 'AI' and qa[-1].get('text') == reply):
        qa.append({'role': 'AI', 'text': reply})

    request.session[key] = qa
    request.session.modified = True
    return JsonResponse({
        'ok': True,
        'reply': reply,
        'done': done,
        'rounds': patient_turns,
        'max_rounds': MAX_GUIDE_ROUNDS,
    })


def pre_assessment_detail_view(request, appointment_id):
    """查看本人预约的预问诊报告（含结构化病史、摘要与复核状态）。"""
    patient = _current_patient(request)
    if not patient:
        return redirect('accounts:login')

    appointment = _my_appointment(patient, appointment_id)
    if not appointment:
        messages.error(request, '预约不存在或无权操作')
        return redirect('accounts:dashboard')

    report = get_my_report(patient.patient_id, appointment_id)
    state = _pre_report_state(appointment, report)

    meta = None
    if report and report.structured_report:
        try:
            meta = json.loads(report.structured_report)
        except (json.JSONDecodeError, TypeError):
            meta = None

    return render(
        request,
        'accounts/pre_assessment_detail.html',
        {
            'appointment': appointment, 'report': report,
            'meta': meta, 'state': state,
            'doctor_name': _user_name(appointment.doctor_id),
        }
    )
