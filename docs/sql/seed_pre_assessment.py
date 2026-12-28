# -*- coding: utf-8 -*-
"""补齐演示用 AI 预问诊数据（医生端接诊详情、AI 摘要复核需要）。

为什么单独一个脚本：docs/sql 下的演示数据生成器（gen_demo_data.py）只
DELETE pre_assessment，不生成数据 —— 所以按 README 初始化完库以后，
pre_assessment 表是空的，医生端每张待诊单都只能走"无预问诊记录"分支，
AI 摘要、风险分级、复核结论都没法演示。

用法（在项目根目录，用带 Django 的解释器）：
    .venv\\Scripts\\python.exe docs\\sql\\seed_pre_assessment.py            # 只预览，不写库
    .venv\\Scripts\\python.exe docs\\sql\\seed_pre_assessment.py --apply    # 真正写入

参数：
    --apply            实际写库（默认只统计不写）
    --force            已有预问诊的预约单也重写（默认跳过）
    --start YYYY-MM-DD 起始就诊日（默认取库内最早未就诊预约日）
    --end   YYYY-MM-DD 结束就诊日（默认起始日 + 2 天）

顺序建议：先执行 gen_demo_data.py --apply（它会清空预问诊），再跑本脚本。
"""

from __future__ import annotations

import argparse
import datetime
import os
import sys

BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, BASE_DIR)
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'medical_platform.settings')

import django  # noqa: E402

django.setup()

from django.conf import settings  # noqa: E402

from core.models import Appointment, Department, PreAssessment  # noqa: E402

