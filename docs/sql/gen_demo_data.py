# -*- coding: utf-8 -*-
"""成员3 演示数据总入口：基础账号（医生 / 患者）+ 排班号源 + 预约单。

产出两个可直接执行的 SQL（都在 docs/sql 下）：
    seed_demo_base_data.sql      —— sys_user + doctor + patient（演示账号）
    seed_slots_appointments.sql  —— schedule_slot + appointment（挂在上面账号上）

用法：
    py -3.11 docs/sql/gen_demo_data.py           # 只生成 SQL 文件
    py -3.11 docs/sql/gen_demo_data.py --apply   # 生成并写入本地库（幂等，可反复跑）

边界（重要）：
1. 演示账号一律按「手机号清单」识别，绝不用 LIKE 批量删，组长建的管理员、原有医护患账号不受影响。
2. 号源与预约单只清演示医生（PHONES_DOCTOR）名下的记录，不碰别人的排班。
3. 删除顺序 预问诊 → 预约单 → 号源 → 医生/患者档案 → 账号，满足外键 PROTECT。

数量口径（与 core/booking_service.py 一致）：
- booked_qty + remaining_quota = total_quota；
- booked_qty = 该号源下 预约/已取号/已就诊/爽约 的单数（已取消不占号）；
- 同一患者同一号源至多一条非「已取消」预约单（uk_appt_patient_active_slot）；
- 预约单的 visit_date / period / reg_type / fee 取号源快照，queue_no 同号源内从 1 连续。
"""
import hashlib
import io
import os
import random
import sys
from collections import Counter
from datetime import date, datetime, time, timedelta
from decimal import Decimal

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SQL_BASE = os.path.join(REPO, 'docs', 'sql', 'seed_demo_base_data.sql')
SQL_SLOT = os.path.join(REPO, 'docs', 'sql', 'seed_slots_appointments.sql')
APPLY = '--apply' in sys.argv

PASSWORD = 'demo123456'

# ── 已有医生（组长建的，不重建，只给它们排班）─────────────────────────────
ORIGINAL_DOCTORS = [
    dict(phone='20000001', name='陈建国', dept_id=1, expert=1),   # 消化内科·专家
    dict(phone='20000002', name='赵雪梅', dept_id=3, expert=0),   # 神经内科·普通
]

# ── 新增演示医生：补上原本没人出诊的骨科，共 8 位医生 ──────────────────────
NEW_DOCTORS = [
    dict(phone='20000003', name='周慧敏', dept_id=1, title='主治医师',
         skill='慢性胃炎、幽门螺杆菌感染、消化不良', gender='女', expert=0),
    dict(phone='20000004', name='高志远', dept_id=1, title='住院医师',
         skill='消化道溃疡、肝胆常见病', gender='男', expert=0),
    dict(phone='20000005', name='李国强', dept_id=2, title='主任医师',
         skill='腰椎间盘突出、骨折复位、关节置换', gender='男', expert=1),
    dict(phone='20000006', name='孙倩', dept_id=2, title='主治医师',
         skill='颈肩腰腿痛、运动损伤、骨质疏松', gender='女', expert=0),
    dict(phone='20000007', name='吴海东', dept_id=3, title='主任医师',
         skill='脑卒中、癫痫、帕金森病', gender='男', expert=1),
    dict(phone='20000008', name='何静', dept_id=3, title='主治医师',
         skill='失眠、偏头痛、面神经炎', gender='女', expert=0),
]

# ── 已有患者（组长建的，保留）─────────────────────────────────────────
ORIGINAL_PATIENTS = [('10000001', '王芳'), ('10000002', '李强')]

