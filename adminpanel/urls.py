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

    # 科室知识图谱（第 7 项智能排序的锚点与症状词维护）
    path('kg/', views.kg_list, name='kg_list'),
    path('kg/anchors/add/', views.anchor_form, name='anchor_add'),
    path('kg/anchors/<int:anchor_id>/edit/', views.anchor_form, name='anchor_edit'),
    path('kg/anchors/<int:anchor_id>/toggle/', views.anchor_toggle, name='anchor_toggle'),
    path('kg/terms/add/', views.term_form, name='term_add'),
    path('kg/terms/<int:term_id>/edit/', views.term_form, name='term_edit'),
    path('kg/terms/<int:term_id>/toggle/', views.term_toggle, name='term_toggle'),

    # AI 输出审计（推荐留痕与预问诊记录）
    path('ai/', views.ai_records, name='ai_records'),
    path('ai/pre/<int:pre_id>/', views.pre_detail, name='pre_detail'),

    # 履约质量与号源利用统计
    path('stats/', views.workload, name='workload'),
]
