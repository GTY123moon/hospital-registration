"""管理员科室设置：列表检索、新增、编辑、启停与科室业务量查看。

有医生 / 排班 / 预约引用的科室只允许停用，不提供物理删除，避免破坏历史业务快照。
科室名称、别名和疾病关键词均实时写入 department 表；AI 推荐每次请求读取启用科室，
不持久化科室向量缓存，因此保存后下一次推荐自动使用新文本，无需重启或手动刷新缓存。
"""
from django.db import transaction
from django.db.models import Count, Q, Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone

from core.log_service import write_log
from core.models import Appointment, Department, Doctor, ScheduleSlot

from .views import _common, _paginate, admin_required


def _department_stats(dept_ids=None):
    """批量统计科室医生、排班、未来剩余号源和历史预约量。"""
    doctor_qs = Doctor.objects.all()
    slot_qs = ScheduleSlot.objects.all()
    appt_qs = Appointment.objects.all()
    if dept_ids is not None:
        doctor_qs = doctor_qs.filter(dept_id__in=dept_ids)
        slot_qs = slot_qs.filter(dept_id__in=dept_ids)
        appt_qs = appt_qs.filter(dept_id__in=dept_ids)

    doctors = {
        row['dept_id']: row
        for row in doctor_qs.values('dept_id').annotate(
            total=Count('doctor_id'),
            active=Count('doctor_id', filter=Q(work_status=1)),
        )
    }
    slots = {
        row['dept_id']: row
        for row in slot_qs.values('dept_id').annotate(
            total=Count('slot_id'),
            active=Count('slot_id', filter=Q(status=1)),
            remaining=Sum('remaining_quota', filter=Q(
                status=1, work_date__gte=timezone.localdate())),
        )
    }
    appointments = dict(
        appt_qs.values_list('dept_id').annotate(n=Count('appointment_id'))
    )
    return doctors, slots, appointments


@admin_required
def department_list(request):
    """科室列表，支持名称、别名、简介和疾病关键词搜索。"""
    keyword = request.GET.get('q', '').strip()
    status = request.GET.get('status', '').strip()

    queryset = Department.objects.all().order_by('dept_id')
    if keyword:
        queryset = queryset.filter(
            Q(dept_name__icontains=keyword)
            | Q(alias__icontains=keyword)
            | Q(description__icontains=keyword)
            | Q(disease_keywords__icontains=keyword)
        )
    if status in ('0', '1'):
        queryset = queryset.filter(status=int(status))

    page = _paginate(request, queryset, 15)
    dept_ids = [d.dept_id for d in page.object_list]
    doctors, slots, appointments = _department_stats(dept_ids)
    for dept in page.object_list:
        d = doctors.get(dept.dept_id, {})
        s = slots.get(dept.dept_id, {})
        dept.doctor_total = d.get('total', 0) or 0
        dept.doctor_active = d.get('active', 0) or 0
        dept.slot_total = s.get('total', 0) or 0
        dept.slot_active = s.get('active', 0) or 0
        dept.future_remaining = s.get('remaining', 0) or 0
        dept.appointment_total = appointments.get(dept.dept_id, 0) or 0

    ctx = _common(request, 'department')
    ctx.update({
        'page_obj': page,
        'page': page,
        'rows': page.object_list,
        'total': queryset.count(),
        'keyword': keyword,
        'status': status,
        'ok': request.GET.get('ok', ''),
        'err': request.GET.get('err', ''),
    })
    return render(request, 'adminpanel/department_list.html', ctx)


def _read_form(post):
    """读取并校验科室表单。"""
    data = {
        'dept_name': post.get('dept_name', '').strip(),
        'alias': post.get('alias', '').strip(),
        'description': post.get('description', '').strip(),
        'disease_keywords': post.get('disease_keywords', '').strip(),
        'status': 1 if post.get('status') == '1' else 0,
    }
    errors = []
    if not data['dept_name']:
        errors.append('科室名称不能为空。')
    elif len(data['dept_name']) > 50:
        errors.append('科室名称不能超过 50 个字符。')
    if len(data['alias']) > 200:
        errors.append('科室别名不能超过 200 个字符。')
    if len(data['description']) > 255:
        errors.append('科室简介不能超过 255 个字符。')
    if len(data['disease_keywords']) > 500:
        errors.append('AI 推荐关键词不能超过 500 个字符。')
    return data, errors


def _render_form(request, dept, data=None, errors=None):
    ctx = _common(request, 'department')
    ctx.update({
        'dept': dept,
        'form': data or {
            'dept_name': dept.dept_name if dept else '',
            'alias': dept.alias or '' if dept else '',
            'description': dept.description or '' if dept else '',
            'disease_keywords': dept.disease_keywords or '' if dept else '',
            'status': dept.status if dept else 1,
        },
        'errors': errors or [],
        'is_create': dept is None,
    })
    return render(request, 'adminpanel/department_form.html', ctx)


@admin_required
def department_create(request):
    """新增科室。"""
    if request.method == 'POST':
        data, errors = _read_form(request.POST)
        if Department.objects.filter(dept_name=data['dept_name']).exists():
            errors.append('已存在同名科室，请勿重复新增；可编辑原科室或使用别名。')
        if not errors:
            with transaction.atomic():
                dept = Department.objects.create(
                    dept_name=data['dept_name'],
                    alias=data['alias'] or None,
                    description=data['description'] or None,
                    disease_keywords=data['disease_keywords'] or None,
                    status=data['status'],
                    created_at=timezone.now(),
                )
                write_log(request.admin_profile.admin_id, '管理员',
                          '新增科室', 'dept', dept.dept_id)
            return redirect(reverse('adminpanel:department_list') + '?ok=created')
        return _render_form(request, None, data, errors)
    return _render_form(request, None)


@admin_required
def department_edit(request, dept_id):
    """编辑科室名称、别名、简介、关键词和启停状态。"""
    dept = get_object_or_404(Department, pk=dept_id)
    if request.method == 'POST':
        data, errors = _read_form(request.POST)
        if Department.objects.filter(
                dept_name=data['dept_name']).exclude(pk=dept.pk).exists():
            errors.append('已存在同名科室，请更换名称。')
        if not errors:
            old_status = dept.status
            with transaction.atomic():
                dept.dept_name = data['dept_name']
                dept.alias = data['alias'] or None
                dept.description = data['description'] or None
                dept.disease_keywords = data['disease_keywords'] or None
                dept.status = data['status']
                dept.save(update_fields=[
                    'dept_name', 'alias', 'description',
                    'disease_keywords', 'status',
                ])
                action = '启用科室' if old_status == 0 and data['status'] == 1 else (
                    '停用科室' if old_status == 1 and data['status'] == 0 else '编辑科室')
                write_log(request.admin_profile.admin_id, '管理员',
                          action, 'dept', dept.dept_id)
            return redirect(reverse('adminpanel:department_list') + '?ok=saved')
        return _render_form(request, dept, data, errors)
    return _render_form(request, dept)


@admin_required
def department_toggle(request, dept_id):
    """启用 / 停用科室；有历史引用时停用而不是删除。"""
    if request.method != 'POST':
        return redirect('adminpanel:department_list')
    dept = get_object_or_404(Department, pk=dept_id)
    dept.status = 0 if dept.status == 1 else 1
    dept.save(update_fields=['status'])
    write_log(
        request.admin_profile.admin_id, '管理员',
        '停用科室' if dept.status == 0 else '启用科室',
        'dept', dept.dept_id,
    )
    return redirect(reverse('adminpanel:department_list') + '?ok=toggled')
