# -*- coding: utf-8 -*-
"""门诊预约挂号系统 · 全量演示数据生成器（组长维护）。

产出一套自洽、可重复执行的演示数据：
    - department：14 个常见门诊科室（参照综合医院常规门诊设置）
    - sys_user / admin / doctor / patient：管理员 1 位、医生 24 位、患者 20 位
    - schedule_slot / appointment / pre_assessment / operation_log：配套号源、预约、病史、日志

账号编码口径（8 位数字，登录名即 phone 字段）：
    - 患者：10000001 起连续（role_type=1）
    - 医生：20000001 起连续（role_type=2）
    - 管理员：30000001 起连续（role_type=0）
    - 演示密码统一 demo123456；姓名、身份证、病史均为虚构演示数据，不使用真实患者信息。

用法：
    py -3.11 docs/sql/gen_seed.py            # 只生成 seed_reg.sql（不写库）
    py -3.11 docs/sql/gen_seed.py --apply    # 生成并清空本地库后灌入（幂等，可反复跑）

一致性约束（与 core/booking_service.py 一致）：
    - booked_qty + remaining_quota = total_quota；
    - booked_qty = 该号源下 预约/已取号/已就诊/爽约 的单数（已取消不占号）；
    - 同一患者同一号源至多一条非「已取消」预约；
    - 预约单 visit_date/period/reg_type/fee 取号源快照，queue_no 同号源内从 1 连续。
"""
import io
import os
import sys
from collections import Counter
from datetime import date, datetime, time, timedelta
from decimal import Decimal

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO)
SQL_OUT = os.path.join(REPO, 'docs', 'sql', 'seed_reg.sql')
APPLY = '--apply' in sys.argv

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'medical_platform.settings')
import django  # noqa: E402
django.setup()
from core.account_security import correct_id_check_digit, hash_password  # noqa: E402

DEMO_PASSWORD = 'demo123456'


def demo_hash():
    """每个种子账号生成独立盐哈希，避免 SQL 中出现明文密码。"""
    return hash_password(DEMO_PASSWORD)
TODAY = date.today()
NOW = datetime.now().replace(microsecond=0)

# ---------------------------------------------------------------------------
# 1. 科室（dept_id, 名称, 别名同义词, 简介, 疾病关键词）
# ---------------------------------------------------------------------------
DEPARTMENTS = [
    (1, '消化内科', '胃肠科,消化内科', '胃肠、肝胆、消化系常见病诊治', '腹痛,腹泻,反酸,腹胀,恶心,便秘'),
    (2, '骨科', '骨伤科', '骨折、关节、颈肩腰腿痛诊治', '腰痛,关节痛,扭伤,骨折,颈肩痛'),
    (3, '神经内科', '神经科', '脑血管、头痛、头晕与睡眠问题', '头痛,头晕,失眠,肢体麻木,眩晕'),
    (4, '心血管内科', '心内科,心血管内科', '高血压、冠心病、心律失常等心血管疾病诊治', '胸闷,胸痛,心悸,气短,血压高,头晕'),
    (5, '呼吸内科', '呼吸科', '咳嗽、咳痰、哮喘与呼吸道感染诊治', '咳嗽,咳痰,鼻塞,流涕,发热,气喘'),
    (6, '内分泌科', '代谢科', '糖尿病、甲状腺疾病与代谢异常随访', '口干,多饮,多尿,体重下降,乏力,怕热'),
    (7, '儿科', '小儿科', '儿童发热、咳嗽、腹泻与常见儿科疾病', '小儿发热,咳嗽,腹泻,食欲不振,皮疹'),
    (8, '皮肤科', '皮肤性病科', '湿疹、荨麻疹、皮炎及常见皮肤问题', '皮疹,瘙痒,红斑,脱皮,荨麻疹'),
    (9, '眼科', '眼表科', '干眼、结膜炎与视疲劳等常见眼病', '眼干,视物模糊,眼痛,眼红,视力下降'),
    (10, '普外科', '普通外科', '阑尾炎、疝、甲状腺与乳腺结节、体表肿物', '腹痛,腹部包块,疝,乳腺结节,甲状腺结节'),
    (11, '泌尿外科', '泌尿科', '前列腺疾病、泌尿系结石与感染', '尿频,尿急,尿痛,血尿,腰痛'),
    (12, '妇科', '妇科', '月经不调、盆腔炎与常见妇科炎症', '月经不调,下腹疼痛,白带异常,痛经'),
    (13, '耳鼻喉科', '耳鼻喉科,耳鼻咽喉科', '鼻炎、咽炎、耳鸣与中耳炎', '鼻塞,咽痛,耳鸣,听力下降,耳痛'),
    (14, '口腔科', '口腔科,口腔颌面科', '龋齿、牙周炎与口腔黏膜问题', '牙痛,牙龈出血,口腔溃疡,牙齿松动'),
]

