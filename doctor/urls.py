"""医生端路由（app_name = 'doctor'，主路由挂在 /doctor/ 前缀下）。

登录沿用 accounts 统一职工入口 accounts:staff_login(role='doctor')，
本文件不提供医生端独立登录页；入口名保持 dashboard。
"""

from django.urls import path

from . import views

app_name = 'doctor'

urlpatterns = [
    # 工作台（登录后由 accounts:staff_login 重定向到此）
    path('', views.workbench, name='dashboard'),
    # 个人中心
    path('profile/', views.profile, name='profile'),
]