# 每个科室三套模板：主诉 / 现病史 / 风险分级
# 注意库里有 CHECK 约束 chk_pre_risk：risk_level 只能取 高危 / 中低危
TEMPLATES = {
    1: [  # 消化内科
        ('反复上腹隐痛 3 天', '3 天前无明显诱因出现上腹隐痛，进食后加重，可自行缓解；无反酸烧心，无呕血黑便，无发热。', '中低危'),
        ('腹胀伴嗳气 1 周', '1 周来进食后腹胀明显，伴嗳气，食欲下降；大便 1 次/日，成形，体重无明显下降。', '中低危'),
        ('腹泻 2 天，每日 4 次', '2 天前进食生冷后出现腹泻，稀水样便，每日 4 次；无黏液脓血，无发热及明显脱水。', '中低危'),
    ],
    2: [  # 骨科
        ('右膝关节疼痛 2 周', '2 周来右膝上下楼梯时疼痛，休息后缓解，无明显肿胀；无外伤史，无发热。', '中低危'),
        ('腰部酸痛 1 月，久坐加重', '1 月来腰部酸痛，久坐及弯腰时加重；无下肢麻木无力，无夜间痛醒。', '中低危'),
        ('左踝扭伤后肿痛 3 天', '3 天前下楼梯扭伤左踝，当即肿痛，可勉强行走；已冷敷，肿胀略有减轻，无畸形。', '中低危'),
    ],
    3: [  # 神经内科
        ('间断头晕 1 周', '1 周来间断头晕，多于起身时明显，持续数分钟，伴睡眠差；无肢体无力、无言语不利。', '中低危'),
        ('偏侧头痛 3 天', '3 天来右侧颞部搏动性头痛，每次持续 1—2 小时，伴畏光；无发热、无呕吐、无颈项强直。', '中低危'),
        ('手部麻木 2 周', '2 周来双手夜间麻木，活动后缓解；无肌力下降，无行走不稳。', '中低危'),
    ],
    4: [  # 心血管内科
        ('活动后胸闷 3 天', '3 天来快走或上楼时胸闷，休息 3—5 分钟可缓解；无持续性胸痛，无冷汗及放射痛。', '高危'),
        ('心悸 1 周，阵发性', '1 周来阵发性心悸，每次数分钟，与情绪紧张有关；无晕厥、无黑矇。', '中低危'),
        ('血压控制不佳 1 月', '高血压病史 5 年，近 1 月家庭自测血压 150—160/90—95 mmHg；无明显头晕头痛，服药不规律。', '高危'),
    ],
    5: [  # 呼吸内科
        ('咳嗽咳痰 5 天', '5 天来咳嗽，咳白色黏痰，夜间及晨起明显；无发热、无咯血、无呼吸困难。', '中低危'),
        ('咽痒干咳 2 周', '2 周来咽痒伴干咳，遇冷空气加重，无明显咳痰；无发热、无胸闷气促。', '中低危'),
        ('发热伴咳嗽 2 天', '2 天来发热，最高 38.3℃，伴咳嗽、乏力；服退热药后可降至正常，无呼吸困难。', '高危'),
    ],
    6: [  # 内分泌科
        ('口干多饮 1 月，体重下降 2 kg', '1 月来口干多饮，夜尿 2—3 次，体重下降约 2 kg；无恶心呕吐、无意识改变。', '高危'),
        ('血糖偏高复查', '2 年前诊断 2 型糖尿病，口服二甲双胍；近期空腹血糖 7.5—8.2 mmol/L，无低血糖发作。', '中低危'),
        ('颈部增粗伴心慌 3 月', '3 月来颈部渐增粗，伴心慌、多汗、易饥，体重下降 3 kg；无眼突、无声音嘶哑。', '中低危'),
    ],
    7: [  # 儿科
        ('发热 2 天，最高 38.5℃', '2 天来发热，最高 38.5℃，服退热药可降至正常，精神尚可；伴轻咳，无抽搐、无皮疹。', '高危'),
        ('咳嗽 4 天，夜间加重', '4 天来咳嗽，夜间及活动后加重，有痰不易咳出；无发热，进食尚可，无气喘。', '中低危'),
        ('腹痛 1 天，脐周为主', '1 天来脐周阵发性腹痛，无固定压痛点；排便 1 次，无发热、无呕吐、无血便。', '中低危'),
    ],
    8: [  # 皮肤科
        ('躯干皮疹伴瘙痒 4 天', '4 天前进食海鲜后躯干出现红色皮疹，伴明显瘙痒，无发热；无呼吸不畅、无面部肿胀。', '中低危'),
        ('面部红斑 1 周', '1 周来双颊红斑，遇热加重，轻度瘙痒；无关节痛、无发热。', '中低危'),
        ('足趾间脱皮瘙痒 1 月', '1 月来双足趾间脱皮、瘙痒，夏季加重；无红肿渗液、无发热。', '中低危'),
    ],
    9: [  # 眼科
        ('右眼红痛 3 天', '3 天来右眼红痛、畏光流泪，晨起分泌物增多；视力无明显下降，无眼外伤。', '中低危'),
        ('双眼干涩 2 周', '2 周来双眼干涩、异物感，长时间用眼后加重；无眼痛、无视力骤降。', '中低危'),
        ('右眼视物模糊 1 周', '1 周来右眼视物模糊，休息后无缓解；无眼红痛、无视野缺损。', '高危'),
    ],
    10: [  # 耳鼻咽喉科
        ('咽痛伴鼻塞 5 天', '5 天来咽痛、鼻塞、流清涕，吞咽时疼痛加重；无发热、无呼吸困难、无张口受限。', '中低危'),
        ('耳鸣 2 周', '2 周来右耳耳鸣，安静时明显，伴轻度听力下降；无眩晕、无耳流脓。', '中低危'),
        ('鼻塞流脓涕 10 天', '10 天来鼻塞、流黄脓涕，伴头面部胀痛；无发热、无视力改变。', '中低危'),
    ],
}

ALLERGY = ['否认药物及食物过敏史', '否认药物及食物过敏史', '青霉素过敏（皮试阳性）',
           '花粉过敏，季节性发作', '否认药物及食物过敏史']