# ---------------------------------------------------------------------------
# 2. 医生（phone, 姓名, 科室id, 职称, 擅长, 性别, 是否专家）
# ---------------------------------------------------------------------------
DOCTORS = [
    ('20000001', '陈建国', 1, '主任医师', '消化内科常见病、胃肠疾病', '男', 1),
    ('20000002', '周慧敏', 1, '主治医师', '慢性胃炎、幽门螺杆菌感染、消化不良', '女', 0),
    ('20000003', '李国强', 2, '主任医师', '腰椎间盘突出、骨折复位、关节置换', '男', 1),
    ('20000004', '孙倩', 2, '主治医师', '颈肩腰腿痛、运动损伤、骨质疏松', '女', 0),
    ('20000005', '吴海东', 3, '主任医师', '脑卒中、癫痫、帕金森病', '男', 1),
    ('20000006', '何静', 3, '主治医师', '失眠、偏头痛、面神经炎', '女', 0),
    ('20000007', '周明远', 4, '主任医师', '高血压、冠心病与心律失常', '男', 1),
    ('20000008', '郑婉容', 4, '主治医师', '心血管慢病管理与血压随访', '女', 0),
    ('20000009', '林秀英', 5, '副主任医师', '慢性咳嗽、哮喘与呼吸道感染', '女', 0),
    ('20000010', '冯志远', 5, '主治医师', '肺部感染与过敏性鼻炎', '男', 0),
    ('20000011', '黄启铭', 6, '主治医师', '糖尿病、甲状腺疾病随访', '男', 0),
    ('20000012', '唐丽华', 6, '副主任医师', '甲状腺结节、代谢综合征', '女', 0),
    ('20000013', '许淑华', 7, '主任医师', '儿童发热、呼吸道感染与消化问题', '女', 1),
    ('20000014', '曹俊杰', 7, '主治医师', '儿童常见病与生长发育咨询', '男', 0),
    ('20000015', '罗建军', 8, '副主任医师', '湿疹、荨麻疹与皮炎诊疗', '男', 0),
    ('20000016', '高静怡', 9, '主治医师', '干眼、结膜炎与视疲劳', '女', 0),
    ('20000017', '谢婉婷', 8, '主治医师', '皮肤过敏与瘙痒诊疗', '女', 0),
    ('20000018', '沈国栋', 9, '副主任医师', '白内障、青光眼与常见眼病', '男', 0),
    ('20000019', '赵宏伟', 10, '主任医师', '胃肠肝胆外科、阑尾疝与甲状腺乳腺', '男', 1),
    ('20000020', '钱丽', 10, '主治医师', '乳腺结节、甲状腺结节随访', '女', 0),
    ('20000021', '孙浩然', 11, '主治医师', '前列腺疾病、泌尿系结石与感染', '男', 0),
    ('20000022', '林淑芬', 12, '副主任医师', '月经不调、盆腔炎与妇科炎症', '女', 1),
    ('20000023', '朱建军', 13, '主治医师', '鼻炎、咽炎、耳鸣与中耳炎', '男', 0),
    ('20000024', '郭雅琴', 14, '主治医师', '龋齿、牙周炎与口腔黏膜问题', '女', 0),
]

