"""医生端路由（app_name = 'doctor'，主路由挂在 /doctor/ 前缀下）。

登录沿用 accounts 统一职工入口 accounts:staff_login(role='doctor')，
本文件不提供医生端独立登录页；入口名保持 dashboard。
"""

from django.urls import path

from . import message_views, register, views

app_name = 'doctor'

urlpatterns = [
    # 医生自主注册（未登录可访问，注册后即可用工作账号登录）
    path('register/', register.register, name='register'),
    # 工作台（登录后由 accounts:staff_login 重定向到此）
    path('', views.workbench, name='dashboard'),
    # 注册复核：被驳回的医生重新提交，回到待审核
    path('audit/reapply/', views.audit_reapply, name='audit_reapply'),
    # 预约患者：今日/后续/历史/取消/爽约，筛选 + 分页
    path('patients/', views.patients, name='patients'),
    # 预问诊复核列表：待复核/已采纳/已修正/已否决
    path('reviews/', views.review_list, name='reviews'),
    # 我的排班：本人出诊场次与号源
    path('schedule/', views.schedule, name='schedule'),
    # 站内消息：停诊 / 恢复出诊等通知
    path('messages/', message_views.messages, name='messages'),
    # 接诊详情：患者档案 + 预问诊摘要 + 医生本人复核结论
    path('appointments/<int:appointment_id>/', views.appointment_detail,
         name='appointment_detail'),
    # 复核结论提交：已采纳 / 已修正 / 已否决
    path('appointments/<int:appointment_id>/review/', views.appointment_review,
         name='appointment_review'),
    # 标记已就诊：医生本人把待接诊的预约推进到「已就诊」
    path('appointments/<int:appointment_id>/visited/', views.appointment_mark_done,
         name='appointment_mark_done'),
    # 标记爽约：就诊日已到/已过且仍待接诊的预约
    path('appointments/<int:appointment_id>/noshow/', views.appointment_mark_noshow,
         name='appointment_mark_noshow'),
    # 个人中心 / 修改密码
    path('profile/', views.profile, name='profile'),
    path('profile/password/', views.change_password, name='change_password'),
]
