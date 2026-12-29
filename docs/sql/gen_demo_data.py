# -*- coding: utf-8 -*-
"""成员3 演示数据总入口：基础账号（医师 / 患者）+ 排班号源 + 预约单。

产出两个可直接执行的 SQL（都在 docs/sql 下）：
    seed_demo_base_data.sql      —— sys_user + doctor + patient（演示账号）
    seed_slots_appointments.sql  —— schedule_slot + appointment（挂在上面账号上）

用法：
    py -3.11 docs/sql/gen_demo_data.py           # 只生成 SQL 文件
    py -3.11 docs/sql/gen_demo_data.py --apply   # 生成并写入本地库（幂等，可反复跑）

边界（重要）：
1. 演示账号一律按「手机号清单」识别，绝不用 LIKE 批量删，组长建的管理员、原有医护患账号不受影响。
2. 号源与预约单只清演示医师（PHONES_DOCTOR）名下的记录，不碰别人的排班。
3. 删除顺序 预问诊 → 预约单 → 号源 → 医师/患者档案 → 账号，满足外键 PROTECT。

数据规模（可调常量见 DOCTOR_COUNT / PATIENT_COUNT / WEEK_SESSIONS）：
- 医师 160 位（3 个科室）；患者 160 位；
- 每位医师按「每周固定出诊半天」生成号源（主任 4 个半天/周、副主任 5、主治 6、住院 7）；
- 覆盖今天前后各若干天（默认前 3 天、后 6 天）。

数量口径（与 core/booking_service.py 一致）：
- booked_qty + remaining_quota = total_quota；
- booked_qty = 该号源下 预约/已取号/已就诊/爽约 的单数（已取消不占号）；
- 同一患者同一号源至多一条「预约/已取号」有效预约单（uk_appt_patient_active_slot）；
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
sys.path.insert(0, REPO)
SQL_BASE = os.path.join(REPO, 'docs', 'sql', 'seed_demo_base_data.sql')
SQL_SLOT = os.path.join(REPO, 'docs', 'sql', 'seed_slots_appointments.sql')
APPLY = '--apply' in sys.argv
ALIGN_ONLY = '--align' in sys.argv

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'medical_platform.settings')
import django  # noqa: E402
django.setup()
from core.account_security import correct_id_check_digit, hash_password  # noqa: E402

DEMO_PASSWORD = 'demo123456'


def demo_hash():
    """每个演示账号独立盐哈希；SQL 与 ORM 写入均不保存明文密码。"""
    return hash_password(DEMO_PASSWORD)
DOCTOR_COUNT = 45
PATIENT_COUNT = 260
DAYS_BEFORE, DAYS_AFTER = 3, 6

TODAY = date.today()
PERIODS = ['上午', '下午']
OCCUPIED = ('预约', '已取号', '已就诊', '爽约')
QUOTA = {1: 8, 0: 20}
FEE = {1: Decimal('50.00'), 0: Decimal('20.00')}

# ── 科室（1–3 为组长原有，4–10 本轮补齐到 10 个；disease_keywords 供 AI 科室召回）──
DEPARTMENTS = [
    (1, '消化内科', '胃肠、肝胆、消化系常见病诊治', '胃痛,反酸,腹胀,腹泻,便秘,恶心',
     '胃炎,胃溃疡,幽门螺杆菌,肠易激综合征,肝硬化,胰腺炎,胆结石'),
    (2, '骨科', '骨折、关节、颈肩腰腿痛诊治', '腰痛,腿痛,颈痛,关节痛,扭伤,骨折',
     '腰椎间盘突出,骨折,关节炎,颈椎病,肩周炎,骨质疏松,半月板损伤'),
    (3, '神经内科', '脑血管、头痛、眩晕与睡眠问题', '头痛,头晕,麻木,失眠,抽搐,记忆力下降',
     '脑卒中,偏头痛,癫痫,帕金森病,面神经炎,眩晕,认知障碍'),
    (4, '心血管内科', '高血压、冠心病、心律失常诊治', '胸闷,心悸,气短,血压高,水肿',
     '高血压,冠心病,心房颤动,心力衰竭,早搏,心肌梗死,高脂血症'),
    (5, '呼吸内科', '咳嗽、哮喘、肺部感染与慢阻肺', '咳嗽,咳痰,气喘,发热,胸闷',
     '慢性阻塞性肺疾病,哮喘,肺炎,支气管炎,肺结节,肺结核,呼吸衰竭'),
    (6, '内分泌科', '糖尿病、甲状腺与代谢性疾病', '口渴,多尿,消瘦,怕冷,脖子肿',
     '糖尿病,甲状腺结节,甲亢,甲减,痛风,肥胖,骨质疏松'),
    (7, '儿科', '儿童发热、腹泻与呼吸道感染', '发热,咳嗽,腹泻,呕吐,皮疹,哭闹',
     '小儿肺炎,手足口病,婴幼儿腹泻,过敏性紫癜,热性惊厥,湿疹'),
    (8, '皮肤科', '湿疹、荨麻疹、痤疮与脱发', '瘙痒,皮疹,红斑,脱屑,脱发,痘',
     '湿疹,荨麻疹,痤疮,银屑病,带状疱疹,脱发,真菌感染'),
    (9, '眼科', '干眼、白内障、青光眼与近视', '眼干,眼红,视物模糊,流泪,眼痛',
     '干眼症,白内障,青光眼,近视,结膜炎,视网膜病变,麦粒肿'),
    (10, '耳鼻咽喉科', '鼻炎、咽炎、中耳炎与耳鸣', '鼻塞,流涕,咽痛,耳鸣,耳痛,声音嘶哑',
     '过敏性鼻炎,慢性咽炎,中耳炎,扁桃体炎,鼻窦炎,耳鸣,声带息肉'),
]

# ── 钉住的演示场景医师（这 8 位带姓名与固定职称，其余程序化生成）──────────────
FIXED_DOCTORS = [
    dict(phone='20000001', name='陈建国', dept_id=1, title='主任医师', expert=1,
         gender='男', skill='慢性胃炎、消化道溃疡、幽门螺杆菌根除'),
    dict(phone='20000002', name='赵雪梅', dept_id=3, title='副主任医师', expert=0,
         gender='女', skill='偏头痛、眩晕、睡眠障碍'),
    dict(phone='20000003', name='周慧敏', dept_id=1, title='主治医师', expert=0,
         gender='女', skill='慢性胃炎、幽门螺杆菌感染、消化不良'),
    dict(phone='20000004', name='高志远', dept_id=1, title='住院医师', expert=0,
         gender='男', skill='消化道溃疡、肝胆常见病'),
    dict(phone='20000005', name='李国强', dept_id=2, title='主任医师', expert=1,
         gender='男', skill='腰椎间盘突出、骨折复位、关节置换'),
    dict(phone='20000006', name='孙倩', dept_id=2, title='主治医师', expert=0,
         gender='女', skill='颈肩腰腿痛、运动损伤、骨质疏松'),
    dict(phone='20000007', name='吴海东', dept_id=3, title='主任医师', expert=1,
         gender='男', skill='脑卒中、癫痫、帕金森病'),
    dict(phone='20000008', name='何静', dept_id=3, title='主治医师', expert=0,
         gender='女', skill='失眠、偏头痛、面神经炎'),
]

# 组长已建、不重建的两个账号（只给它们排班）
ORIGINAL_DOCTORS = [dict(phone='20000001', name='陈建国', dept_id=1, expert=1),
                    dict(phone='20000002', name='赵雪梅', dept_id=3, expert=0)]
ORIGINAL_PATIENTS = [('10000001', '王芳'), ('10000002', '李强')]

# 第 2 位管理员（组长建了 30000001，本文件补 30000002）
EXTRA_ADMIN = dict(phone='30000002', name='门诊管理员', account='30000002')
# 排班类操作日志挂在组长建的 30000001 名下（就是演示时登录的那个管理员账号）
ADMIN_PHONE = '30000001'

# 各科室补充人数：凑齐 45 位医师（1–3 科室已有固定医师，见 FIXED_DOCTORS）
DEPT_FILL = [(1, 2), (2, 2), (3, 2), (4, 5), (5, 4), (6, 4), (7, 5), (8, 4), (9, 4), (10, 5)]
TITLE_WEEK_SESSIONS = {'主任医师': 6, '副主任医师': 7, '主治医师': 8, '住院医师': 9}
TITLE_WEIGHT = [('主任医师', 14), ('副主任医师', 26), ('主治医师', 38), ('住院医师', 22)]

DEPT_SKILLS = {
    1: ['慢性胃炎、胃食管反流、幽门螺杆菌根除', '炎症性肠病、肠易激综合征',
        '脂肪肝、肝硬化、胆道疾病', '消化道早癌筛查、内镜治疗', '急性胰腺炎、消化性溃疡'],
    2: ['腰椎间盘突出、腰椎管狭窄', '膝关节置换、运动损伤', '骨折复位、创伤骨科',
        '颈椎病、肩周炎', '骨质疏松、足踝疾病', '脊柱侧弯、小儿骨科'],
    3: ['脑卒中二级预防、帕金森病', '癫痫、头痛', '认知障碍、阿尔茨海默病',
        '周围神经病、面神经炎', '失眠、焦虑相关躯体症状', '眩晕、前庭疾病'],
    4: ['高血压分级管理、难治性高血压', '冠心病、心绞痛', '心房颤动、早搏',
        '心力衰竭、心肌病', '高脂血症、动脉粥样硬化', '心脏起搏与介入术后随访'],
    5: ['慢性阻塞性肺疾病、肺功能康复', '支气管哮喘、过敏性咳嗽', '肺部感染、抗生素使用',
        '肺结节随访、早期肺癌筛查', '支气管扩张、咯血', '睡眠呼吸暂停'],
    6: ['2 型糖尿病、胰岛素调整', '甲状腺结节、甲亢、甲减', '痛风与高尿酸血症',
        '骨质疏松、代谢综合征', '肥胖管理、体重干预', '更年期激素紊乱'],
    7: ['小儿呼吸道感染、肺炎', '婴幼儿腹泻、喂养困难', '热性惊厥、抽搐',
        '儿童过敏、湿疹', '生长发育迟缓', '新生儿黄疸随访'],
    8: ['湿疹、特应性皮炎', '荨麻疹、药疹', '痤疮、面部皮炎', '银屑病、白癜风',
        '带状疱疹、真菌感染', '脱发、斑秃'],
    9: ['干眼症、视疲劳', '白内障围手术期', '青光眼、眼压管理', '近视防控、屈光矫正',
        '结膜炎、角膜炎', '糖尿病视网膜病变'],
    10: ['过敏性鼻炎、鼻窦炎', '慢性咽炎、扁桃体炎', '中耳炎、耳鸣',
         '声带息肉、声音嘶哑', '鼻出血、鼻中隔偏曲', '儿童腺样体肥大'],
}

SURNAME = ('王李张刘陈杨黄赵吴周徐孙马朱胡郭何高林罗郑梁谢宋唐许韩冯邓曹彭曾萧田董'
           '袁潘于蒋蔡余杜叶程苏魏吕丁任沈姚卢姜崔钟谭陆汪范金石廖贾夏韦付方白邹孟熊秦邱江尹薛')
GIVEN_M = ['伟', '强', '磊', '军', '洋', '勇', '杰', '涛', '明', '超', '刚', '平', '辉', '鹏',
           '华', '飞', '鑫', '波', '斌', '宇', '浩', '凯', '健', '俊', '帆', '帅', '旭', '宁',
           '阳', '建', '峰', '毅', '亮', '政', '航', '文博', '嘉豪', '子墨', '明远', '俊杰']
GIVEN_F = ['芳', '娜', '敏', '静', '丽', '艳', '娟', '霞', '秀英', '桂英', '丹', '萍', '红',
           '玲', '燕', '婷', '雪', '慧', '琳', '倩', '颖', '洁', '琼', '薇', '菁', '露', '悦',
           '欣', '嘉', '瑶', '璇', '菲', '淑华', '玉兰', '佳怡', '梦瑶', '若曦', '雅静', '诗涵']
ADDRESS_POOL = ['天津市和平区南京路', '天津市河西区友谊路', '天津市南开区卫津路',
                '天津市河东区中山门', '天津市红桥区西青道', '天津市河北区金钟河大街',
                '天津市北辰区京津公路', '天津市西青区宾水西道', '天津市津南区海河教育园',
                '天津市东丽区津塘路', '天津市滨海新区第三大街']
HISTORY_POOL = ['高血压 3 年', '2 型糖尿病', '慢性乙型肝炎病毒携带', '冠心病、心房颤动',
                '过敏性鼻炎', '甲状腺结节', '高脂血症', '慢性支气管炎', '偏头痛十余年',
                '焦虑状态', '胃溃疡病史', '腰椎间盘突出症']
ALLERGY_POOL = ['', '', '', '青霉素过敏', '磺胺类过敏', '头孢类过敏', '花粉过敏', '海鲜过敏']


def _rng(*parts):
    return random.Random('|'.join(str(p) for p in parts))


def _unique_names(count, rng, used):
    """生成不重复的中文姓名。"""
    out = []
    while len(out) < count:
        gender = rng.choice(['男', '女'])
        pool = GIVEN_M if gender == '男' else GIVEN_F
        name = rng.choice(SURNAME) + rng.choice(pool)
        if name in used:
            continue
        used.add(name)
        out.append((name, gender))
    return out


def _pick_title(rng):
    total = sum(w for _, w in TITLE_WEIGHT)
    n = rng.uniform(0, total)
    acc = 0
    for title, w in TITLE_WEIGHT:
        acc += w
        if n <= acc:
            return title
    return TITLE_WEIGHT[-1][0]


def build_directors():
    """返回 (NEW_DOCTORS, DOCTOR_META)：8 位固定 + 37 位生成，共 45 位。"""
    used = {d['name'] for d in FIXED_DOCTORS} | {n for _, n in ORIGINAL_PATIENTS}
    rng = _rng('doctors')
    names = _unique_names(DOCTOR_COUNT - len(FIXED_DOCTORS), rng, used)

    generated = []
    it = iter(names)
    seq = 8
    for dept_id, num in DEPT_FILL:
        dept_doctors = []
        for _ in range(num):
            seq += 1
            name, gender = next(it)
            title = _pick_title(rng)
            dept_doctors.append(dict(
                phone='%08d' % (20000000 + seq), name=name, dept_id=dept_id,
                title=title, expert=1 if title == '主任医师' else 0, gender=gender,
                skill=rng.choice(DEPT_SKILLS[dept_id])))
        # 每个科室至少一位主任医师（保证每科都有专家号可演示）
        experts = [d for d in dept_doctors if d['title'] == '主任医师']
        for d in dept_doctors:
            if len(experts) >= 1:
                break
            if d['title'] != '主任医师':
                d['title'], d['expert'] = '主任医师', 1
                experts.append(d)
        generated.extend(dept_doctors)

    new_doctors = [d for d in FIXED_DOCTORS if d['phone'] not in
                   {o['phone'] for o in ORIGINAL_DOCTORS}] + generated
    meta = ORIGINAL_DOCTORS + [dict(phone=d['phone'], name=d['name'], dept_id=d['dept_id'],
                                   expert=d['expert'], title=d['title']) for d in new_doctors]
    return new_doctors, meta


NEW_DOCTORS, DOCTOR_META = build_directors()
DOCTOR_BY_PHONE = {d['phone']: d for d in DOCTOR_META}
PHONES_DOCTOR = [d['phone'] for d in DOCTOR_META]


def build_patients():
    used = {d['name'] for d in DOCTOR_META} | {n for _, n in ORIGINAL_PATIENTS}
    rng = _rng('patients')
    names = _unique_names(PATIENT_COUNT - len(ORIGINAL_PATIENTS), rng, used)
    out = []
    for i, (name, gender) in enumerate(names):
        seq = 3 + i                      # 手机号 10000003 起，病历号与手机号尾号一致
        out.append(dict(
            phone='%08d' % (10000000 + seq), name=name, gender=gender,
            age=rng.randint(18, 82),
            id_card=correct_id_check_digit('120101%s%03d%d' % (
                date(1944 + rng.randint(0, 62), rng.randint(1, 12), rng.randint(1, 28))
                .strftime('%Y%m%d'), seq, rng.randint(0, 9))),
            allergy=rng.choice(ALLERGY_POOL),
            history=rng.choice(HISTORY_POOL) if rng.random() < 0.55 else '',
            address=rng.choice(ADDRESS_POOL),
            medical_no='M%05d' % seq))
    return out


NEW_PATIENTS = build_patients()
PHONES_PATIENT = [p[0] for p in ORIGINAL_PATIENTS] + [p['phone'] for p in NEW_PATIENTS]
# 需要「删掉再重建」的账号：本轮新建的医师与患者（组长原有的陈建国、赵雪梅、王芳、李强保留）
PHONES_OWN = [d['phone'] for d in NEW_DOCTORS] + [p['phone'] for p in NEW_PATIENTS]
PATIENT_GENDER = dict(ORIGINAL_PATIENTS)   # 仅用于打印，不参与业务


def order_no(seed_text):
    return 'REG' + hashlib.md5(seed_text.encode('utf-8')).hexdigest()[:29]


def slot_created_at(work_date, period):
    """排班在前 9 天生成，保证早于任何预约单下单时间。"""
    base = work_date - timedelta(days=9)
    return datetime.combine(base, time(9, 0) if period == '上午' else time(9, 30))


# ── 每位医师的每周出诊表（固定不变，重复生成结果一致）─────────────────────
def weekly_pattern(phone, title):
    rng = _rng('pattern', phone)
    size = TITLE_WEEK_SESSIONS.get(title, 5)
    combos = [(wd, p) for wd in range(7) for p in PERIODS]
    return set(rng.sample(combos, size))


PATTERNS = {}
for d in DOCTOR_META:
    title = DOCTOR_BY_PHONE[d['phone']]['title'] if 'title' in DOCTOR_BY_PHONE[d['phone']] else '副主任医师'
    PATTERNS[d['phone']] = weekly_pattern(d['phone'], title)

# 钉住的演示场景必须出诊
PINNED = {
    ('20000001', 1, '上午'): 'stop',      # 停诊，仍挂 2 张预约
    ('20000001', 2, '下午'): 'rebook',    # 取消后又重挂同一时段
    ('20000007', 2, '上午'): 'full',      # 专家号约满
    ('20000005', 3, '下午'): 'empty',     # 一个有号可约的空号源
}
for phone, offset, period in PINNED:
    PATTERNS[phone].add(((TODAY + timedelta(days=offset)).weekday(), period))


def build_plan(patient_phones):
    """返回 slots / appts；患者一律用手机号表示，写库时再换成 id。"""
    slots, appts = [], []
    now_local = datetime.now().replace(microsecond=0)
    usage = Counter()
    seq = 0

    for offset in range(-DAYS_BEFORE, DAYS_AFTER + 1):
        work_date = TODAY + timedelta(days=offset)
        weekday = work_date.weekday()
        for doc in DOCTOR_META:
            phone = doc['phone']
            meta = DOCTOR_BY_PHONE[phone]
            expert = 1 if doc['expert'] else 0
            for period in PERIODS:
                pinned = PINNED.get((phone, offset, period))
                if (weekday, period) not in PATTERNS[phone] and not pinned:
                    continue
                rng = _rng(phone, work_date, period)
                status = 1
                plan = None          # [(患者手机号, 状态, 提前小时)]

                if pinned == 'stop':
                    status = 0
                    plan = [(patient_phones[0], '预约', 20), (patient_phones[1], '预约', 26)]
                elif pinned == 'full':
                    plan = [(p, '预约', 30 + i * 3) for i, p in
                            enumerate(rng.sample(patient_phones, QUOTA[expert]))]
                elif pinned == 'empty':
                    plan = []
                elif pinned == 'rebook':
                    p = patient_phones[0]
                    plan = [(p, '已取消', 60), (patient_phones[1], '预约', 40), (p, '预约', 8)]

                if plan is None:
                    if offset < 0:
                        k = rng.choice([1, 2, 2, 3])
                    elif offset == 0:
                        k = rng.choice([1, 2, 3]) if period == '上午' else rng.choice([1, 2])
                    else:
                        k = rng.choice([1, 2, 3, 3])
                    # 优先挑挂号次数少的患者，避免少数人扛下全部预约
                    pool = sorted(patient_phones, key=lambda p: (usage[p], p))[:120]
                    plan = []
                    for p in rng.sample(pool, min(k, len(pool))):
                        roll = rng.random()
                        if offset < 0:
                            st = '爽约' if roll < 0.08 else ('已取消' if roll < 0.13 else '已就诊')
                        elif offset == 0 and period == '上午':
                            st = '已取号' if roll < 0.7 else '预约'
                        else:
                            st = '预约'
                        plan.append((p, st, rng.randint(2, 70)))

                for p, st, _ in plan:
                    if st in OCCUPIED:
                        usage[p] += 1

                occupied = len([x for x in plan if x[1] in OCCUPIED])
                total = QUOTA[expert]
                key = '%s|%s|%s' % (phone, work_date, period)
                slots.append(dict(
                    key=key, doctor_phone=phone, dept_id=doc['dept_id'],
                    work_date=work_date, period=period,
                    reg_type='专家' if expert else '普通',
                    total_quota=total, booked_qty=occupied,
                    remaining_quota=total - occupied,
                    fee=FEE[expert], status=status,
                    created_at=slot_created_at(work_date, period)))

                queue = 0
                for p, st, ahead in plan:
                    queue += 1
                    seq += 1
                    # 下单时间：未来号源散在「现在往前 3–60 小时」的不同分钟上，
                    # 当天/过去号源落在就诊日 08:30 之前，避免整屏同一分钟的假数据
                    if work_date > TODAY:
                        created = now_local - timedelta(hours=3 + (seq * 7) % 58,
                                                        minutes=(seq * 13) % 60)
                    else:
                        created = (datetime.combine(work_date, time(8, 30))
                                   - timedelta(hours=max(ahead, 3) + (seq * 7) % 20,
                                               minutes=(seq * 13) % 60))
                    appts.append(dict(
                        order_no=order_no('%s#%s#%s#%d' % (key, p, st, queue)),
                        patient_phone=p, doctor_phone=phone,
                        dept_id=doc['dept_id'], slot_key=key,
                        visit_date=work_date, period=period,
                        reg_type='专家' if expert else '普通',
                        queue_no=queue, fee=FEE[expert], status=st,
                        cancel_time=(created + timedelta(hours=2)) if st == '已取消' else None,
                        created_at=created))
    return slots, appts


def build_admin_logs(slots):
    """管理员对排班做过的动作（新增/修改/停诊），让操作日志页不止「预约挂号」一种动作。"""
    logs = []
    ordered = sorted(slots, key=lambda s: s['created_at'])
    for s in ordered[:18]:
        logs.append(dict(action='新增排班', target_type='slot', slot=s,
                         created_at=s['created_at'] + timedelta(minutes=4)))
    for s in ordered[18:22]:
        logs.append(dict(action='修改排班', target_type='slot', slot=s,
                         created_at=s['created_at'] + timedelta(hours=6)))
    for s in slots:
        if s['status'] == 0:
            logs.append(dict(action='停诊', target_type='slot', slot=s,
                             created_at=s['created_at'] + timedelta(hours=20)))
    return logs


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
    phones = [d['phone'] for d in DOCTOR_META] + PHONES_PATIENT
    assert len(set(phones)) == len(phones), '演示手机号重复'
    names = [d['name'] for d in DOCTOR_META] + [p['name'] for p in NEW_PATIENTS]
    assert len(set(names)) == len(names), '演示姓名重复'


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
        '-- 成员3 演示基础数据：%d 个科室 + %d 位医师 + %d 位患者 + 1 位管理员（密码统一 %s）' %
        (len(DEPARTMENTS), len(NEW_DOCTORS), len(NEW_PATIENTS), DEMO_PASSWORD),
        '-- 由 docs/sql/gen_demo_data.py 生成，可重复执行；只动本文件列出的手机号',
        '',
        'SET NAMES utf8mb4;',
        '',
        '-- 0. 科室（1–3 为原有，4–10 为补齐；已存在则只更新名称/说明/关键词）',
    ]
    for dept_id, name, alias, keywords, disease in DEPARTMENTS:
        L.append("INSERT INTO department (dept_id, dept_name, alias, description, disease_keywords, "
                 "status, created_at) VALUES (%d, %s, %s, %s, %s, 1, NOW()) "
                 "ON DUPLICATE KEY UPDATE dept_name = VALUES(dept_name), alias = VALUES(alias), "
                 "description = VALUES(description), disease_keywords = VALUES(disease_keywords);"
                 % (dept_id, q(name), q(alias), q(keywords), q(disease)))
    L += [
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
        'DELETE ad FROM admin ad JOIN sys_user u ON u.user_id = ad.admin_id WHERE u.phone = %s;'
        % q(EXTRA_ADMIN['phone']),
        'DELETE FROM sys_user WHERE phone IN %s;' % in_list(PHONES_OWN + [EXTRA_ADMIN['phone']]),
        '',
        '-- 2. 追加管理员（组长已有 30000001，本文件补 1 位；admin_id 复用 sys_user.user_id）',
        "INSERT INTO sys_user (name, phone, password, role_type, status) VALUES (%s, %s, %s, 0, 1);"
        % (q(EXTRA_ADMIN['name']), q(EXTRA_ADMIN['phone']), q(demo_hash())),
        'SET @uid = LAST_INSERT_ID();',
        'INSERT INTO admin (admin_id, account, created_at) VALUES (@uid, %s, NOW());'
        % q(EXTRA_ADMIN['account']),
        '',
        '-- 3. 演示医师（工作账号 %s–%s；is_expert 1=专家 0=普通）' %
        (NEW_DOCTORS[0]['phone'], NEW_DOCTORS[-1]['phone']),
    ]
    for d in NEW_DOCTORS:
        L.append("INSERT INTO sys_user (name, phone, password, role_type, status) "
                 "VALUES (%s, %s, %s, 2, 1);" % (q(d['name']), q(d['phone']), q(demo_hash())))
        L.append('SET @uid = LAST_INSERT_ID();')
        L.append("INSERT INTO doctor (doctor_id, dept_id, title, skill, work_status, gender, is_expert) "
                 "VALUES (@uid, %d, %s, %s, 1, %s, %d);"
                 % (d['dept_id'], q(d['title']), q(d['skill']), q(d['gender']), d['expert']))
    L += ['', '-- 4. 演示患者（手机号 %s–%s，病历号同尾号 Mxxxxx）' %
          (NEW_PATIENTS[0]['phone'], NEW_PATIENTS[-1]['phone'])]
    for p in NEW_PATIENTS:
        L.append("INSERT INTO sys_user (name, phone, password, role_type, status) "
                 "VALUES (%s, %s, %s, 1, 1);" % (q(p['name']), q(p['phone']), q(demo_hash())))
        L.append('SET @uid = LAST_INSERT_ID();')
        L.append("INSERT INTO patient (patient_id, id_card_no, gender, age, allergy, address, "
                 "medical_history, medical_no, created_at) "
                 "VALUES (@uid, %s, %s, %d, %s, %s, %s, %s, NOW());"
                 % (q(p['id_card']), q(p['gender']), p['age'], q(p['allergy'] or None),
                    q(p['address']), q(p['history'] or None), q(p['medical_no'])))
    L += ['', '-- 5. 自查：应返回 %d 与 %d' % (len(NEW_DOCTORS), len(NEW_PATIENTS)),
          "SELECT COUNT(*) FROM sys_user WHERE phone BETWEEN '%s' AND '%s';" %
          (NEW_DOCTORS[0]['phone'], NEW_DOCTORS[-1]['phone']),
          "SELECT COUNT(*) FROM sys_user WHERE phone BETWEEN '%s' AND '%s';" %
          (NEW_PATIENTS[0]['phone'], NEW_PATIENTS[-1]['phone']), '']
    return '\n'.join(L)


def sql_slots(slots, appts, admin_logs):
    L = [
        '-- 成员3 演示数据：排班号源 + 预约单 + 操作日志（由 docs/sql/gen_demo_data.py 生成）',
        '-- 覆盖 %d 位医师 × 今天前后各若干天；预约单挂在 %d 位患者上' %
        (len(DOCTOR_META), len(PHONES_PATIENT)),
        '-- 前提：先执行 seed_demo_base_data.sql 建好演示账号',
        '',
        'SET NAMES utf8mb4;',
        '',
        '-- 1. 只清演示医师名下的号源与预约单，以及它们产生的操作日志',
        'DELETE pa FROM pre_assessment pa JOIN appointment a ON a.appointment_id = pa.appointment_id',
        '  JOIN sys_user u ON u.user_id = a.doctor_id WHERE u.phone IN %s;' % in_list(PHONES_DOCTOR),
        'DELETE a FROM appointment a JOIN sys_user u ON u.user_id = a.doctor_id',
        '  WHERE u.phone IN %s;' % in_list(PHONES_DOCTOR),
        'DELETE s FROM schedule_slot s JOIN sys_user u ON u.user_id = s.doctor_id',
        '  WHERE u.phone IN %s;' % in_list(PHONES_DOCTOR),
        "DELETE FROM operation_log WHERE operator_type = '患者' "
        "AND action IN ('预约挂号', '取消预约');",
        "DELETE FROM operation_log WHERE operator_type = '管理员' AND target_type = 'slot';",
        '',
        '-- 2. 号源（医师用工作账号关联）',
    ]
    for s in slots:
        L.append(
            'INSERT INTO schedule_slot (doctor_id, dept_id, work_date, period, reg_type, total_quota, '
            'booked_qty, remaining_quota, fee, status, created_at) '
            "VALUES ((SELECT user_id FROM sys_user WHERE phone = %s), %d, %s, %s, %s, %d, %d, %d, %s, %d, %s);"
            % (q(s['doctor_phone']), s['dept_id'], q(s['work_date']), q(s['period']),
               q(s['reg_type']), s['total_quota'], s['booked_qty'], s['remaining_quota'],
               q(s['fee']), s['status'], q(s['created_at'])))
    L += ['', '-- 3. 预约单（号源按 医师+日期+时段 关联，患者按手机号关联）']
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
    L += ['', '-- 4. 操作日志（预约挂号/取消预约由患者产生）']
    for a in appts:
        L.append(
            'INSERT INTO operation_log (operator_id, operator_type, action, target_type, target_id, '
            'created_at) SELECT (SELECT user_id FROM sys_user WHERE phone = %s), \'患者\', %s, '
            '\'appointment\', a.appointment_id, %s FROM appointment a WHERE a.order_no = %s;'
            % (q(a['patient_phone']), q('取消预约' if a['status'] == '已取消' else '预约挂号'),
               q(a['created_at']), q(a['order_no'])))
    L += ['', '-- 5. 操作日志（管理员对排班的新增/修改/停诊）']
    for log in admin_logs:
        s = log['slot']
        L.append(
            'INSERT INTO operation_log (operator_id, operator_type, action, target_type, target_id, '
            'created_at) SELECT (SELECT user_id FROM sys_user WHERE phone = %s), \'管理员\', %s, '
            '\'slot\', s.slot_id, %s FROM schedule_slot s '
            'WHERE s.doctor_id = (SELECT user_id FROM sys_user WHERE phone = %s) '
            'AND s.work_date = %s AND s.period = %s;'
            % (q(ADMIN_PHONE), q(log['action']), q(log['created_at']),
               q(s['doctor_phone']), q(s['work_date']), q(s['period'])))
    L += ['', '-- 6. 自查：两条查询都应返回 0 行',
          'SELECT slot_id FROM schedule_slot WHERE booked_qty + remaining_quota <> total_quota;',
          'SELECT slot_id FROM schedule_slot WHERE booked_qty <> (SELECT COUNT(*) FROM appointment a '
          "WHERE a.slot_id = schedule_slot.slot_id AND a.status IN ('预约','已取号','已就诊','爽约'));", '']
    return '\n'.join(L)


def align_auto_increment():
    """把演示表的自增起点拉回「现有数据最大值 + 1」。

    背景：反复建/删临时验证数据会把 AUTO_INCREMENT 推到十万级，页面上的
    编号就会是「4、5、100283…」这种突兀数字。演示数据整批删掉后归位，
    重建出来的主键就是连续的小号（陈建国 4、赵雪梅 5 之后接着 6、7…）。
    """
    from django.db import connection
    tables = [('sys_user', 'user_id'), ('doctor', 'doctor_id'), ('patient', 'patient_id'),
              ('schedule_slot', 'slot_id'), ('appointment', 'appointment_id'),
              ('operation_log', 'log_id')]
    with connection.cursor() as cur:
        for table, col in tables:
            cur.execute('SELECT IFNULL(MAX(%s), 0) + 1 FROM %s' % (col, table))
            nxt = cur.fetchone()[0]
            cur.execute('ALTER TABLE %s AUTO_INCREMENT = %d' % (table, nxt))
            print('  %s 自增起点 → %d' % (table, nxt))


def apply_to_db(slots, appts, admin_logs):
    import django
    os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'medical_platform.settings')
    sys.path.insert(0, REPO)
    django.setup()
    from django.db import transaction
    from django.utils import timezone
    from core.models import (SysUser, Patient, Doctor, Department, Admin, ScheduleSlot,
                             Appointment, PreAssessment, OperationLog)

    tz = timezone.get_current_timezone()
    with transaction.atomic():
        # 号段 2000xxxx（医师）/ 1000xxxx（患者）是本项目演示账号专用（组长原有的
        # 20000001/2、10000001/2 在保留名单里）。每次重跑都把号段内所有账号算进来，
        # 避免上一版更大的数据量残留在库里。
        seg_doctor = set(SysUser.objects.filter(phone__startswith='2000')
                         .values_list('phone', flat=True))
        seg_patient = set(SysUser.objects.filter(phone__startswith='1000')
                          .values_list('phone', flat=True))
        legacy_doctor = sorted(seg_doctor - set(PHONES_DOCTOR))
        legacy_patient = sorted(seg_patient - set(PHONES_PATIENT))
        doc_scope = list(set(PHONES_DOCTOR) | seg_doctor)
        own_delete = list(set(PHONES_OWN) | set(legacy_doctor) | set(legacy_patient))

        doc_ids = list(SysUser.objects.filter(phone__in=doc_scope)
                       .values_list('user_id', flat=True))
        PreAssessment.objects.filter(appointment__doctor_id__in=doc_ids).delete()
        Appointment.objects.filter(doctor_id__in=doc_ids).delete()
        ScheduleSlot.objects.filter(doctor_id__in=doc_ids).delete()
        OperationLog.objects.filter(operator_type='患者',
                                    action__in=('预约挂号', '取消预约')).delete()
        OperationLog.objects.filter(operator_type='管理员', target_type='slot').delete()
        own_ids = list(SysUser.objects.filter(phone__in=own_delete)
                       .values_list('user_id', flat=True))
        Doctor.objects.filter(doctor_id__in=own_ids).delete()
        Patient.objects.filter(patient_id__in=own_ids).delete()
        extra_admin_id = list(SysUser.objects.filter(phone=EXTRA_ADMIN['phone'])
                              .values_list('user_id', flat=True))
        Admin.objects.filter(admin_id__in=extra_admin_id).delete()
        SysUser.objects.filter(phone__in=own_delete + [EXTRA_ADMIN['phone']]).delete()
        if legacy_doctor or legacy_patient:
            print('  清理上一版残留账号：医师 %d 位、患者 %d 位'
                  % (len(legacy_doctor), len(legacy_patient)))

    # DDL 会隐式提交，必须放在删除事务之外、插入之前
    align_auto_increment()

    with transaction.atomic():

        # 科室：1–3 已存在，4–10 补齐；已存在就更新说明与关键词
        now_dept = timezone.now()
        for dept_id, name, alias, keywords, disease in DEPARTMENTS:
            Department.objects.get_or_create(
                dept_id=dept_id,
                defaults=dict(dept_name=name, alias=alias, description=keywords,
                              disease_keywords=disease, status=1, created_at=now_dept))
            Department.objects.filter(dept_id=dept_id).update(
                dept_name=name, alias=alias, description=keywords,
                disease_keywords=disease, status=1)

        # 第 2 位管理员
        extra = SysUser.objects.create(name=EXTRA_ADMIN['name'], phone=EXTRA_ADMIN['phone'],
                                       password=demo_hash(), role_type=0, status=1)
        Admin.objects.create(admin_id=extra.user_id, account=EXTRA_ADMIN['account'],
                             created_at=timezone.now())

        # 账号：批量插入后按手机号回查主键，比逐条 create 快得多
        SysUser.objects.bulk_create(
            [SysUser(name=d['name'], phone=d['phone'], password=demo_hash(), role_type=2, status=1)
             for d in NEW_DOCTORS], batch_size=200)
        SysUser.objects.bulk_create(
            [SysUser(name=p['name'], phone=p['phone'], password=demo_hash(), role_type=1, status=1)
             for p in NEW_PATIENTS], batch_size=200)
        uid = dict(SysUser.objects.filter(phone__in=PHONES_DOCTOR + PHONES_PATIENT)
                   .values_list('phone', 'user_id'))

        Doctor.objects.bulk_create(
            [Doctor(doctor_id=uid[d['phone']], dept_id=d['dept_id'], title=d['title'],
                    skill=d['skill'], work_status=1, gender=d['gender'], is_expert=d['expert'])
             for d in NEW_DOCTORS], batch_size=200)
        now = timezone.now()
        Patient.objects.bulk_create(
            [Patient(patient_id=uid[p['phone']], id_card_no=p['id_card'], gender=p['gender'],
                     age=p['age'], allergy=p['allergy'] or None, address=p['address'],
                     medical_history=p['history'] or None, medical_no=p['medical_no'],
                     created_at=now)
             for p in NEW_PATIENTS], batch_size=200)

        ScheduleSlot.objects.bulk_create(
            [ScheduleSlot(doctor_id=uid[s['doctor_phone']], dept_id=s['dept_id'],
                          work_date=s['work_date'], period=s['period'], reg_type=s['reg_type'],
                          total_quota=s['total_quota'], booked_qty=s['booked_qty'],
                          remaining_quota=s['remaining_quota'], fee=s['fee'], status=s['status'],
                          created_at=timezone.make_aware(s['created_at'], tz))
             for s in slots], batch_size=500)
        slot_ids = {(x.doctor_id, x.work_date, x.period): x.slot_id
                    for x in ScheduleSlot.objects.filter(
                        doctor_id__in=[uid[p] for p in PHONES_DOCTOR])}

        Appointment.objects.bulk_create(
            [Appointment(order_no=a['order_no'], patient_id=uid[a['patient_phone']],
                         doctor_id=uid[a['doctor_phone']], dept_id=a['dept_id'],
                         slot_id=slot_ids[(uid[a['doctor_phone']], a['visit_date'], a['period'])],
                         visit_date=a['visit_date'], period=a['period'], reg_type=a['reg_type'],
                         queue_no=a['queue_no'], fee=a['fee'], status=a['status'],
                         cancel_time=(timezone.make_aware(a['cancel_time'], tz)
                                      if a['cancel_time'] else None),
                         created_at=timezone.make_aware(a['created_at'], tz))
             for a in appts], batch_size=500)

        order_to_id = dict(Appointment.objects.filter(order_no__in=[a['order_no'] for a in appts])
                           .values_list('order_no', 'appointment_id'))
        OperationLog.objects.bulk_create(
            [OperationLog(operator_id=uid[a['patient_phone']], operator_type='患者',
                          action='取消预约' if a['status'] == '已取消' else '预约挂号',
                          target_type='appointment', target_id=order_to_id[a['order_no']],
                          created_at=timezone.make_aware(a['created_at'], tz))
             for a in appts], batch_size=500)

        admin_id = (SysUser.objects.filter(phone=ADMIN_PHONE)
                    .values_list('user_id', flat=True).first())
        if admin_id:
            OperationLog.objects.bulk_create(
                [OperationLog(operator_id=admin_id, operator_type='管理员',
                              action=log['action'], target_type='slot',
                              target_id=slot_ids[(uid[log['slot']['doctor_phone']],
                                                  log['slot']['work_date'],
                                                  log['slot']['period'])],
                              created_at=timezone.make_aware(log['created_at'], tz))
                 for log in admin_logs], batch_size=200)


if __name__ == '__main__':
    if ALIGN_ONLY:
        # 只把自增起点拉回「现有最大值 + 1」（跑完回归脚本后单独执行即可）
        import django
        os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'medical_platform.settings')
        sys.path.insert(0, REPO)
        django.setup()
        align_auto_increment()
        sys.exit(0)

    slots, appts = build_plan(PHONES_PATIENT)
    admin_logs = build_admin_logs(slots)
    self_check(slots, appts)

    with open(SQL_BASE, 'w', encoding='utf-8', newline='\n') as f:
        f.write(sql_base())
    with open(SQL_SLOT, 'w', encoding='utf-8', newline='\n') as f:
        f.write(sql_slots(slots, appts, admin_logs))

    print('SQL 已生成：')
    print(' ', SQL_BASE)
    print(' ', SQL_SLOT)
    print('科室 %d 个、医师 %d 位（专家 %d）、患者 %d 位、管理员 2 位'
          % (len(DEPARTMENTS), len(DOCTOR_META), sum(1 for d in DOCTOR_META if d['expert']),
             len(PHONES_PATIENT)))
    print('号源 %d 条、预约单 %d 条、操作日志 %d 条（其中排班类 %d）'
          % (len(slots), len(appts), len(appts) + len(admin_logs), len(admin_logs)))
    print('科室分布:', dict(Counter(d['dept_id'] for d in DOCTOR_META)))
    print('预约单状态:', dict(Counter(a['status'] for a in appts)))
    print('停诊号源:', [s['key'] for s in slots if s['status'] == 0])
    print('满号号源:', [s['key'] for s in slots if s['remaining_quota'] == 0 and s['status'] == 1])

    if APPLY:
        apply_to_db(slots, appts, admin_logs)
        print('已写入本地库。')