# ── 新增演示患者：病历号 M00003 起 ─────────────────────────────────
NEW_PATIENTS = [
    dict(phone='10000003', name='张伟', id_card='120101198805063311', gender='男', age=37,
         allergy='', history='高血压 3 年', address='天津市河西区友谊路', medical_no='M00003'),
    dict(phone='10000004', name='刘洋', id_card='120101199511124522', gender='男', age=31,
         allergy='磺胺类过敏', history='', address='天津市红桥区西青道', medical_no='M00004'),
    dict(phone='10000005', name='陈静', id_card='120101196704238643', gender='女', age=59,
         allergy='', history='2 型糖尿病、高脂血症', address='天津市南开区鞍山西道', medical_no='M00005'),
    dict(phone='10000006', name='杨帆', id_card='120101200102157754', gender='女', age=25,
         allergy='花粉过敏', history='过敏性鼻炎', address='天津市和平区南京路', medical_no='M00006'),
    dict(phone='10000007', name='赵敏', id_card='120101197809308865', gender='女', age=47,
         allergy='', history='甲状腺结节', address='天津市河东区中山门', medical_no='M00007'),
    dict(phone='10000008', name='孙浩', id_card='120101199307219976', gender='男', age=33,
         allergy='', history='慢性乙型肝炎病毒携带', address='天津市北辰区京津公路', medical_no='M00008'),
    dict(phone='10000009', name='周雪', id_card='120101199912040327', gender='女', age=27,
         allergy='青霉素过敏', history='', address='天津市西青区宾水西道', medical_no='M00009'),
    dict(phone='10000010', name='马超', id_card='120101195806141438', gender='男', age=68,
         allergy='', history='冠心病、心房颤动', address='天津市河北区金钟河大街', medical_no='M00010'),
    dict(phone='10000011', name='郭婷', id_card='120101198402270549', gender='女', age=42,
         allergy='海鲜过敏', history='偏头痛十余年', address='天津市南开区卫津路', medical_no='M00011'),
    dict(phone='10000012', name='林峰', id_card='120101200405039150', gender='男', age=22,
         allergy='', history='', address='天津市津南区海河教育园', medical_no='M00012'),
]

DOCTOR_META = ORIGINAL_DOCTORS + [
    dict(phone=d['phone'], name=d['name'], dept_id=d['dept_id'], expert=d['expert'])
    for d in NEW_DOCTORS]
PHONES_DOCTOR = [d['phone'] for d in DOCTOR_META]
PHONES_PATIENT = [p[0] for p in ORIGINAL_PATIENTS] + [p['phone'] for p in NEW_PATIENTS]
PHONES_OWN = [d['phone'] for d in NEW_DOCTORS] + [p['phone'] for p in NEW_PATIENTS]

TODAY = date.today()
PERIODS = ['上午', '下午']
OCCUPIED = ('预约', '已取号', '已就诊', '爽约')
QUOTA = {1: 8, 0: 20}
FEE = {1: Decimal('50.00'), 0: Decimal('20.00')}


def order_no(seed_text):
    return 'REG' + hashlib.md5(seed_text.encode('utf-8')).hexdigest()[:29]


def slot_created_at(work_date, period):
    """排班在前 9 天生成，保证早于任何预约单下单时间。"""
    base = work_date - timedelta(days=9)
    return datetime.combine(base, time(9, 0) if period == '上午' else time(9, 30))


def pick_patients(rng, pool, k):
    return rng.sample(pool, min(k, len(pool)))


