from django.urls import path
from . import checkin_views, message_views, views

app_name = 'accounts'

urlpatterns = [
    # 平台入口：身份选择
    path('role/', views.role_select_view, name='role_select'),
    # 患者登录 / 注册页
    path('login/', views.login_view, name='login'),
    path('register/', views.register_view, name='register'),
    # 职工（医生 / 管理员）内部密钥登录：统一入口 + 按角色固定入口
    path('staff/', views.staff_entry_view, name='staff_entry'),
    path('staff/<str:role>/', views.staff_login_view, name='staff_login'),
    # 退出登录
    path('logout/', views.logout_view, name='logout'),
    # 患者工作台
    path('', views.dashboard_view, name='dashboard'),
    path('dashboard/', views.dashboard_view, name='dashboard_alt'),
    # 个人中心 / 健康档案 / 修改密码
    path('profile/', views.profile_view, name='profile'),
    path('profile/password/', views.change_password_view, name='change_password'),
    # 患者端逻辑删除（隐藏）已结束/已取消的历史预约
    path('appointments/<int:appointment_id>/delete/',
         views.delete_appointment_view, name='appointment_delete'),
    # 预约状态轮询（仅本人）
    path('appointments/<int:appointment_id>/status/',
         views.appointment_status_json, name='appointment_status'),
    path('appointments/<int:appointment_id>/qrcode/',
         views.appointment_qr_view, name='appointment_qr'),
    # 扫码自助取号：token 即授权凭证，无需患者登录
    path('check-in/<str:token>/', checkin_views.checkin_page, name='checkin'),
    # 预约挂号：挂号方式选择、科室列表、科室下医生与号源
    path('booking/entry/', views.booking_entry_view, name='booking_entry'),
    path('departments/', views.departments_view, name='departments'),
    path('departments/<int:dept_id>/schedules/', views.schedules_view, name='schedules'),
    # 预约确认 / 提交预约
    path('booking/<int:slot_id>/', views.booking_view, name='booking'),
    path('booking/<int:slot_id>/submit/', views.booking_submit_view, name='booking_submit'),
    # 取消预约
    path('appointments/<int:appointment_id>/cancel/', views.cancel_appointment_view, name='cancel_appointment'),
    # 修改预约（改约）
    path('appointments/<int:appointment_id>/reschedule/', views.reschedule_view, name='reschedule'),
    # 我的预约（独立页，按状态筛选）
    path('appointments/', views.appointments_view, name='appointments'),
    # 站内消息：停诊 / 恢复出诊 / 取消与改约通知
    path('messages/', message_views.messages_view, name='messages'),
    # AI 智能科室推荐
    path('ai-recommend/', views.ai_recommend_view, name='ai_recommend'),
    # AI 医生—时段推荐（第 8 项）
    path('ai-recommend/doctors/', views.ai_doctor_recommend_view, name='ai_doctor_recommend'),
    # AI 预问诊与结构化病史采集（第 10 项）
    path('appointments/<int:appointment_id>/pre-assessment/',
         views.pre_assessment_view, name='pre_assessment'),
    path('appointments/<int:appointment_id>/pre-assessment/chat/',
         views.pre_assessment_chat_view, name='pre_assessment_chat'),
    path('appointments/<int:appointment_id>/pre-assessment/detail/',
         views.pre_assessment_detail_view, name='pre_assessment_detail'),
]
