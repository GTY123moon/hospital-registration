"""管理端模型映射：知识图谱与 AI 留痕（业务表由 SQL 脚本直建，managed=False）。

这四张表只服务管理员侧的“科室图谱设置”与“AI 输出审计”，因此映射放在管理端应用内，
不改动 core 公共层的模型文件；db_table 与 docs/sql/create_tables_ai.sql 完全对应。
统计视图（v_doctor_reg_stats 等）在视图层用原生 SQL 读取，不做映射。
"""
from django.db import models

from core.models import Department, Doctor, ScheduleSlot


class DeptAnchor(models.Model):
    """疾病锚点表：疾病 — 通用科室 — 本院科室，图谱中间节点，用于异构叫法消歧。"""
    anchor_id = models.BigAutoField(primary_key=True)
    disease_name = models.CharField(max_length=100, unique=True)
    generic_dept = models.CharField(max_length=50)
    dept = models.ForeignKey(Department, db_column='dept_id', on_delete=models.PROTECT)
    relation_type = models.CharField(max_length=20, default='直接对应')
    evidence = models.CharField(max_length=200, null=True, blank=True)
    status = models.SmallIntegerField(default=1, help_text='1 启用、0 停用')
    created_at = models.DateTimeField()

    class Meta:
        managed = False
        db_table = 'dept_anchor'


class SymptomTerm(models.Model):
    """症状词表：标准写法与别名指向锚点，支撑关键词通道召回。"""
    term_id = models.BigAutoField(primary_key=True)
    term_name = models.CharField(max_length=50, unique=True)
    alias = models.CharField(max_length=200, null=True, blank=True)
    term_type = models.CharField(max_length=20, default='症状')
    anchor = models.ForeignKey(DeptAnchor, db_column='anchor_id', on_delete=models.PROTECT)
    weight = models.DecimalField(max_digits=3, decimal_places=2, default=1)
    status = models.SmallIntegerField(default=1)
    created_at = models.DateTimeField()

    class Meta:
        managed = False
        db_table = 'symptom_term'


class DeptRecommendation(models.Model):
    """科室推荐留痕：一次预问诊的 Top-3 科室、分值、通道、理由与是否采纳。"""
    rec_id = models.BigAutoField(primary_key=True)
    pre_id = models.BigIntegerField()
    rank_no = models.SmallIntegerField()
    dept = models.ForeignKey(Department, db_column='dept_id', on_delete=models.PROTECT)
    score = models.DecimalField(max_digits=5, decimal_places=2)
    channel = models.CharField(max_length=20, default='融合')
    reason = models.CharField(max_length=255, null=True, blank=True)
    adopted = models.SmallIntegerField(default=0)
    created_at = models.DateTimeField()

    class Meta:
        managed = False
        db_table = 'dept_recommendation'


class SlotRecommendation(models.Model):
    """号源推荐留痕：以医师—日期—时段为单元，记录语义、充裕度、履约三项打分。"""
    rec_slot_id = models.BigAutoField(primary_key=True)
    patient_id = models.BigIntegerField(null=True, blank=True)
    symptom_text = models.CharField(max_length=255, null=True, blank=True)
    dept = models.ForeignKey(Department, db_column='dept_id', on_delete=models.PROTECT)
    doctor = models.ForeignKey(Doctor, db_column='doctor_id', on_delete=models.PROTECT)
    slot = models.ForeignKey(ScheduleSlot, db_column='slot_id', on_delete=models.PROTECT)
    score_semantic = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    score_quota = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    score_fulfillment = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    score_total = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    rank_no = models.SmallIntegerField(default=1)
    reason = models.CharField(max_length=255, null=True, blank=True)
    adopted = models.SmallIntegerField(default=0)
    created_at = models.DateTimeField()

    class Meta:
        managed = False
        db_table = 'slot_recommendation'
