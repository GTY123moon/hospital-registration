from django.urls import path

from . import (
    appointment_views, department_views, doctor_audit_views,
    schedule_views, views,
)

app_name = 'adminpanel'

urlpatterns = [
    # 首页概览
    path('', views.dashboard, name='dashboard'),

    # 日志审计
    path('logs/', views.log_list, name='log_list'),
    path('logs/<int:log_id>/', views.log_detail, name='log_detail'),

    # 账号管理：只做查看、改资料、停用启用；账号由患者与医师自助注册，不设代建入口
    path('accounts/', views.account_list, name='account_list'),
    path('accounts/<int:user_id>/edit/', views.account_edit, name='account_edit'),
    path('accounts/<int:user_id>/toggle/', views.account_toggle, name='account_toggle'),
    path('password/', views.change_password, name='change_password'),

    # 科室设置
    path('departments/', department_views.department_list, name='department_list'),
    path('departments/add/', department_views.department_create, name='department_add'),
    path('departments/<int:dept_id>/edit/',
         department_views.department_edit, name='department_edit'),
    path('departments/<int:dept_id>/toggle/',
         department_views.department_toggle, name='department_toggle'),

    # 医生注册审核 —— 成员2，视图在 adminpanel/doctor_audit_views.py
    path('doctor-audit/', doctor_audit_views.doctor_audit_list, name='doctor_audit'),
    path('doctor-audit/<int:doctor_id>/approve/',
         doctor_audit_views.doctor_audit_approve, name='doctor_audit_approve'),
    path('doctor-audit/<int:doctor_id>/reject/',
         doctor_audit_views.doctor_audit_reject, name='doctor_audit_reject'),

    # 履约质量与号源利用统计
    path('stats/', views.workload, name='workload'),

    # 号源（排班）管理 —— 成员3，视图在 adminpanel/schedule_views.py
    path('schedule/', schedule_views.schedule_list, name='schedule_list'),
    path('schedule/add/', schedule_views.schedule_create, name='schedule_add'),
    path('schedule/<int:slot_id>/edit/', schedule_views.schedule_edit, name='schedule_edit'),
    path('schedule/<int:slot_id>/stop/', schedule_views.schedule_stop, name='schedule_stop'),
    path('schedule/<int:slot_id>/resume/', schedule_views.schedule_resume, name='schedule_resume'),

    # 预约单管理 —— 成员3，视图在 adminpanel/appointment_views.py
    path('appointments/', appointment_views.appointment_list, name='appointment_list'),
    path('appointments/<int:appointment_id>/',
         appointment_views.appointment_detail, name='appointment_detail'),
    path('appointments/<int:appointment_id>/cancel/',
         appointment_views.appointment_action, {'mode': 'cancel'}, name='appointment_cancel'),
    path('appointments/<int:appointment_id>/change/',
         appointment_views.appointment_action, {'mode': 'change'}, name='appointment_change'),
]
