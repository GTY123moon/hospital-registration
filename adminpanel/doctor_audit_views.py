"""管理端：医生自助注册审核（成员2 模块，独立成文件，不动成员3/4 的视图）。

背景：医生可在 /doctor/register/ 自助注册账号，注册后 sys_user.status=0（停用）但可登录；
必须由管理员在本模块审核通过后才启用。口径与 doctor/views.py、adminpanel/schedule_views.py 一致：
    - 待审核：doctor.audit_status='待审核'，work_status=0，账号停用、可登录但只能看审核状态与消息；
    - 已通过：audit_status='已通过'，work_status=1，sys_user.status=1（启用）→ 可排班、可正常接诊，
      审核动作同时给该医生发一条「审核通知」站内消息；
    - 已驳回：audit_status='已驳回' + audit_note，sys_user.status=0（停用），同样发「审核通知」
      写明驳回理由；医生仍可登录看消息与理由，资料修正后由管理员在本页重新「通过」即可恢复。

所有写操作：admin_required + POST + CSRF，并写 operation_log。
"""

from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render, reverse

from core.log_service import write_log
from core.message_service import notify_audit_result
from core.models import Department, Doctor, SysUser

from .paging import paginate
from .views import _common, admin_required, _names

AUDIT_PENDING = '待审核'
AUDIT_PASSED = '已通过'
AUDIT_REJECTED = '已驳回'

# 页签：key -> 审核状态（None 表示全部）
AUDIT_TABS = [
    ('pending', '待审核', AUDIT_PENDING),
    ('passed', '已通过', AUDIT_PASSED),
    ('rejected', '已驳回', AUDIT_REJECTED),
    ('all', '全部医生', None),
]
AUDIT_BADGE = {
    AUDIT_PENDING: 'badge-orange',
    AUDIT_PASSED: 'badge-green',
    AUDIT_REJECTED: 'badge-red',
}
WORK_STATUS_TEXT = {0: '离线', 1: '在线', 2: '忙碌'}


def _audit_rows(doctors):
    """批量补姓名、科室与展示字段，避免逐行查询。"""
    ids = [d.doctor_id for d in doctors]
    names = _names(ids)
    depts = dict(Department.objects.values_list('dept_id', 'dept_name'))
    accounts = dict(SysUser.objects.filter(
        user_id__in=ids).values_list('user_id', 'phone'))
    login_state = dict(SysUser.objects.filter(
        user_id__in=ids).values_list('user_id', 'status'))
    rows = []
    for d in doctors:
        state = d.audit_status or AUDIT_PASSED
        rows.append({
            'doctor_id': d.doctor_id,
            'name': names.get(d.doctor_id, '医生%d' % d.doctor_id),
            'phone': accounts.get(d.doctor_id, '—'),
            'dept_name': depts.get(d.dept_id, '未分配科室'),
            'title': d.title or '—',
            'skill': d.skill or '—',
            'is_expert': d.is_expert == 1,
            'work_status': WORK_STATUS_TEXT.get(d.work_status, '离线'),
            'audit_status': state,
            'badge': AUDIT_BADGE.get(state, 'badge-gray'),
            'note': d.audit_note or '',
            'login_ok': login_state.get(d.doctor_id, 1) == 1,
        })
    return rows