def build_plan(patient_phones):
    """返回 slots / appts；病人一律用手机号表示，写库时再换成 id。"""
    slots, appts = [], []
    now_local = datetime.now().replace(microsecond=0)

    for offset in range(-3, 7):
        work_date = TODAY + timedelta(days=offset)
        for doc in DOCTOR_META:
            for period in PERIODS:
                expert = 1 if doc['expert'] else 0
                total = QUOTA[expert]
                status = 1
                rng = random.Random('|'.join([doc['phone'], str(work_date), period]))
                plan = None          # [(患者手机号, 状态, 提前小时)]

                # —— 钉住的演示场景 ——
                if doc['phone'] == '20000001' and offset == 1 and period == '上午':
                    status = 0                                          # 停诊，仍挂 2 张预约
                    plan = [(patient_phones[0], '预约', 20), (patient_phones[1], '预约', 26)]
                elif doc['phone'] == '20000007' and offset == 2 and period == '上午':
                    plan = [(p, '预约', 30 + i * 3) for i, p in
                            enumerate(pick_patients(rng, patient_phones, total))]   # 满号
                elif doc['phone'] == '20000005' and offset == 3 and period == '下午':
                    plan = []                                           # 空号源，有号可约
                elif doc['phone'] == '20000001' and offset == 2 and period == '下午':
                    p = patient_phones[0]                               # 取消后又重挂同一时段
                    plan = [(p, '已取消', 60), (patient_phones[1], '预约', 40), (p, '预约', 8)]

                if plan is None:
                    if offset < 0:
                        k = rng.choice([1, 2, 2, 3])
                    elif offset == 0:
                        k = rng.choice([1, 1, 2])
                    else:
                        k = rng.choice([0, 1, 1, 2])
                    plan = []
                    for p in pick_patients(rng, patient_phones, k):
                        roll = rng.random()
                        if offset < 0:
                            st = '爽约' if roll < 0.08 else ('已取消' if roll < 0.13 else '已就诊')
                        elif offset == 0 and period == '上午':
                            st = '已取号' if roll < 0.75 else '预约'
                        else:
                            st = '预约'
                        plan.append((p, st, rng.randint(2, 70)))

                occupied = len([x for x in plan if x[1] in OCCUPIED])
                slot = dict(key='%s|%s|%s' % (doc['phone'], work_date, period),
                            doctor_phone=doc['phone'], dept_id=doc['dept_id'],
                            work_date=work_date, period=period,
                            reg_type='专家' if expert else '普通',
                            total_quota=total, booked_qty=occupied,
                            remaining_quota=total - occupied,
                            fee=FEE[expert], status=status,
                            created_at=slot_created_at(work_date, period))
                slots.append(slot)

                queue = 0
                for phone, st, ahead in plan:
                    queue += 1
                    created = (now_local - timedelta(hours=ahead) if work_date > TODAY
                               else datetime.combine(work_date, time(8, 30)) - timedelta(hours=ahead))
                    appts.append(dict(
                        order_no=order_no('%s#%s#%s#%d' % (slot['key'], phone, st, queue)),
                        patient_phone=phone, doctor_phone=doc['phone'],
                        dept_id=doc['dept_id'], slot_key=slot['key'],
                        visit_date=work_date, period=period, reg_type=slot['reg_type'],
                        queue_no=queue, fee=slot['fee'], status=st,
                        cancel_time=(created + timedelta(hours=2)) if st == '已取消' else None,
                        created_at=created))
    return slots, appts


def self_check(slots, appts):
    assert len({s['key'] for s in slots}) == len(slots), '同一医师同一天同一时段重复排班'
    for s in slots:
        assert 0 < s['total_quota'] <= 200, s['key']
        assert s['booked_qty'] + s['remaining_quota'] == s['total_quota'], s['key']
        assert 0 <= s['remaining_quota'] <= s['total_quota'], s['key']
        mine = [a for a in appts if a['slot_key'] == s['key']]
        occ = [a for a in mine if a['status'] in OCCUPIED]
        assert len(occ) == s['booked_qty'], '%s 计数不一致' % s['key']
        assert len({a['patient_phone'] for a in occ}) == len(occ), '%s 同一患者重复占号' % s['key']
        assert len({a['queue_no'] for a in mine}) == len(mine), '%s 排号重复' % s['key']
    assert len({a['order_no'] for a in appts}) == len(appts), '预约单号重复'
    for a in appts:
        assert len(a['order_no']) == 32, a['order_no']
        assert a['created_at'] <= datetime.now(), '%s 下单时间不能在未来' % a['order_no']
        assert a['created_at'].date() <= a['visit_date'], '%s 下单时间晚于就诊日' % a['order_no']