PAST = ['否认高血压、糖尿病及手术史', '否认重大疾病史，无手术史，无输血史',
        '高血压病史 5 年，规律服用降压药', '2 型糖尿病 2 年，口服二甲双胍',
        '否认高血压、糖尿病及手术史']

EMPTY_EVERY = 7  # 每 7 张留 1 张空，用来演示"无预问诊记录"分支


def _parse_date(text):
    return datetime.datetime.strptime(text, '%Y-%m-%d').date() if text else None


def _aware(moment):
    if settings.USE_TZ and moment.tzinfo is None:
        from django.utils import timezone
        return timezone.make_aware(moment)
    return moment


def main():
    parser = argparse.ArgumentParser(description='补齐演示用预问诊数据')
    parser.add_argument('--apply', action='store_true', help='实际写库（默认只预览）')
    parser.add_argument('--force', action='store_true', help='已有预问诊也重写')
    parser.add_argument('--start', help='起始就诊日 YYYY-MM-DD')
    parser.add_argument('--end', help='结束就诊日 YYYY-MM-DD')
    args = parser.parse_args()

    start = _parse_date(args.start)
    end = _parse_date(args.end)
    if start is None:
        first = (Appointment.objects
                 .filter(status='预约')
                 .order_by('visit_date')
                 .values_list('visit_date', flat=True)
                 .first())
        start = first or datetime.date.today()
    if end is None:
        end = start + datetime.timedelta(days=2)

    dept_names = dict(Department.objects.values_list('dept_id', 'dept_name'))
    rows = list(Appointment.objects
                .filter(status='预约', visit_date__gte=start, visit_date__lte=end)
                .order_by('visit_date', 'appointment_id'))
    existing = set(PreAssessment.objects.values_list('appointment_id', flat=True))

    total_existing = PreAssessment.objects.count()
    print('库内预问诊现有 %d 条；本轮候选待诊单 %d 张（%s ~ %s）'
          % (total_existing, len(rows), start, end))

    todo, skipped_empty, skipped_exists = [], 0, 0
    for a in rows:
        aid = a.appointment_id
        if aid in existing and not args.force:
            skipped_exists += 1
            continue
        if aid % EMPTY_EVERY == 0:
            skipped_empty += 1
            continue
        tpls = TEMPLATES.get(a.dept_id, TEMPLATES[1])
        chief, illness, risk = tpls[aid % len(tpls)]
        allergy = ALLERGY[aid % len(ALLERGY)]
        past = PAST[aid % len(PAST)]
        dept_name = dept_names.get(a.dept_id, '')
        summary = ('患者主诉%s，病程与伴随症状见现病史；过敏史%s，既往史已记录；'
                   '风险分级为%s，建议按预约时段到%s门诊就诊。'
                   % (chief, allergy, risk, dept_name))
        report = ('【主诉】%s\n【现病史】%s\n【过敏史】%s\n【既往史】%s\n'
                  '【就医科室】%s\n【风险分级】%s'
                  % (chief, illness, allergy, past, dept_name, risk))
        created = _aware(datetime.datetime.combine(a.visit_date, datetime.time(9, 0))
                         - datetime.timedelta(days=1))
        todo.append(PreAssessment(
            appointment_id=aid, chief_complaint=chief, present_illness=illness,
            allergy_history=allergy, past_history=past, matched_dept=dept_name,
            risk_level=risk, ai_summary=summary, structured_report=report,
            created_at=created))

    high = sum(1 for p in todo if p.risk_level == '高危')
    print('拟写入 %d 条（高危 %d / 中低危 %d）；留空 %d 条；已有跳过 %d 条'
          % (len(todo), high, len(todo) - high, skipped_empty, skipped_exists))

    if not args.apply:
        print('预览模式未写库。加 --apply 生效。')
        return
    if not todo:
        print('没有需要写入的记录。')
        return
    PreAssessment.objects.bulk_create(todo, batch_size=200)
    print('已写入 %d 条，库内合计 %d 条。' % (len(todo), PreAssessment.objects.count()))


if __name__ == '__main__':
    main()
