from django.urls import path

from . import views

app_name = 'adminpanel'

urlpatterns = [
    # 首页概览
    path('', views.dashboard, name='dashboard'),

    # 日志审计
    path('logs/', views.log_list, name='log_list'),
    path('logs/<int:log_id>/', views.log_detail, name='log_detail'),

    # 账号管理
    path('accounts/', views.account_list, name='account_list'),
    path('accounts/add/', views.account_form, name='account_add'),
    path('accounts/<int:user_id>/edit/', views.account_edit, name='account_edit'),
    path('accounts/<int:user_id>/toggle/', views.account_toggle, name='account_toggle'),
]