def q(v):
    if v is None:
        return 'NULL'
    if isinstance(v, Decimal):
        return str(v)
    if isinstance(v, (datetime, date)):
        return "'" + v.strftime('%Y-%m-%d %H:%M:%S' if isinstance(v, datetime)
                                else '%Y-%m-%d') + "'"
    if isinstance(v, int):
        return str(v)
    return "'" + str(v).replace("'", "''") + "'"


def in_list(phones):
    return '(' + ', '.join("'%s'" % p for p in phones) + ')'


def sql_base():
    L = [
        '-- 成员3 演示基础数据：6 位医生 + 10 位患者（账号密码统一 %s）' % PASSWORD,
        '-- 由 docs/sql/gen_demo_data.py 生成，可重复执行；只动本文件列出的手机号',
        '',
        'SET NAMES utf8mb4;',
        '',
        '-- 1. 清理本轮演示账号（顺序满足外键 PROTECT）',
        'DELETE pa FROM pre_assessment pa JOIN appointment a ON a.appointment_id = pa.appointment_id',
        '  JOIN sys_user u ON u.user_id = a.doctor_id WHERE u.phone IN %s;' % in_list(PHONES_DOCTOR),
        'DELETE a FROM appointment a JOIN sys_user u ON u.user_id = a.doctor_id',
        '  WHERE u.phone IN %s;' % in_list(PHONES_DOCTOR),
        'DELETE s FROM schedule_slot s JOIN sys_user u ON u.user_id = s.doctor_id',
        '  WHERE u.phone IN %s;' % in_list(PHONES_DOCTOR),
        'DELETE d FROM doctor d JOIN sys_user u ON u.user_id = d.doctor_id',
        '  WHERE u.phone IN %s;' % in_list(PHONES_OWN),
        'DELETE p FROM patient p JOIN sys_user u ON u.user_id = p.patient_id',
        '  WHERE u.phone IN %s;' % in_list(PHONES_OWN),
        'DELETE FROM sys_user WHERE phone IN %s;' % in_list(PHONES_OWN),
        '',
        '-- 2. 演示医生（工作账号 20000003–20000008；is_expert 1=专家 0=普通）',
    ]
    for d in NEW_DOCTORS:
        L.append("INSERT INTO sys_user (name, phone, password, role_type, status) "
                 "VALUES (%s, %s, %s, 2, 1);" % (q(d['name']), q(d['phone']), q(PASSWORD)))
        L.append('SET @uid = LAST_INSERT_ID();')
        L.append("INSERT INTO doctor (doctor_id, dept_id, title, skill, work_status, gender, is_expert) "
                 "VALUES (@uid, %d, %s, %s, 1, %s, %d);"
                 % (d['dept_id'], q(d['title']), q(d['skill']), q(d['gender']), d['expert']))
    L += ['', '-- 3. 演示患者（手机号 10000003–10000012，病历号 M00003–M00012）']
    for p in NEW_PATIENTS:
        L.append("INSERT INTO sys_user (name, phone, password, role_type, status) "
                 "VALUES (%s, %s, %s, 1, 1);" % (q(p['name']), q(p['phone']), q(PASSWORD)))
        L.append('SET @uid = LAST_INSERT_ID();')
        L.append("INSERT INTO patient (patient_id, id_card_no, gender, age, allergy, address, "
                 "medical_history, medical_no, created_at) "
                 "VALUES (@uid, %s, %s, %d, %s, %s, %s, %s, NOW());"
                 % (q(p['id_card']), q(p['gender']), p['age'], q(p['allergy'] or None),
                    q(p['address']), q(p['history'] or None), q(p['medical_no'])))
    L += ['', '-- 4. 自查：应返回 6 与 10',
          "SELECT COUNT(*) FROM sys_user WHERE phone BETWEEN '20000003' AND '20000008';",
          "SELECT COUNT(*) FROM sys_user WHERE phone BETWEEN '10000003' AND '10000012';", '']
    return '\n'.join(L)


