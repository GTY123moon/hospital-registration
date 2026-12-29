# -*- coding: utf-8 -*-
"""身份证号跨角色唯一性校验。

患者表和医生表各自有数据库唯一索引；业务注册/管理员编辑时还需要拦截
“同一个身份证同时登记为患者和医生”的情况。数据库触发器负责最终一致性，
本模块负责在表单层给出可读错误。
"""
from core.models import Doctor, Patient

ROLE_PATIENT = 1
ROLE_DOCTOR = 2


def find_id_card_owner(id_card, exclude_role=None, exclude_id=None):
    """返回身份证当前占用方 (role, owner_id)；未占用返回 None。

    exclude_role/exclude_id 用于编辑场景排除当前正在保存的本人档案。
    """
    value = (id_card or '').strip().upper()
    if not value:
        return None

    patient_qs = Patient.objects.filter(id_card_no=value)
    if exclude_role == ROLE_PATIENT and exclude_id is not None:
        patient_qs = patient_qs.exclude(patient_id=exclude_id)
    patient_id = patient_qs.values_list('patient_id', flat=True).first()
    if patient_id is not None:
        return ROLE_PATIENT, patient_id

    doctor_qs = Doctor.objects.filter(id_card_no=value)
    if exclude_role == ROLE_DOCTOR and exclude_id is not None:
        doctor_qs = doctor_qs.exclude(doctor_id=exclude_id)
    doctor_id = doctor_qs.values_list('doctor_id', flat=True).first()
    if doctor_id is not None:
        return ROLE_DOCTOR, doctor_id

    return None


def duplicate_id_card_message(id_card, current_role=None, exclude_id=None):
    """表单可直接展示的重复提示；无重复时返回 None。"""
    owner = find_id_card_owner(
        id_card, exclude_role=current_role, exclude_id=exclude_id
    )
    if owner is None:
        return None

    owner_role, _owner_id = owner
    if owner_role == ROLE_PATIENT:
        if current_role == ROLE_PATIENT:
            return '该身份证号已被患者账号登记，不能重复注册。'
        return '该身份证号已登记为患者账号，不能再登记为医生账号。'
    if current_role == ROLE_DOCTOR:
        return '该身份证号已被医生账号登记，不能重复注册。'
    return '该身份证号已登记为医生账号，不能再登记为患者账号。'