@admin_required
def doctor_audit_list(request):
    """审核列表：默认停在「待审核」，通过/驳回后原地刷新。"""
    tab = request.GET.get('tab', 'pending')
    tab_map = {key: state for key, _, state in AUDIT_TABS}
    if tab not in tab_map:
        tab = 'pending'
    state = tab_map[tab]
    keyword = request.GET.get('q', '').strip()

    qs = Doctor.objects.all()
    if state:
        qs = qs.filter(audit_status=state)
    if keyword:
        matched = [u.user_id for u in SysUser.objects.filter(
            name__icontains=keyword, role_type=2)]
        matched += [u.user_id for u in SysUser.objects.filter(
            phone__icontains=keyword, role_type=2)]
        qs = qs.filter(doctor_id__in=matched)

    # 待审核优先、新注册优先
    order = ['audit_status', '-doctor_id'] if not state else ['-doctor_id']
    page_obj = paginate(request, qs.order_by(*order), page_size=20)
    rows = _audit_rows(list(page_obj.object_list))

    counts = {
        'pending': Doctor.objects.filter(audit_status=AUDIT_PENDING).count(),
        'passed': Doctor.objects.filter(audit_status=AUDIT_PASSED).count(),
        'rejected': Doctor.objects.filter(audit_status=AUDIT_REJECTED).count(),
        'all': Doctor.objects.count(),
    }
    tabs = [(key, label, counts[key]) for key, label, _ in AUDIT_TABS]

    ctx = _common(request, 'doctor_audit')
    ctx.update({
        'rows': rows,
        'page_obj': page_obj,
        'tab': tab,
        'tabs': tabs,
        'counts': counts,
        'keyword': keyword,
        'ok': request.GET.get('ok', ''),
        'err': request.GET.get('err', ''),
    })
    return render(request, 'adminpanel/doctor_audit.html', ctx)


def _redirect_back(request, tab, key, value):
    """回到原页签并带上一次性提示（不改请求方式，保持 POST → 302 语义）。"""
    url = reverse('adminpanel:doctor_audit')
    params = ['tab=%s' % tab, '%s=%s' % (key, value)]
    if request.POST.get('q'):
        params.append('q=%s' % request.POST.get('q'))
    return redirect(url + '?' + '&'.join(params))


@admin_required
def doctor_audit_approve(request, doctor_id):
    """审核通过：可排班、可接诊。"""
    doctor = get_object_or_404(Doctor, pk=doctor_id)
    if request.method != 'POST':
        return redirect(reverse('adminpanel:doctor_audit'))
    tab = request.POST.get('tab', 'pending')
    user = SysUser.objects.filter(pk=doctor_id).first()

    with transaction.atomic():
        Doctor.objects.filter(pk=doctor_id).update(
            audit_status=AUDIT_PASSED, audit_note=None,
            work_status=1 if doctor.work_status == 0 else doctor.work_status)
        if user and user.status != 1:
            # 审核通过 = 账号由停用改为启用
            user.status = 1
            user.save(update_fields=['status'])
        write_log(request.admin_profile.admin_id, '管理员', '医生审核通过',
                  target_type='doctor', target_id=doctor_id)
        # 站内消息：告知医生审核已通过、账号已启用
        dept_name = (Department.objects.filter(dept_id=doctor.dept_id)
                     .values_list('dept_name', flat=True).first() or '')
        notify_audit_result(doctor_id, True, dept_name=dept_name)
    return _redirect_back(request, tab, 'ok', 'approved')


@admin_required
def doctor_audit_reject(request, doctor_id):
    """审核驳回：记录理由并禁止登录，资料修正后可再通过。"""
    doctor = get_object_or_404(Doctor, pk=doctor_id)
    if request.method != 'POST':
        return redirect(reverse('adminpanel:doctor_audit'))
    tab = request.POST.get('tab', 'pending')
    note = request.POST.get('note', '').strip()[:200]
    if not note:
        return _redirect_back(request, tab, 'err', 'note')
    user = SysUser.objects.filter(pk=doctor_id).first()

    with transaction.atomic():
        Doctor.objects.filter(pk=doctor_id).update(
            audit_status=AUDIT_REJECTED, audit_note=note, work_status=0)
        if user and user.status == 1:
            user.status = 0
            user.save(update_fields=['status'])
        write_log(request.admin_profile.admin_id, '管理员', '医生审核驳回',
                  target_type='doctor', target_id=doctor_id)
        # 站内消息：告知驳回理由（账号保持停用，医生仍可登录查看）
        notify_audit_result(doctor_id, False, note=note)
    return _redirect_back(request, tab, 'ok', 'rejected')
