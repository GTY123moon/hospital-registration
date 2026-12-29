"""
业务表 ORM 映射（core）。

说明：业务表已由 docs/sql/create_tables_reg.sql 在 MySQL 中建好，这里只做映射，
Meta.managed = False，Django 不会通过迁移重复创建这些表。
字段命名、枚举口径与建表脚本保持一致。
"""

from django.db import models


class SysUser(models.Model):
    """用户表：所有角色账号的基础信息。role_type: 0管理员 1患者 2医生"""
    user_id = models.BigAutoField(primary_key=True)
    name = models.CharField(max_length=100)
    phone = models.CharField(max_length=11, unique=True)
    password = models.CharField(max_length=200)
    role_type = models.SmallIntegerField()
    status = models.SmallIntegerField(default=1, help_text='帐号状态：0=停用，1=启用')
    last_login = models.DateTimeField(null=True, blank=True)

    class Meta:
        managed = False
        db_table = 'sys_user'


class Admin(models.Model):
    """管理员信息表，与 sys_user 共享主键（主键即 sys_user.user_id）。"""
    admin_id = models.BigIntegerField(primary_key=True)
    account = models.CharField(max_length=50, unique=True)
    created_at = models.DateTimeField()

    class Meta:
        managed = False
        db_table = 'admin'


class Patient(models.Model):
    """患者信息表，与 sys_user 共享主键（主键即 sys_user.user_id）。"""
    patient_id = models.BigIntegerField(primary_key=True)
    id_card_no = models.CharField(max_length=18, unique=True)
    gender = models.CharField(max_length=20, null=True, blank=True)
    age = models.IntegerField(null=True, blank=True)
    allergy = models.CharField(max_length=500, null=True, blank=True)
    address = models.CharField(max_length=200, null=True, blank=True)
    medical_history = models.CharField(max_length=500, null=True, blank=True,
                                       help_text='既往病史/慢性病症')
    medical_no = models.CharField(max_length=30, unique=True)
    created_at = models.DateTimeField()

    class Meta:
        managed = False
        db_table = 'patient'


class Department(models.Model):
    """科室表：科室名、别名同义词、擅长描述与疾病关键词。"""
    dept_id = models.BigAutoField(primary_key=True)
    dept_name = models.CharField(max_length=50)
    alias = models.CharField(max_length=200, null=True, blank=True,
                             help_text='别名同义词，逗号分隔')
    description = models.CharField(max_length=255, null=True, blank=True)
    disease_keywords = models.CharField(max_length=500, null=True, blank=True,
                                        help_text='疾病关键词，供 AI 科室召回')
    status = models.SmallIntegerField(default=1, help_text='1=正常，0=停诊')
    created_at = models.DateTimeField()

    class Meta:
        managed = False
        db_table = 'department'


class Doctor(models.Model):
    """医生信息表，与 sys_user 共享主键（主键即 sys_user.user_id）。"""
    doctor_id = models.BigIntegerField(primary_key=True)
    id_card_no = models.CharField(max_length=18, unique=True, null=True, blank=True)
    dept = models.ForeignKey(Department, db_column='dept_id', on_delete=models.PROTECT)
    title = models.CharField(max_length=50, null=True, blank=True)
    skill = models.CharField(max_length=200, null=True, blank=True)
    work_status = models.SmallIntegerField(default=0)
    gender = models.CharField(max_length=20, null=True, blank=True)
    is_expert = models.SmallIntegerField(default=0, help_text='0=普通，1=专家')
    audit_status = models.CharField(
        max_length=10, default='已通过',
        help_text='注册审核状态：待审核/已通过/已驳回；仅已通过可被排班、可接诊')
    audit_note = models.CharField(
        max_length=200, null=True, blank=True, help_text='管理员驳回理由')

    class Meta:
        managed = False
        db_table = 'doctor'


class ScheduleSlot(models.Model):
    """号源时段表：医生-日期-时段的号源与剩余数量。"""
    slot_id = models.BigAutoField(primary_key=True)
    doctor = models.ForeignKey(Doctor, db_column='doctor_id', on_delete=models.PROTECT)
    dept = models.ForeignKey(Department, db_column='dept_id', on_delete=models.PROTECT)
    work_date = models.DateField()
    period = models.CharField(max_length=20, help_text='上午/下午或 HH:MM-HH:MM')
    reg_type = models.CharField(max_length=10, default='普通', help_text='普通/专家')
    total_quota = models.IntegerField()
    booked_qty = models.IntegerField(default=0)
    remaining_quota = models.IntegerField()
    fee = models.DecimalField(max_digits=8, decimal_places=2, default=0)
    status = models.SmallIntegerField(default=1, help_text='1=可约，0=停诊')
    created_at = models.DateTimeField()

    class Meta:
        managed = False
        db_table = 'schedule_slot'


