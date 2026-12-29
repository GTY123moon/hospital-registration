"""医生端自主注册（不走管理员开通，注册后需管理员审核）。

口径与管理端开通账号（adminpanel._read_doctor_form / account_form）保持一致：
- 工作账号 8 位数字且首位为 2（如 20000015），全局唯一；
- 内部密钥至少 6 位，明文存储，与现有账号一致；
- 必须选择启用中的科室。

审核口径（本轮调整）：
- 注册成功 = 建 sys_user 时 status = 0（停用），医生可登录但只能停在审核状态页看进度、
  看站内消息；doctor.audit_status = 待审核、work_status = 0（离线）；
- 待审核/已驳回期间：不能排班（管理端排班表单选不到）、工作台只显示审核状态，不能接诊；
- 管理员在「医生审核」页通过后：audit_status = 已通过、work_status = 1、sys_user.status = 1
  （启用），并给该医生发一条「审核通知」站内消息；
- 驳回时写入 audit_note，保持 sys_user.status = 0（停用），同样发一条「审核通知」消息
  写清驳回理由；医生可登录看消息与理由，资料修正后联系管理员重新审核。

与管理员开通的差异：
- 号别（is_expert）默认普通，专家号别由管理员核定，避免自助抬高挂号费口径；
- 不产生号源，需管理员在排班中安排出诊后，患者才可能约到该医生。

独立成文件（不并进 doctor/views.py），便于单独维护注册流程。
"""

from django.db import IntegrityError, transaction
from django.shortcuts import redirect, render, reverse

from core.log_service import write_log
from core.models import Department, Doctor, SysUser
from core.account_security import (
    validate_account, validate_password_strength, validate_id_card,
    hash_password,
)
from core.identity_service import duplicate_id_card_message

ROLE_DOCTOR = 2
TITLE_CHOICES = ('主任医师', '副主任医师', '主治医师', '住院医师', '医师')
GENDER_CHOICES = ('男', '女', '其他')


def _department_choices():
    """注册可选科室：只列启用中的科室，停诊科室不出现。"""
    return list(Department.objects.filter(status=1).order_by('dept_id'))


def _read_form(post):
    """读取并校验注册表单，返回 (清洗后的数据, 错误列表)。"""
    name = post.get('name', '').strip()
    phone = post.get('phone', '').strip()
    password = post.get('password', '')
    password2 = post.get('password2', '')
    dept_id = post.get('dept_id', '').strip()
    title = post.get('title', '').strip()
    skill = post.get('skill', '').strip()
    gender = post.get('gender', '').strip()
    id_card = post.get('id_card', '').strip().upper()

    errors = []
    if not name:
        errors.append('请填写姓名')
    elif len(name) > 100:
        errors.append('姓名不要超过 100 字')

    account_error = validate_account(ROLE_DOCTOR, phone)
    if account_error:
        errors.append(account_error)
    elif SysUser.objects.filter(phone=phone).exists():
        errors.append('工作账号 %s 已被占用，请换一个' % phone)

    password_error = validate_password_strength(password)
    if password_error:
        errors.append(password_error)
    elif len(password) > 200:
        errors.append('密码过长')
    elif password != password2:
        errors.append('两次输入的密码不一致')

    if not dept_id.isdigit():
        errors.append('请选择所属科室')
    elif not Department.objects.filter(dept_id=int(dept_id), status=1).exists():
        errors.append('所选科室不存在或已停诊，请重新选择')

    id_ok, id_error, id_card = validate_id_card(id_card)
    if not id_ok:
        errors.append(id_error)
    else:
        duplicate_message = duplicate_id_card_message(id_card, current_role=2)
        if duplicate_message:
            errors.append(duplicate_message)

    if len(title) > 50:
        errors.append('职称不要超过 50 字')
    if len(skill) > 200:
        errors.append('擅长方向不要超过 200 字')
    if gender and gender not in GENDER_CHOICES:
        gender = ''

    return {
        'name': name,
        'phone': phone,
        'password': password,
        'dept_id': int(dept_id) if dept_id.isdigit() else None,
        'title': title or None,
        'skill': skill or None,
        'gender': gender or None,
        'id_card': id_card or None,
    }, errors


def register(request):
    """医生自主注册页：填资料 → 建 sys_user(role=2) + doctor 档案 → 回登录页。"""
    form = {
        'name': '', 'phone': '', 'dept_id': '', 'title': '',
        'skill': '', 'gender': '', 'id_card': '',
    }
    errors = []

    if request.method == 'POST':
        data, errors = _read_form(request.POST)
        form = {
            'name': request.POST.get('name', ''),
            'phone': request.POST.get('phone', ''),
            'dept_id': request.POST.get('dept_id', ''),
            'title': request.POST.get('title', ''),
            'skill': request.POST.get('skill', ''),
            'gender': request.POST.get('gender', ''),
            'id_card': request.POST.get('id_card', ''),
        }
        if not errors:
            try:
                with transaction.atomic():
                    user = SysUser.objects.create(
                        name=data['name'], phone=data['phone'],
                        password=hash_password(data['password']),
                        role_type=ROLE_DOCTOR,
                        # 注册后默认「停用」，等管理员审核通过才启用；停用期间仍可登录看审核状态
                        status=0)
                    Doctor.objects.create(
                        doctor_id=user.user_id, dept_id=data['dept_id'],
                        id_card_no=data['id_card'],
                        title=data['title'], skill=data['skill'],
                        gender=data['gender'], work_status=0, is_expert=0,
                        audit_status='待审核')
                    write_log(user.user_id, '医生', '注册',
                              target_type='doctor', target_id=user.user_id)
            except IntegrityError:
                errors.append('注册失败：工作账号或身份证号可能已被占用，请核对后重试')
            else:
                return redirect(
                    reverse('accounts:staff_login', args=['doctor'])
                    + '?registered=1&pending=1')

    return render(request, 'doctor/register.html', {
        'form': form,
        'errors': errors,
        'departments': _department_choices(),
        'title_choices': TITLE_CHOICES,
        'gender_choices': GENDER_CHOICES,
    })
