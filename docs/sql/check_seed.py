# -*- coding: utf-8 -*-
"""校验本机库演示数据的账号段位、号源计数、预约唯一与外键关联是否自洽。"""
import os, sys
from collections import Counter, defaultdict

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO)
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'medical_platform.settings')
import django
django.setup()

from core.models import SysUser, Department, Doctor, Patient, ScheduleSlot, Appointment, PreAssessment

OCCUPIED = {'预约', '已取号', '已就诊', '爽约'}
errors = []

# 1. 账号段位与角色
users = list(SysUser.objects.all())
patients = [u.phone for u in users if u.role_type == 1]
doctors = [u.phone for u in users if u.role_type == 2]
admins = [u.phone for u in users if u.role_type == 0]

def check_range(phones, base, n, label):
    expect = [str(base + i) for i in range(n)]
    if sorted(phones) != sorted(expect):
        errors.append('%s账号段位不符: 实际 %s' % (label, sorted(phones)))

check_range(patients, 10000001, len(patients), '患者')
check_range(doctors, 20000001, len(doctors), '医生')
if sorted(admins) != ['30000001']:
    errors.append('管理员账号不符: %s' % sorted(admins))
print('科室 %d，医生 %d，患者 %d，管理员 %d' % (
    Department.objects.count(), Doctor.objects.count(), Patient.objects.count(), len(admins)))

# 身份证/病历号唯一
ids = list(Patient.objects.values_list('id_card_no', flat=True))
mnos = list(Patient.objects.values_list('medical_no', flat=True))
if len(ids) != len(set(ids)): errors.append('身份证号重复')
if len(mnos) != len(set(mnos)): errors.append('病历号重复')

# 2. 号源计数与预约占用
slots = {s.slot_id: s for s in ScheduleSlot.objects.all()}
appts = list(Appointment.objects.all())
by_slot = defaultdict(list)
for a in appts:
    by_slot[a.slot_id].append(a)

for sid, s in slots.items():
    mine = by_slot.get(sid, [])
    occ = [a for a in mine if a.status in OCCUPIED]
    if s.booked_qty != len(occ):
        errors.append('号源 %s booked=%d 实际有效预约 %d' % (sid, s.booked_qty, len(occ)))
    if s.remaining_quota != s.total_quota - s.booked_qty:
        errors.append('号源 %s 余量不一致' % sid)
    # 同患者同号源唯一有效
    occ_pats = [a.patient_id for a in occ]
    if len(occ_pats) != len(set(occ_pats)):
        errors.append('号源 %s 同一患者重复占号' % sid)
    # 排队号从 1 连续
    qns = sorted(a.queue_no for a in mine)
    if qns != list(range(1, len(mine) + 1)):
        errors.append('号源 %s 排队号不连续: %s' % (sid, qns))

# 3. 外键关联完整性
for a in appts:
    if a.patient_id not in {p.patient_id for p in Patient.objects.all()}:
        errors.append('预约 %s 患者不存在' % a.order_no)
    if a.doctor_id not in {d.doctor_id for d in Doctor.objects.all()}:
        errors.append('预约 %s 医生不存在' % a.order_no)
    if a.dept_id not in {d.dept_id for d in Department.objects.all()}:
        errors.append('预约 %s 科室不存在' % a.order_no)
    if a.slot_id not in slots:
        errors.append('预约 %s 号源不存在' % a.order_no)

# 4. 预问诊一一对应有效预约
valid = [a for a in appts if a.status in ('预约', '已取号', '已就诊')]
pres = list(PreAssessment.objects.all())
if len(pres) != len(valid):
    errors.append('预问诊 %d 与有效预约 %d 不一致' % (len(pres), len(valid)))
pre_appt = {p.appointment_id for p in pres}
if pre_appt != {a.appointment_id for a in valid}:
    errors.append('预问诊与有效预约集合不一致')

print('预约单状态:', dict(Counter(a.status for a in appts)))
print('号源 %d，预约 %d，预问诊 %d，日志 %d' % (
    len(slots), len(appts), len(pres),
    __import__('core.models', fromlist=['OperationLog']).OperationLog.objects.count()))

if errors:
    print('\n发现 %d 个问题:' % len(errors))
    for e in errors:
        print(' -', e)
    sys.exit(1)
print('\n全部校验通过：账号段位、号源计数、排队号、外键与预问诊关联均自洽。')