# ---------------------------------------------------------------------------
# 3. 患者（phone, 姓名, 身份证, 性别, 年龄, 过敏史, 既往史, 住址, 病历号）
# ---------------------------------------------------------------------------
PATIENTS = [
    ('10000001', '王芳', '120101199001011234', '女', 35, '青霉素过敏', '慢性胃炎', '天津市南开区白堤路', 'M00001'),
    ('10000002', '李强', '120101198805063311', '男', 37, '无', '高血压 3 年', '天津市河西区友谊路', 'M00002'),
    ('10000003', '张伟', '120101199511124522', '男', 31, '磺胺类过敏', '无', '天津市红桥区西青道', 'M00003'),
    ('10000004', '陈静', '120101196704238643', '女', 59, '无', '2 型糖尿病、高脂血症', '天津市南开区鞍山西道', 'M00004'),
    ('10000005', '杨帆', '120101200102157754', '女', 25, '花粉过敏', '过敏性鼻炎', '天津市和平区南京路', 'M00005'),
    ('10000006', '赵敏', '120101197809308865', '女', 47, '无', '甲状腺结节', '天津市河东区中山门', 'M00006'),
    ('10000007', '孙浩', '120101199307219976', '男', 33, '无', '慢性乙型肝炎病毒携带', '天津市北辰区京津公路', 'M00007'),
    ('10000008', '周雪', '120101199912040327', '女', 27, '青霉素过敏', '无', '天津市西青区宾水西道', 'M00008'),
    ('10000009', '马超', '120101195806141438', '男', 68, '无', '冠心病、心房颤动', '天津市河北区金钟河大街', 'M00009'),
    ('10000010', '郭婷', '120101198402270549', '女', 42, '海鲜过敏', '偏头痛十余年', '天津市南开区卫津路', 'M00010'),
    ('10000011', '林峰', '120101200405039150', '男', 22, '无', '无', '天津市津南区海河教育园', 'M00011'),
    ('10000012', '刘洋', '120102198407122347', '男', 42, '花粉过敏', '高血压', '天津市和平区大沽北路', 'M00012'),
    ('10000013', '李娜', '120102199109183458', '女', 35, '无', '过敏性鼻炎', '天津市河西区大沽南路', 'M00013'),
    ('10000014', '黄敏', '120102200211308903', '女', 23, '海鲜过敏', '无', '天津市北辰区果园新村', 'M00014'),
    ('10000015', '周涛', '120102198809169014', '男', 38, '无', '慢性胃炎', '天津市南开区复康路', 'M00015'),
    ('10000016', '吴婷', '120102200607241025', '女', 19, '无', '无', '天津市和平区四平东道', 'M00016'),
    ('10000017', '徐强', '120102197803116728', '男', 48, '无', '高血压', '天津市西青区杨柳青', 'M00017'),
    ('10000018', '马琳', '120102199709254816', '女', 29, '无', '湿疹', '天津市东丽区张贵庄', 'M00018'),
    ('10000019', '郑爽', '120102199212127654', '女', 34, '无', '腰椎间盘突出', '天津市河西区黑牛城道', 'M00019'),
    ('10000020', '冯磊', '120102198505096782', '男', 40, '无', '胆囊结石术后', '天津市河北区王串场', 'M00020'),
]

ADMIN = ('30000001', '系统管理员', '30000001')

# 各科室典型主诉/病史模板（供预问诊结构化填充）
COMPLAINT_BY_DEPT = {
    1: ('反复反酸、腹胀一周，饭后明显，偶有嗳气。', '慢性胃肠不适，饮食偏辛辣，近期症状反复。'),
    2: ('腰部酸痛伴活动受限三天，久坐后加重。', '既往腰椎退变，近期劳累后腰痛复发。'),
    3: ('间断头晕、头痛一周，睡眠欠佳。', '既往体健，近期熬夜后出现头晕头痛。'),
    4: ('反复胸闷、心悸一周，活动后略加重，无放射痛。', '既往血压偏高，未规律监测。'),
    5: ('咳嗽三天，伴少量白痰，无发热，夜间平卧时稍明显。', '既往有过敏性鼻炎史。'),
    6: ('口干、多饮多尿两周，体重略有下降。', '既往未规律监测血糖。'),
    7: ('孩子发热一天，最高 38.3℃，精神尚可，无皮疹。', '既往体健，按时预防接种。'),
    8: ('四肢皮疹伴瘙痒三天，近期未接触新衣物或新食物。', '既往有过敏性皮炎史。'),
    9: ('双眼干涩、视物易疲劳一周，近期长时间看屏幕。', '既往体健，无眼病史。'),
    10: ('右上腹隐痛数日，进食油腻后略明显。', '既往胆囊结石术后随访中。'),
    11: ('尿频尿急伴下腹不适数日，偶有尿色偏深。', '既往体健，多饮水后症状未缓解。'),
    12: ('月经周期不规律伴下腹隐痛，白带略有异常。', '既往妇科体检未见明显异常。'),
    13: ('鼻塞、咽痛伴耳鸣两日，无发热。', '既往有慢性咽炎史。'),
    14: ('右侧后牙冷热刺激痛两日，牙龈偶有出血。', '既往未定期洁牙。'),
}

