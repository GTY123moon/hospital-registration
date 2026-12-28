"""医生端路由（app_name = 'doctor'，主路由挂在 /doctor/ 前缀下）。

登录沿用 accounts 统一职工入口 accounts:staff_login(role='doctor')，
本文件不提供医生端独立登录页；入口名保持 dashboard。
"""

from django.urls import path

from . import register, views

app_name = 'doctor'

urlpatterns = [
    # 医生自主注册（未登录可访问，注册后即可用工作账号登录）
    path('register/', register.register, name='register'),
    # 工作台（登录后由 accounts:staff_login 重定向到此）
    path('', views.workbench, name='dashboard'),
    # 接诊详情：患者档案 + 预问诊摘要 + AI 复核建议
    path('appointments/<int:appointment_id>/', views.appointment_detail,
         name='appointment_detail'),
    # 复核结论提交：已采纳 / 已修正 / 已否决
    path('appointments/<int:appointment_id>/review/', views.appointment_review,
         name='appointment_review'),
    # 个人中心
    path('profile/', views.profile, name='profile'),
]