class Appointment(models.Model):
    """预约单表：挂号记录与状态流转（预约/已取号/已就诊/已取消/爽约）。"""
    appointment_id = models.BigAutoField(primary_key=True)
    order_no = models.CharField(max_length=32)
    patient = models.ForeignKey(Patient, db_column='patient_id', on_delete=models.PROTECT)
    doctor = models.ForeignKey(Doctor, db_column='doctor_id', on_delete=models.PROTECT)
    dept = models.ForeignKey(Department, db_column='dept_id', on_delete=models.PROTECT)
    slot = models.ForeignKey(ScheduleSlot, db_column='slot_id', on_delete=models.PROTECT)
    visit_date = models.DateField()
    period = models.CharField(max_length=20)
    reg_type = models.CharField(max_length=10)
    queue_no = models.IntegerField(null=True, blank=True)
    fee = models.DecimalField(max_digits=8, decimal_places=2, default=0)
    status = models.CharField(max_length=20, default='预约')
    cancel_time = models.DateTimeField(null=True, blank=True)
    checkin_time = models.DateTimeField(null=True, blank=True,
                                        help_text='患者扫码自助取号时间')
    patient_deleted_at = models.DateTimeField(
        null=True, blank=True,
        help_text='患者端逻辑删除/隐藏时间；管理员与医生侧仍保留记录')
    created_at = models.DateTimeField()

    class Meta:
        managed = False
        db_table = 'appointment'


class PreAssessment(models.Model):
    """AI 预问诊表：结构化病史，与预约单一对一。"""
    pre_id = models.BigAutoField(primary_key=True)
    appointment = models.OneToOneField(Appointment, db_column='appointment_id',
                                       on_delete=models.PROTECT)
    chief_complaint = models.TextField(null=True, blank=True)
    present_illness = models.TextField(null=True, blank=True)
    allergy_history = models.TextField(null=True, blank=True)
    past_history = models.TextField(null=True, blank=True)
    matched_dept = models.CharField(max_length=100, null=True, blank=True)
    risk_level = models.CharField(max_length=20, default='中低危')
    ai_summary = models.TextField(null=True, blank=True)
    structured_report = models.TextField(null=True, blank=True)
    review_result = models.CharField(max_length=20, null=True, blank=True)
    review_comment = models.TextField(null=True, blank=True)
    created_at = models.DateTimeField()

    class Meta:
        managed = False
        db_table = 'pre_assessment'


class OperationLog(models.Model):
    """操作日志表：关键动作留痕，按日志号可回溯。"""
    log_id = models.BigAutoField(primary_key=True)
    operator_id = models.BigIntegerField()
    operator_type = models.CharField(max_length=20)
    action = models.CharField(max_length=20)
    target_type = models.CharField(max_length=20, null=True, blank=True)
    target_id = models.BigIntegerField(null=True, blank=True)
    created_at = models.DateTimeField()

    class Meta:
        managed = False
        db_table = 'operation_log'


class SysMessage(models.Model):
    """站内消息表：管理端停诊、恢复出诊、代取消与代改约等动作，
    向当事医生与患者的「消息」页推送通知；接收人读后置 is_read=1。"""
    message_id = models.BigAutoField(primary_key=True)
    user_id = models.BigIntegerField(help_text='接收人，对应 sys_user.user_id')
    role_type = models.SmallIntegerField(default=1, help_text='0管理员 1患者 2医生')
    category = models.CharField(max_length=20, default='系统通知')
    title = models.CharField(max_length=100)
    content = models.CharField(max_length=500)
    ref_type = models.CharField(max_length=20, null=True, blank=True)
    ref_id = models.BigIntegerField(null=True, blank=True)
    is_read = models.SmallIntegerField(default=0)
    created_at = models.DateTimeField()

    class Meta:
        managed = False
        db_table = 'sys_message'