OCCUPIED = ('预约', '已取号', '已就诊', '爽约')
EXPERT_FEE = Decimal('50.00')
NORMAL_FEE = Decimal('20.00')
EXPERT_QUOTA = 20
NORMAL_QUOTA = 25

DOCTOR_META = [
    dict(phone=d[0], name=d[1], dept_id=d[2], title=d[3], skill=d[4],
         gender=d[5], expert=d[6])
    for d in DOCTORS
]
PATIENT_PHONES = [p[0] for p in PATIENTS]
DEPT_NAME = {d[0]: d[1] for d in DEPARTMENTS}


def order_no(phone, dt):
    """单号 = REG + 患者账号 + 挂号年月日时分秒，与 core/booking_service.py 口径一致。"""
    return 'REG%s%s' % (phone, dt.strftime('%Y%m%d%H%M%S'))


def build_plan():
    """生成号源、预约单、预问诊与日志计划（日期为相对今天的偏移）。"""
    slots, appts, preassess, logs = [], [], [], []
    # 历史号源状态循环：已就诊 / 爽约 / 已取消
    history_cycle = ['已就诊', '已就诊', '爽约', '已取消']
    pidx = 0
    fut_idx = 0

    def next_patient():
        nonlocal pidx
        ph = PATIENT_PHONES[pidx % len(PATIENT_PHONES)]
        pidx += 1
        return ph

    for di, doc in enumerate(DOCTOR_META):
        expert = doc['expert']
        total = EXPERT_QUOTA if expert else NORMAL_QUOTA
        fee = EXPERT_FEE if expert else NORMAL_FEE
        reg_type = '专家' if expert else '普通'

        # 历史号源：昨天上午（已就诊/爽约/已取消）
        history_status = history_cycle[di % len(history_cycle)]
        h_slot = dict(
            key='%s|-1|上午' % doc['phone'], doctor_phone=doc['phone'],
            dept_id=doc['dept_id'], offset=-1, period='上午', reg_type=reg_type,
            total_quota=total, status=1)
        h_patient = next_patient()
        h_occupied = 1 if history_status in OCCUPIED else 0
        h_slot['booked_qty'] = h_occupied
        h_slot['remaining_quota'] = total - h_occupied
        h_slot['fee'] = fee
        slots.append(h_slot)
        h_created = datetime.combine(TODAY - timedelta(days=1), time(8, 30 + di))
        appts.append(dict(
            order_no=order_no(h_patient, h_created),
            patient_phone=h_patient, doctor_phone=doc['phone'], dept_id=doc['dept_id'],
            slot_key=h_slot['key'], visit_date=TODAY - timedelta(days=1), period='上午',
            reg_type=reg_type, queue_no=1, fee=fee, status=history_status,
            cancel_time=(h_created + timedelta(hours=2)) if history_status == '已取消' else None,
            created_at=h_created))

        # 未来号源：明天上午、后天下午
        future_plan = [
            (1, '上午', 1 if di % 3 != 0 else 0),
            (2, '下午', 1 if di % 2 == 0 else 0),
        ]
        for offset, period, n in future_plan:
            slot = dict(
                key='%s|%d|%s' % (doc['phone'], offset, period), doctor_phone=doc['phone'],
                dept_id=doc['dept_id'], offset=offset, period=period, reg_type=reg_type,
                total_quota=total, status=1)
            plan = []
            for k in range(n):
                plan.append((next_patient(), '预约' if offset == 2 else '已取号'))
            occupied = len(plan)
            slot['booked_qty'] = occupied
            slot['remaining_quota'] = total - occupied
            slot['fee'] = fee
            slots.append(slot)
            queue = 0
            for ph, st in plan:
                queue += 1
                fut_idx += 1
                created = NOW - timedelta(hours=8, minutes=fut_idx)
                appts.append(dict(
                    order_no=order_no(ph, created),
                    patient_phone=ph, doctor_phone=doc['phone'], dept_id=doc['dept_id'],
                    slot_key=slot['key'], visit_date=TODAY + timedelta(days=offset),
                    period=period, reg_type=reg_type, queue_no=queue, fee=fee, status=st,
                    cancel_time=None, created_at=created))

    # 预问诊：为有效履约状态（预约/已取号/已就诊）生成结构化病史；爽约/已取消不写
    for a in appts:
        if a['status'] not in ('预约', '已取号', '已就诊'):
            continue
        chief, past = COMPLAINT_BY_DEPT.get(a['dept_id'], ('反复不适，需面诊评估。', '既往史待补充。'))
        preassess.append(dict(appt_order=a['order_no'], chief=chief, past=past,
                              matched_dept=DEPT_NAME.get(a['dept_id'], '')))

    for a in appts:
        logs.append(dict(
            operator_phone=a['patient_phone'], operator_type='患者',
            action='取消预约' if a['status'] == '已取消' else '预约挂号',
            target_type='appointment', order_no=a['order_no'], created_at=a['created_at']))

    return slots, appts, preassess, logs