def sql_slots(slots, appts):
    L = [
        '-- 成员3 演示数据：排班号源 + 预约单（由 docs/sql/gen_demo_data.py 生成）',
        '-- 覆盖 8 位医生（含原有的陈建国、赵雪梅）× 今天前后各若干天；预约单挂在 12 位患者上',
        '-- 前提：先执行 seed_demo_base_data.sql 建好演示账号',
        '',
        'SET NAMES utf8mb4;',
        '',
        '-- 1. 只清演示医生名下的号源与预约单',
        'DELETE pa FROM pre_assessment pa JOIN appointment a ON a.appointment_id = pa.appointment_id',
        '  JOIN sys_user u ON u.user_id = a.doctor_id WHERE u.phone IN %s;' % in_list(PHONES_DOCTOR),
        'DELETE a FROM appointment a JOIN sys_user u ON u.user_id = a.doctor_id',
        '  WHERE u.phone IN %s;' % in_list(PHONES_DOCTOR),
        'DELETE s FROM schedule_slot s JOIN sys_user u ON u.user_id = s.doctor_id',
        '  WHERE u.phone IN %s;' % in_list(PHONES_DOCTOR),
        '',
        '-- 2. 号源（医生用工作账号关联）',
    ]
    for s in slots:
        L.append(
            'INSERT INTO schedule_slot (doctor_id, dept_id, work_date, period, reg_type, total_quota, '
            'booked_qty, remaining_quota, fee, status, created_at) '
            "VALUES ((SELECT user_id FROM sys_user WHERE phone = %s), %d, %s, %s, %s, %d, %d, %d, %s, %d, %s);"
            % (q(s['doctor_phone']), s['dept_id'], q(s['work_date']), q(s['period']),
               q(s['reg_type']), s['total_quota'], s['booked_qty'], s['remaining_quota'],
               q(s['fee']), s['status'], q(s['created_at'])))
    L += ['', '-- 3. 预约单（号源按 医生+日期+时段 关联，患者按手机号关联）']
    for a in appts:
        L.append(
            'INSERT INTO appointment (order_no, patient_id, doctor_id, dept_id, slot_id, visit_date, '
            'period, reg_type, queue_no, fee, status, cancel_time, created_at) '
            'SELECT %s, (SELECT user_id FROM sys_user WHERE phone = %s), s.doctor_id, s.dept_id, '
            's.slot_id, %s, %s, %s, %d, %s, %s, %s, %s FROM schedule_slot s '
            'WHERE s.doctor_id = (SELECT user_id FROM sys_user WHERE phone = %s) '
            'AND s.work_date = %s AND s.period = %s;'
            % (q(a['order_no']), q(a['patient_phone']), q(a['visit_date']), q(a['period']),
               q(a['reg_type']), a['queue_no'], q(a['fee']), q(a['status']),
               q(a['cancel_time']), q(a['created_at']), q(a['doctor_phone']),
               q(a['visit_date']), q(a['period'])))
    L += ['', '-- 4. 自查：两条查询都应返回 0 行',
          'SELECT slot_id FROM schedule_slot WHERE booked_qty + remaining_quota <> total_quota;',
          'SELECT slot_id FROM schedule_slot WHERE booked_qty <> (SELECT COUNT(*) FROM appointment a '
          "WHERE a.slot_id = schedule_slot.slot_id AND a.status IN ('预约','已取号','已就诊','爽约'));", '']
    return '\n'.join(L)