def self_check(slots, appts, preassess):
    assert len({s['key'] for s in slots}) == len(slots), '同一医师同一天同一时段重复排班'
    appt_by_slot = {}
    for a in appts:
        appt_by_slot.setdefault(a['slot_key'], []).append(a)
    for s in slots:
        assert 0 < s['total_quota'] <= 200, s['key']
        assert s['booked_qty'] + s['remaining_quota'] == s['total_quota'], s['key']
        assert 0 <= s['remaining_quota'] <= s['total_quota'], s['key']
        mine = appt_by_slot.get(s['key'], [])
        occ = [a for a in mine if a['status'] in OCCUPIED]
        assert len(occ) == s['booked_qty'], '%s 号源计数不一致' % s['key']
        assert len({a['patient_phone'] for a in occ}) == len(occ), '%s 同一患者重复占号' % s['key']
        assert len({a['queue_no'] for a in mine}) == len(mine), '%s 排号重复' % s['key']
    assert len({a['order_no'] for a in appts}) == len(appts), '预约单号重复'
    for a in appts:
        assert len(a['order_no']) == 3 + len(a['patient_phone']) + 14, a['order_no']
        assert a['created_at'] <= NOW, '下单时间不能在未来'
    # 预问诊一一对应有效预约
    valid = [a for a in appts if a['status'] in ('预约', '已取号', '已就诊')]
    assert len(preassess) == len(valid), '预问诊数量与有效预约不一致'


def q(v):
    if v is None:
        return 'NULL'
    if isinstance(v, Decimal):
        return str(v)
    if isinstance(v, (datetime, date)):
        return "'" + v.strftime('%Y-%m-%d %H:%M:%S' if isinstance(v, datetime) else '%Y-%m-%d') + "'"
    if isinstance(v, int):
        return str(v)
    return "'" + str(v).replace("'", "''") + "'"


def render_sql(slots, appts, preassess, logs):
    L = [
        '-- =====================================================================',
        '-- 门诊预约挂号系统 · 全量演示种子数据（由 docs/sql/gen_seed.py 生成，勿手改）',
        '-- 账号编码：患者 10000001+ / 医生 20000001+ / 管理员 30000001+；密码统一 demo123456',
        '-- 本脚本先清空业务表再灌入，可重复执行；姓名、身份证、病史均为虚构演示数据。',
        '-- 前置：先执行 create_tables_reg.sql 建好表结构。',
        '-- =====================================================================',
        '',
        'USE hospital_registration;',
        'SET NAMES utf8mb4;',
        'SET FOREIGN_KEY_CHECKS = 0;',
        '',
        'TRUNCATE TABLE `pre_assessment`;',
        'TRUNCATE TABLE `appointment`;',
        'TRUNCATE TABLE `schedule_slot`;',
        'TRUNCATE TABLE `operation_log`;',
        'TRUNCATE TABLE `doctor`;',
        'TRUNCATE TABLE `patient`;',
        'TRUNCATE TABLE `admin`;',
        'TRUNCATE TABLE `sys_user`;',
        'TRUNCATE TABLE `department`;',
        '',
        '-- 1. 科室表',
    ]
    for did, name, alias, desc, kw in DEPARTMENTS:
        L.append('INSERT INTO `department` (`dept_id`, `dept_name`, `alias`, `description`, `disease_keywords`, `status`) VALUES '
                 '(%d, %s, %s, %s, %s, 1);' % (did, q(name), q(alias), q(desc), q(kw)))

    L += ['', '-- 2. 管理员（role_type=0）']
    L.append('INSERT INTO `sys_user` (`name`, `phone`, `password`, `role_type`, `status`) VALUES '
             '(%s, %s, %s, 0, 1);' % (q(ADMIN[1]), q(ADMIN[0]), q(demo_hash())))
    L.append('SET @admin_uid = LAST_INSERT_ID();')
    L.append('INSERT INTO `admin` (`admin_id`, `account`, `created_at`) VALUES '
             '(@admin_uid, %s, NOW());' % q(ADMIN[2]))

    L += ['', '-- 3. 医生账号与档案（role_type=2）']
    for doc in DOCTOR_META:
        L.append('INSERT INTO `sys_user` (`name`, `phone`, `password`, `role_type`, `status`) VALUES '
                 '(%s, %s, %s, 2, 1);' % (q(doc['name']), q(doc['phone']), q(demo_hash())))
        L.append('SET @uid = LAST_INSERT_ID();')
        L.append('INSERT INTO `doctor` (`doctor_id`, `dept_id`, `title`, `skill`, `work_status`, `gender`, `is_expert`) VALUES '
                 '(@uid, %d, %s, %s, 1, %s, %d);' % (doc['dept_id'], q(doc['title']), q(doc['skill']),
                                                      q(doc['gender']), doc['expert']))

    L += ['', '-- 4. 患者账号与档案（role_type=1）']
    for ph, name, idc, gender, age, allergy, history, address, mno in PATIENTS:
        L.append('INSERT INTO `sys_user` (`name`, `phone`, `password`, `role_type`, `status`) VALUES '
                 '(%s, %s, %s, 1, 1);' % (q(name), q(ph), q(demo_hash())))
        L.append('SET @uid = LAST_INSERT_ID();')
        L.append('INSERT INTO `patient` (`patient_id`, `id_card_no`, `gender`, `age`, `allergy`, `address`, '
                 '`medical_history`, `medical_no`, `created_at`) VALUES '
                 '(@uid, %s, %s, %d, %s, %s, %s, %s, NOW());'
                 % (q(correct_id_check_digit(idc)), q(gender), age, q(allergy), q(address), q(history), q(mno)))

    L += ['', '-- 5. 排班号源（日期相对执行当天动态生成）']
    for s in slots:
        date_expr = 'DATE_ADD(CURDATE(), INTERVAL %d DAY)' % s['offset']
        L.append(
            'INSERT INTO `schedule_slot` (`doctor_id`, `dept_id`, `work_date`, `period`, `reg_type`, '
            '`total_quota`, `booked_qty`, `remaining_quota`, `fee`, `status`, `created_at`) VALUES '
            '((SELECT user_id FROM `sys_user` WHERE phone = %s), %d, %s, %s, %s, %d, %d, %d, %s, %d, NOW());'
            % (q(s['doctor_phone']), s['dept_id'], date_expr, q(s['period']), q(s['reg_type']),
               s['total_quota'], s['booked_qty'], s['remaining_quota'], q(s['fee']), s['status']))

    L += ['', '-- 6. 预约单（号源按 医生+日期+时段 关联，患者按手机号关联）']
    for a in appts:
        date_expr = 'DATE_ADD(CURDATE(), INTERVAL %d DAY)' % next(
            s['offset'] for s in slots if s['key'] == a['slot_key'])
        L.append(
            'INSERT INTO `appointment` (`order_no`, `patient_id`, `doctor_id`, `dept_id`, `slot_id`, '
            '`visit_date`, `period`, `reg_type`, `queue_no`, `fee`, `status`, `cancel_time`, `created_at`) '
            'SELECT %s, (SELECT user_id FROM `sys_user` WHERE phone = %s), s.doctor_id, s.dept_id, s.slot_id, '
            '%s, %s, %s, %d, %s, %s, %s, NOW() FROM `schedule_slot` s '
            'WHERE s.doctor_id = (SELECT user_id FROM `sys_user` WHERE phone = %s) '
            'AND s.work_date = %s AND s.period = %s;'
            % (q(a['order_no']), q(a['patient_phone']), date_expr, q(a['period']), q(a['reg_type']),
               a['queue_no'], q(a['fee']), q(a['status']), q(a['cancel_time']),
               q(a['doctor_phone']), date_expr, q(a['period'])))

    L += ['', '-- 7. 预问诊结构化病史（有效履约预约；爽约/已取消不写）']
    order_to_appt = {a['order_no']: a for a in appts}
    for pre in preassess:
        a = order_to_appt[pre['appt_order']]
        L.append(
            'INSERT INTO `pre_assessment` (`appointment_id`, `chief_complaint`, `present_illness`, '
            '`allergy_history`, `past_history`, `matched_dept`, `risk_level`, `ai_summary`, '
            '`structured_report`, `review_result`, `review_comment`, `created_at`) '
            'SELECT a.appointment_id, %s, %s, %s, %s, %s, %s, %s, NULL, NULL, NULL, NOW() '
            'FROM `appointment` a WHERE a.order_no = %s;'
            % (q(pre['chief']), q('主诉：' + pre['chief'] + ' 起病时间较短，暂无明确加重或缓解诱因。'),
               q('否认药物及食物过敏史' if pre['chief'] else '未提供'), q(pre['past']),
               q(pre['matched_dept']), q('中低危'),
               q('已结构化主诉、伴随症状与持续时间，AI 结论仅供参考，最终诊断以医生面诊为准。'),
               q(pre['appt_order'])))

    L += ['', '-- 8. 操作日志']
    for lg in logs:
        L.append(
            'INSERT INTO `operation_log` (`operator_id`, `operator_type`, `action`, `target_type`, `target_id`, `created_at`) '
            'SELECT u.user_id, %s, %s, %s, a.appointment_id, NOW() FROM `sys_user` u '
            'JOIN `appointment` a ON a.order_no = %s WHERE u.phone = %s;'
            % (q(lg['operator_type']), q(lg['action']), q(lg['target_type']),
               q(lg['order_no']), q(lg['operator_phone'])))

    L += ['', 'SET FOREIGN_KEY_CHECKS = 1;', '']
    return '\n'.join(L)