def apply_to_db(slots, appts):
    import django
    os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'medical_platform.settings')
    sys.path.insert(0, REPO)
    django.setup()
    from django.db import transaction
    from django.utils import timezone
    from core.models import SysUser, Patient, Doctor, ScheduleSlot, Appointment, PreAssessment, OperationLog

    tz = timezone.get_current_timezone()
    with transaction.atomic():
        doc_ids = list(SysUser.objects.filter(phone__in=PHONES_DOCTOR).values_list('user_id', flat=True))
        PreAssessment.objects.filter(appointment__doctor_id__in=doc_ids).delete()
        Appointment.objects.filter(doctor_id__in=doc_ids).delete()
        ScheduleSlot.objects.filter(doctor_id__in=doc_ids).delete()
        OperationLog.objects.filter(operator_type='患者',
                                    action__in=('预约挂号', '取消预约')).delete()
        own_ids = list(SysUser.objects.filter(phone__in=PHONES_OWN).values_list('user_id', flat=True))
        Doctor.objects.filter(doctor_id__in=own_ids).delete()
        Patient.objects.filter(patient_id__in=own_ids).delete()
        SysUser.objects.filter(phone__in=PHONES_OWN).delete()

        for d in NEW_DOCTORS:
            u = SysUser.objects.create(name=d['name'], phone=d['phone'], password=PASSWORD,
                                       role_type=2, status=1)
            Doctor.objects.create(doctor_id=u.user_id, dept_id=d['dept_id'], title=d['title'],
                                  skill=d['skill'], work_status=1, gender=d['gender'],
                                  is_expert=d['expert'])
        for p in NEW_PATIENTS:
            u = SysUser.objects.create(name=p['name'], phone=p['phone'], password=PASSWORD,
                                       role_type=1, status=1)
            Patient.objects.create(patient_id=u.user_id, id_card_no=p['id_card'],
                                   gender=p['gender'], age=p['age'],
                                   allergy=p['allergy'] or None, address=p['address'],
                                   medical_history=p['history'] or None,
                                   medical_no=p['medical_no'], created_at=timezone.now())

        # 手机号 → 实际主键（医生与患者都按手机号取）
        uid = dict(SysUser.objects.filter(
            phone__in=PHONES_DOCTOR + PHONES_PATIENT).values_list('phone', 'user_id'))
        slot_ids = {}
        for s in slots:
            obj = ScheduleSlot.objects.create(
                doctor_id=uid[s['doctor_phone']], dept_id=s['dept_id'], work_date=s['work_date'],
                period=s['period'], reg_type=s['reg_type'], total_quota=s['total_quota'],
                booked_qty=s['booked_qty'], remaining_quota=s['remaining_quota'],
                fee=s['fee'], status=s['status'],
                created_at=timezone.make_aware(s['created_at'], tz))
            slot_ids[s['key']] = obj.slot_id
        for a in appts:
            appt = Appointment.objects.create(
                order_no=a['order_no'], patient_id=uid[a['patient_phone']],
                doctor_id=uid[a['doctor_phone']], dept_id=a['dept_id'],
                slot_id=slot_ids[a['slot_key']], visit_date=a['visit_date'], period=a['period'],
                reg_type=a['reg_type'], queue_no=a['queue_no'], fee=a['fee'],
                status=a['status'],
                cancel_time=timezone.make_aware(a['cancel_time'], tz) if a['cancel_time'] else None,
                created_at=timezone.make_aware(a['created_at'], tz))
            OperationLog.objects.create(
                operator_id=uid[a['patient_phone']], operator_type='患者',
                action='取消预约' if a['status'] == '已取消' else '预约挂号',
                target_type='appointment', target_id=appt.appointment_id,
                created_at=timezone.make_aware(a['created_at'], tz))


if __name__ == '__main__':
    slots, appts = build_plan(PHONES_PATIENT)
    self_check(slots, appts)

    with open(SQL_BASE, 'w', encoding='utf-8', newline='\n') as f:
        f.write(sql_base())
    with open(SQL_SLOT, 'w', encoding='utf-8', newline='\n') as f:
        f.write(sql_slots(slots, appts))

    print('SQL 已生成：')
    print(' ', SQL_BASE)
    print(' ', SQL_SLOT)
    print('医生 %d 位、患者 %d 位；号源 %d 条、预约单 %d 条'
          % (len(DOCTOR_META), len(PHONES_PATIENT), len(slots), len(appts)))
    print('预约单状态:', dict(Counter(a['status'] for a in appts)))
    print('停诊号源:', [s['key'] for s in slots if s['status'] == 0])
    print('满号号源:', [s['key'] for s in slots if s['remaining_quota'] == 0 and s['status'] == 1])

    if APPLY:
        apply_to_db(slots, appts)
        print('已写入本地库。')