def apply_to_db(slots, appts, preassess, logs):
    import django
    os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'medical_platform.settings')
    sys.path.insert(0, REPO)
    django.setup()
    from django.db import transaction
    from django.utils import timezone
    from core.models import (SysUser, Patient, Doctor, Admin, Department, ScheduleSlot,
                             Appointment, PreAssessment, OperationLog)

    tz = timezone.get_current_timezone()
    with transaction.atomic():
        # 清库（外键 PROTECT，按依赖反序删除）
        PreAssessment.objects.all().delete()
        Appointment.objects.all().delete()
        ScheduleSlot.objects.all().delete()
        OperationLog.objects.all().delete()
        Doctor.objects.all().delete()
        Patient.objects.all().delete()
        Admin.objects.all().delete()
        SysUser.objects.all().delete()
        Department.objects.all().delete()

        for did, name, alias, desc, kw in DEPARTMENTS:
            Department.objects.create(dept_id=did, dept_name=name, alias=alias, description=desc,
                                      disease_keywords=kw, status=1, created_at=timezone.now())

        admin_u = SysUser.objects.create(name=ADMIN[1], phone=ADMIN[0], password=demo_hash(),
                                         role_type=0, status=1)
        Admin.objects.create(admin_id=admin_u.user_id, account=ADMIN[2], created_at=timezone.now())

        doc_uid = {}
        for doc in DOCTOR_META:
            u = SysUser.objects.create(name=doc['name'], phone=doc['phone'], password=demo_hash(),
                                       role_type=2, status=1)
            Doctor.objects.create(doctor_id=u.user_id, dept_id=doc['dept_id'], title=doc['title'],
                                  skill=doc['skill'], work_status=1, gender=doc['gender'],
                                  is_expert=doc['expert'])
            doc_uid[doc['phone']] = u.user_id

        pat_uid = {}
        for ph, name, idc, gender, age, allergy, history, address, mno in PATIENTS:
            u = SysUser.objects.create(name=name, phone=ph, password=demo_hash(), role_type=1, status=1)
            Patient.objects.create(patient_id=u.user_id, id_card_no=correct_id_check_digit(idc), gender=gender, age=age,
                                   allergy=allergy, address=address, medical_history=history,
                                   medical_no=mno, created_at=timezone.now())
            pat_uid[ph] = u.user_id

        slot_ids = {}
        for s in slots:
            obj = ScheduleSlot.objects.create(
                doctor_id=doc_uid[s['doctor_phone']], dept_id=s['dept_id'],
                work_date=TODAY + timedelta(days=s['offset']), period=s['period'],
                reg_type=s['reg_type'], total_quota=s['total_quota'],
                booked_qty=s['booked_qty'], remaining_quota=s['remaining_quota'],
                fee=s['fee'], status=s['status'], created_at=timezone.now())
            slot_ids[s['key']] = obj.slot_id

        appt_uid = {}
        order_to_appt = {a['order_no']: a for a in appts}
        for a in appts:
            obj = Appointment.objects.create(
                order_no=a['order_no'], patient_id=pat_uid[a['patient_phone']],
                doctor_id=doc_uid[a['doctor_phone']], dept_id=a['dept_id'],
                slot_id=slot_ids[a['slot_key']], visit_date=a['visit_date'], period=a['period'],
                reg_type=a['reg_type'], queue_no=a['queue_no'], fee=a['fee'], status=a['status'],
                cancel_time=(timezone.make_aware(a['cancel_time'], tz) if a['cancel_time'] else None),
                created_at=timezone.make_aware(a['created_at'], tz))
            appt_uid[a['order_no']] = obj.appointment_id

        for pre in preassess:
            a = order_to_appt[pre['appt_order']]
            PreAssessment.objects.create(
                appointment_id=appt_uid[pre['appt_order']], chief_complaint=pre['chief'],
                present_illness='主诉：' + pre['chief'] + ' 起病时间较短，暂无明确加重或缓解诱因。',
                allergy_history='否认药物及食物过敏史', past_history=pre['past'],
                matched_dept=pre['matched_dept'], risk_level='中低危',
                ai_summary='已结构化主诉、伴随症状与持续时间，AI 结论仅供参考，最终诊断以医生面诊为准。',
                created_at=timezone.now())

        for lg in logs:
            OperationLog.objects.create(
                operator_id=pat_uid[lg['operator_phone']], operator_type=lg['operator_type'],
                action=lg['action'], target_type=lg['target_type'], target_id=appt_uid[lg['order_no']],
                created_at=timezone.make_aware(lg['created_at'], tz))


if __name__ == '__main__':
    slots, appts, preassess, logs = build_plan()
    self_check(slots, appts, preassess)

    with open(SQL_OUT, 'w', encoding='utf-8', newline='\n') as f:
        f.write(render_sql(slots, appts, preassess, logs))

    print('SQL 已生成：', SQL_OUT)
    print('科室 %d 个；管理员 %d；医生 %d 位；患者 %d 位'
          % (len(DEPARTMENTS), 1, len(DOCTORS), len(PATIENTS)))
    print('号源 %d 条、预约单 %d 条、预问诊 %d 条、日志 %d 条'
          % (len(slots), len(appts), len(preassess), len(logs)))
    print('预约单状态:', dict(Counter(a['status'] for a in appts)))

    if APPLY:
        apply_to_db(slots, appts, preassess, logs)
        print('已清空本地库并灌入演示数据。')
