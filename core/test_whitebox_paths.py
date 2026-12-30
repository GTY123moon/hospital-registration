# -*- coding: utf-8 -*-
"""白盒基本路径测试（实验八 4.3.1 基本路径测试）。

选取 5 个核心函数，先给出控制流节点/边与环形复杂度，再逐条基本路径落成用例。
节点-边关系保存在下方 PATH_TABLES 中，可直接用于后续绘制控制流图。

约定：
- 每个 test_ 方法对应 PATH_TABLES 中的一条基本路径编号（fN_pM）；
- 断言既检查返回值/异常类型与文案，也检查数据库副作用，避免“只测返回码”。
"""

import datetime
from decimal import Decimal
from unittest import mock

from django.db import IntegrityError
from django.utils import timezone

from core.account_security import validate_password_strength
from core.booking_service import BookingError, create_appointment
from core.checkin_service import CheckinError, _ensure_can_checkin
from core.schedule_utils import is_visit_ended
from core.test_support import RegDBTestCase

# ---------------------------------------------------------------------------
# 1) validate_password_strength —— core/account_security.py:48
#    判定：D1 空值、D2 长度<8、D3 含字母、D4 含数字；单出口。
#    N=11（入口+4 判定+5 返回+出口），E=14，V(G)=E-N+2=5
# ---------------------------------------------------------------------------
PWD_PATHS = {
    'P1': ('D1(T) -> R1', "密码为空字符串，返回“密码不能为空”"),
    'P2': ('D1(F) D2(T) -> R2', "长度不足 8 位"),
    'P3': ('D1(F) D2(F) D3(F) -> R3', "8 位纯数字，缺英文字母"),
    'P4': ('D1(F) D2(F) D3(T) D4(F) -> R4', "8 位纯字母，缺数字"),
    'P5': ('D1(F) D2(F) D3(T) D4(T) -> R5', "字母+数字且长度达标，返回 None"),
}

# ---------------------------------------------------------------------------
# 2) is_visit_ended —— core/schedule_utils.py:173
#    判定：D1 无日期、D2 早于今天、D3 晚于今天、D4 时段不可解析、D5 已过终点
#    N=13，E=17，V(G)=6
# ---------------------------------------------------------------------------
VISIT_ENDED_PATHS = {
    'P1': ('D1(T) -> R1', '无就诊日期，返回 False'),
    'P2': ('D1(F) D2(T) -> R2', '就诊日期早于今天，返回 True'),
    'P3': ('D1(F) D2(F) D3(T) -> R3', '就诊日期晚于今天，返回 False'),
    'P4': ('D1(F) D2(F) D3(F) D4(T) -> R4', '当天且时段不可解析，返回 False'),
    'P5': ('D1(F) D2(F) D3(F) D4(F) D5(T) -> R5', '当天上午且已过 12:00，返回 True'),
    'P6': ('D1(F) D2(F) D3(F) D4(F) D5(F) -> R6', '当天上午且未到 12:00，返回 False'),
}

# ---------------------------------------------------------------------------
# 3) _read_slot_form —— adminpanel/schedule_views.py:260
#    判定：D1 医生编号非数字、D2 医生不存在、D3 审核未通过、D4 科室不存在、
#          D5 科室停诊、D6 科室与医生不匹配、D7 日期缺失/非法、D8 日期早于今天、
#          D9 时段非法、D10 总号源非数字、D11 总号源<=0、D12 总号源>200、
#          D13 挂号费非数字、D14 挂号费<0、D15 挂号费>9999.99、
#          D16 总号源<已占用、D17 同医生同日期同时段重复
#    N=39，E=55，V(G)=E-N+2=18
# ---------------------------------------------------------------------------
SLOT_FORM_PATHS = {
    'P1': '全部判定为假，返回数据与空错误列表',
    'P2': 'D1(T)：医生编号非数字',
    'P3': 'D1(F) D2(T)：医生不存在',
    'P4': 'D1(F) D2(F) D3(T)：医生审核未通过',
    'P5': 'D1(F) D2(F) D3(F) D4(T)：医生未分配科室',
    'P6': 'D1(F)..D4(F) D5(T)：科室停诊',
    'P7': 'D1(F)..D5(F) D6(T)：科室与医生不匹配',
    'P8': 'D7(T)：日期缺失或格式非法',
    'P9': 'D7(F) D8(T)：出诊日期早于今天',
    'P10': 'D9(T)：时段非法',
    'P11': 'D10(T)：总号源非数字',
    'P12': 'D10(F) D11(T)：总号源为 0',
    'P13': 'D10(F) D11(F) D12(T)：总号源超过 200',
    'P14': 'D13(T)：挂号费非数字',
    'P15': 'D13(F) D14(T)：挂号费为负',
    'P16': 'D13(F) D14(F) D15(T)：挂号费超过上限',
    'P17': 'D16(T)：编辑时总号源小于已占用',
    'P18': 'D17(T)：同医生同日期同时段重复排班',
}

# ---------------------------------------------------------------------------
# 4) create_appointment —— core/booking_service.py:66
#    判定：D1 患者账号无效、D2 患者档案缺失、D3 号源不存在、D4 排班停诊、
#          D5 日期已过期、D6 当天未放行、D7 当天时段已结束、D8 号源已约满、
#          D9 科室停用、D10 医生不可用、D11 医生与排班科室不一致、
#          D12 同号源重复预约、D13 同日时段重叠、D14 唯一索引竞态
#    N=34，E=47，V(G)=E-N+2=15
# ---------------------------------------------------------------------------
CREATE_APPT_PATHS = {
    'P1': 'D1(T)：患者账号无效或已停用',
    'P2': 'D1(F) D2(T)：患者档案不存在',
    'P3': 'D3(T)：号源不存在',
    'P4': 'D4(T)：排班已停诊',
    'P5': 'D5(T)：号源日期早于今天',
    'P6': 'D6(T)：当天号源未开启当日挂号',
    'P7': 'D7(T)：当天号源但时段已结束',
    'P8': 'D8(T)：号源已约满',
    'P9': 'D9(T)：科室已停用',
    'P10': 'D10(T)：医生账号不可用',
    'P11': 'D11(T)：医生与排班科室不一致',
    'P12': 'D12(T)：同一号源已有有效预约',
    'P13': 'D13(T)：同一天时段重叠',
    'P14': 'D14(T)：唯一索引竞态转业务异常',
    'P15': '全部为假：预约成功、号源扣减、写日志',
    'P16': '成功分支（已取消历史单）：队列号重新从 1 排',
    'P17': '成功分支（admin_mode）：患者停用仍可代挂',
}

# ---------------------------------------------------------------------------
# 5) _ensure_can_checkin —— core/checkin_service.py:58
#    判定：D1 已取号、D2 已取消、D3 已就诊、D4 爽约、D5 状态非法、
#          D6 排班停诊/不存在、D7 未到取号时间、D8 时段已结束、
#          D9 存在未完成现场就诊
#    N=22，E=31，V(G)=E-N+2=11
# ---------------------------------------------------------------------------
CHECKIN_PATHS = {
    'P1': 'D1(T)：已取号，幂等返回 already',
    'P2': 'D2(T)：已取消，抛 cancelled',
    'P3': 'D3(T)：已就诊，抛 finished',
    'P4': 'D4(T)：爽约，抛 noshow',
    'P5': 'D5(T)：其他非法状态，抛 invalid_status',
    'P6': 'D6(T)：排班已停诊，抛 stopped',
    'P7': 'D7(T)：未到取号时间，抛 too_early',
    'P8': 'D8(T)：时段已结束，抛 expired',
    'P9': 'D8(F) 但 is_visit_ended 为真，抛 expired',
    'P10': 'D9(T)：存在未完成现场就诊，抛 busy',
    'P11': '全部为假：返回 open',
}


def _freeze(module, hour, minute=0):
    """把指定模块里的 timezone.now 冻结到今天的某个时刻。"""
    fixed = timezone.localtime().replace(hour=hour, minute=minute,
                                        second=0, microsecond=0)
    return mock.patch('%s.timezone.now' % module, return_value=fixed)


class PasswordStrengthPathTests(RegDBTestCase):
    """F1 基本路径。"""

    def test_f1_p1_empty(self):
        self.assertEqual(validate_password_strength(''), '密码不能为空')
        self.assertEqual(validate_password_strength(None), '密码不能为空')

    def test_f1_p2_too_short(self):
        self.assertEqual(validate_password_strength('ab1'), '密码长度至少为 8 位')

    def test_f1_p3_no_letter(self):
        self.assertEqual(validate_password_strength('12345678'), '密码必须包含英文字母')

    def test_f1_p4_no_digit(self):
        self.assertEqual(validate_password_strength('abcdefgh'), '密码必须包含数字')

    def test_f1_p5_ok(self):
        self.assertIsNone(validate_password_strength('abc12345'))


class IsVisitEndedPathTests(RegDBTestCase):
    """F2 基本路径（纯日期/时段判定，不依赖系统真实时间）。"""

    def _now(self, hour, minute=0):
        return timezone.localtime().replace(hour=hour, minute=minute,
                                            second=0, microsecond=0)

    def test_f2_p1_no_date(self):
        self.assertFalse(is_visit_ended(None, '上午', now=self._now(10)))

    def test_f2_p2_past_date(self):
        yesterday = timezone.localdate() - datetime.timedelta(days=1)
        self.assertTrue(is_visit_ended(yesterday, '上午', now=self._now(8)))

    def test_f2_p3_future_date(self):
        tomorrow = timezone.localdate() + datetime.timedelta(days=1)
        self.assertFalse(is_visit_ended(tomorrow, '上午', now=self._now(23)))

    def test_f2_p4_unknown_period(self):
        today = timezone.localdate()
        self.assertFalse(is_visit_ended(today, '未知时段', now=self._now(23)))

    def test_f2_p5_after_period_end(self):
        today = timezone.localdate()
        self.assertTrue(is_visit_ended(today, '上午', now=self._now(12, 0)))

    def test_f2_p6_before_period_end(self):
        today = timezone.localdate()
        self.assertFalse(is_visit_ended(today, '上午', now=self._now(11, 59)))


class SlotFormPathTests(RegDBTestCase):
    """F3 基本路径：排班表单校验。"""

    def setUp(self):
        super().setUp()
        self.dept = self.make_dept()
        self.doctor = self.make_doctor(is_expert=1)
        self.tomorrow = (timezone.localdate()
                         + datetime.timedelta(days=1)).isoformat()

    def _post(self, **kw):
        data = {
            'dept_id': '1', 'doctor_id': '201', 'work_date': self.tomorrow,
            'period': '上午', 'total_quota': '10', 'fee': '20',
        }
        data.update(kw)
        return data

    def _read(self, post, slot=None):
        from adminpanel.schedule_views import _read_slot_form
        return _read_slot_form(post, slot=slot)

    def test_f3_p1_happy(self):
        data, errors = self._read(self._post())
        self.assertEqual(errors, [])
        self.assertEqual(data['doctor_id'], 201)
        self.assertEqual(data['dept_id'], 1)
        self.assertEqual(data['reg_type'], '专家')  # 号别由医生档案带出
        self.assertEqual(data['total_quota'], 10)
        self.assertEqual(data['fee'], Decimal('20.00'))

    def test_f3_p2_doctor_not_number(self):
        _, errors = self._read(self._post(doctor_id='abc'))
        self.assertIn('请选择出诊医生', errors)

    def test_f3_p3_doctor_missing(self):
        _, errors = self._read(self._post(doctor_id='999'))
        self.assertIn('所选医生不存在', errors)

    def test_f3_p4_doctor_not_audited(self):
        self.make_doctor(doctor_id=202, audit_status='待审核', name='赵医生')
        _, errors = self._read(self._post(doctor_id='202'))
        self.assertTrue(any('注册审核状态' in e for e in errors), errors)

    def test_f3_p5_doctor_without_dept(self):
        # 医生所属科室在科室表中不存在（脏数据场景），校验应拦住
        self.make_doctor(doctor_id=203, name='钱医生')
        self.exec_sql('SET FOREIGN_KEY_CHECKS = 0')
        self.exec_sql('UPDATE doctor SET dept_id = 999 WHERE doctor_id = 203')
        self.exec_sql('SET FOREIGN_KEY_CHECKS = 1')
        _, errors = self._read(self._post(doctor_id='203'))
        self.assertIn('该医生尚未分配科室，请先在账号管理中补全', errors)

    def test_f3_p6_dept_stopped(self):
        self.make_dept(dept_id=2, dept_name='心内科', status=0)
        self.make_doctor(doctor_id=204, dept_id=2, name='孙医生')
        _, errors = self._read(self._post(doctor_id='204', dept_id='2'))
        self.assertTrue(any('停诊状态' in e for e in errors), errors)

    def test_f3_p7_dept_mismatch(self):
        self.make_dept(dept_id=2, dept_name='心内科')
        _, errors = self._read(self._post(dept_id='2'))
        self.assertTrue(any('医生与科室不匹配' in e for e in errors), errors)

    def test_f3_p8_date_invalid(self):
        _, errors = self._read(self._post(work_date='2026-13-40'))
        self.assertIn('请选择出诊日期（格式 YYYY-MM-DD）', errors)

    def test_f3_p9_date_in_past(self):
        yesterday = (timezone.localdate() - datetime.timedelta(days=1)).isoformat()
        _, errors = self._read(self._post(work_date=yesterday))
        self.assertIn('出诊日期不能早于今天', errors)

    def test_f3_p10_period_invalid(self):
        _, errors = self._read(self._post(period='全天'))
        self.assertTrue(any('时段只能是' in e for e in errors), errors)

    def test_f3_p11_total_not_number(self):
        _, errors = self._read(self._post(total_quota='十个'))
        self.assertIn('总号源必须是正整数', errors)

    def test_f3_p12_total_zero(self):
        _, errors = self._read(self._post(total_quota='0'))
        self.assertIn('总号源必须大于 0', errors)

    def test_f3_p13_total_over_limit(self):
        _, errors = self._read(self._post(total_quota='201'))
        self.assertTrue(any('不能超过 200' in e for e in errors), errors)

    def test_f3_p14_fee_not_number(self):
        _, errors = self._read(self._post(fee='二十'))
        self.assertTrue(any('挂号费必须是数字' in e for e in errors), errors)

    def test_f3_p15_fee_negative(self):
        _, errors = self._read(self._post(fee='-1'))
        self.assertIn('挂号费不能为负数', errors)

    def test_f3_p16_fee_over_limit(self):
        _, errors = self._read(self._post(fee='10000'))
        self.assertTrue(any('挂号费超出上限' in e for e in errors), errors)

    def test_f3_p17_total_less_than_booked(self):
        slot = self.make_slot(slot_id=601, booked_qty=5, total_quota=10)
        _, errors = self._read(self._post(total_quota='3'), slot=slot)
        self.assertTrue(any('不能小于已占用号源' in e for e in errors), errors)

    def test_f3_p18_duplicate_slot(self):
        self.make_slot(slot_id=601, work_date=datetime.date.fromisoformat(self.tomorrow))
        _, errors = self._read(self._post())
        self.assertTrue(any('只能配置一条号源' in e for e in errors), errors)


class CreateAppointmentPathTests(RegDBTestCase):
    """F4 基本路径：创建预约单。"""

    def setUp(self):
        super().setUp()
        self.make_dept()
        self.make_doctor()
        self.make_patient()

    def test_f4_p1_patient_disabled(self):
        self.exec_sql('UPDATE sys_user SET status = 0 WHERE user_id = 101')
        with self.assertRaises(BookingError) as ctx:
            create_appointment(101, 601)
        self.assertIn('患者账号无效或已停用', str(ctx.exception))

    def test_f4_p2_patient_profile_missing(self):
        self.make_user(102, '李雷', '10000102', role_type=1)
        with self.assertRaises(BookingError) as ctx:
            create_appointment(102, 601)
        self.assertIn('患者档案不存在', str(ctx.exception))

    def test_f4_p3_slot_missing(self):
        with self.assertRaises(BookingError) as ctx:
            create_appointment(101, 9999)
        self.assertIn('号源不存在', str(ctx.exception))

    def test_f4_p4_slot_stopped(self):
        self.make_slot(status=0)
        with self.assertRaises(BookingError) as ctx:
            create_appointment(101, 601)
        self.assertIn('该排班已停诊', str(ctx.exception))

    def test_f4_p5_slot_expired(self):
        self.make_slot(work_date=timezone.localdate() - datetime.timedelta(days=1))
        with self.assertRaises(BookingError) as ctx:
            create_appointment(101, 601)
        self.assertIn('该号源已过期', str(ctx.exception))

    def test_f4_p6_today_without_flag(self):
        self.make_slot(work_date=timezone.localdate())
        with self.assertRaises(BookingError) as ctx:
            create_appointment(101, 601)
        self.assertIn('不在可预约日期范围内', str(ctx.exception))

    def test_f4_p7_today_period_ended(self):
        self.make_slot(work_date=timezone.localdate(), period='上午')
        with _freeze('core.schedule_utils', 13, 0):
            with self.assertRaises(BookingError) as ctx:
                create_appointment(101, 601, allow_today=True)
        self.assertIn('时段已结束', str(ctx.exception))

    def test_f4_p8_slot_full(self):
        self.make_slot(total_quota=1, booked_qty=1)
        with self.assertRaises(BookingError) as ctx:
            create_appointment(101, 601)
        self.assertIn('该号源已约满', str(ctx.exception))

    def test_f4_p9_dept_stopped(self):
        self.make_slot()
        self.exec_sql('UPDATE department SET status = 0 WHERE dept_id = 1')
        with self.assertRaises(BookingError) as ctx:
            create_appointment(101, 601)
        self.assertIn('该科室已停用', str(ctx.exception))

    def test_f4_p10_doctor_disabled(self):
        self.make_slot()
        self.exec_sql('UPDATE sys_user SET status = 0 WHERE user_id = 201')
        with self.assertRaises(BookingError) as ctx:
            create_appointment(101, 601)
        self.assertIn('该医生账号不可用', str(ctx.exception))

    def test_f4_p11_doctor_dept_mismatch(self):
        self.make_dept(dept_id=2, dept_name='心内科')
        self.make_slot(dept_id=2)  # 号源科室与医生所属科室不一致
        with self.assertRaises(BookingError) as ctx:
            create_appointment(101, 601)
        self.assertIn('医生与排班科室不一致', str(ctx.exception))

    def test_f4_p12_duplicate_active_booking(self):
        slot = self.make_slot()
        self.make_appointment(slot_id=slot.slot_id, visit_date=slot.work_date)
        with self.assertRaises(BookingError) as ctx:
            create_appointment(101, slot.slot_id)
        self.assertIn('您已有该时段的预约记录', str(ctx.exception))

    def test_f4_p13_time_conflict(self):
        date = timezone.localdate() + datetime.timedelta(days=2)
        self.make_slot(slot_id=601, work_date=date, period='上午')
        # 唯一索引限制同医生同日期同时段只能一条号源，这里用具体区间构造“时段重叠”
        self.make_slot(slot_id=602, work_date=date, period='08:30-09:00')
        create_appointment(101, 601)
        with self.assertRaises(BookingError) as ctx:
            create_appointment(101, 602)
        self.assertIn('时间重叠', str(ctx.exception))

    def test_f4_p14_unique_index_race(self):
        from core.models import Appointment
        self.make_slot()
        with mock.patch.object(
                Appointment.objects, 'create',
                side_effect=IntegrityError(
                    'Duplicate entry for key uk_appt_patient_active_slot')):
            with self.assertRaises(BookingError) as ctx:
                create_appointment(101, 601)
        self.assertIn('请勿重复挂号', str(ctx.exception))

    def test_f4_p15_success(self):
        from core.models import Appointment, OperationLog, ScheduleSlot
        slot = self.make_slot()
        appt = create_appointment(101, slot.slot_id)
        self.assertEqual(appt.status, '预约')
        self.assertEqual(appt.queue_no, 1)
        self.assertTrue(appt.order_no.startswith('REG10000101'))
        slot.refresh_from_db()
        self.assertEqual((slot.booked_qty, slot.remaining_quota), (1, 9))
        self.assert_quota_consistent(slot.slot_id)
        self.assertEqual(Appointment.objects.count(), 1)
        self.assertEqual(OperationLog.objects.filter(
            action='预约挂号', target_id=appt.appointment_id).count(), 1)

    def test_f4_p16_cancelled_history_does_not_block_queue(self):
        slot = self.make_slot()
        self.make_appointment(appointment_id=1, slot_id=slot.slot_id,
                              status='已取消', visit_date=slot.work_date,
                              queue_no=1)
        appt = create_appointment(101, slot.slot_id)
        self.assertEqual(appt.queue_no, 1)  # 已取消不计入排队

    def test_f4_p17_admin_mode_for_disabled_patient(self):
        self.exec_sql('UPDATE sys_user SET status = 0 WHERE user_id = 101')
        slot = self.make_slot()
        appt = create_appointment(101, slot.slot_id, admin_mode=True)
        self.assertEqual(appt.status, '预约')


class CheckinPathTests(RegDBTestCase):
    """F5 基本路径：自助取号前校验。"""

    def setUp(self):
        super().setUp()
        self.make_dept()
        self.make_doctor()
        self.make_patient()
        self.today = timezone.localdate()

    def _appt(self, status='预约', period='上午', visit_date=None,
              slot_id=601, appointment_id=None):
        from core.models import ScheduleSlot
        visit_date = visit_date or self.today
        if not ScheduleSlot.objects.filter(slot_id=slot_id).exists():
            self.make_slot(slot_id=slot_id, work_date=visit_date, period=period)
        return self.make_appointment(appointment_id=appointment_id,
                                     slot_id=slot_id, status=status,
                                     visit_date=visit_date, period=period)

    def _now(self, hour, minute=0):
        return timezone.localtime().replace(hour=hour, minute=minute,
                                            second=0, microsecond=0)

    def test_f5_p1_already(self):
        appt = self._appt(status='已取号')
        self.assertEqual(_ensure_can_checkin(appt, now=self._now(9)), 'already')

    def test_f5_p2_cancelled(self):
        appt = self._appt(status='已取消')
        with self.assertRaises(CheckinError) as ctx:
            _ensure_can_checkin(appt, now=self._now(9))
        self.assertEqual(ctx.exception.code, 'cancelled')

    def test_f5_p3_finished(self):
        appt = self._appt(status='已就诊')
        with self.assertRaises(CheckinError) as ctx:
            _ensure_can_checkin(appt, now=self._now(9))
        self.assertEqual(ctx.exception.code, 'finished')

    def test_f5_p4_noshow(self):
        appt = self._appt(status='爽约')
        with self.assertRaises(CheckinError) as ctx:
            _ensure_can_checkin(appt, now=self._now(9))
        self.assertEqual(ctx.exception.code, 'noshow')

    def test_f5_p5_invalid_status(self):
        # appointment.status 是 ENUM(预约/已取号/已就诊/已取消/爽约)，库里写不进
        # 其他值，因此该分支属防御性代码，用桩对象触发。
        from types import SimpleNamespace
        stub = SimpleNamespace(status='异常', slot=None)
        with self.assertRaises(CheckinError) as ctx:
            _ensure_can_checkin(stub, now=self._now(9))
        self.assertEqual(ctx.exception.code, 'invalid_status')

    def test_f5_p6_slot_stopped(self):
        appt = self._appt()
        self.exec_sql('UPDATE schedule_slot SET status = 0 WHERE slot_id = %s',
                      [appt.slot_id])
        appt.refresh_from_db()
        with self.assertRaises(CheckinError) as ctx:
            _ensure_can_checkin(appt, now=self._now(9))
        self.assertEqual(ctx.exception.code, 'stopped')

    def test_f5_p7_too_early(self):
        appt = self._appt(period='上午')
        with self.assertRaises(CheckinError) as ctx:
            _ensure_can_checkin(appt, now=self._now(7, 0))
        self.assertEqual(ctx.exception.code, 'too_early')

    def test_f5_p8_window_ended(self):
        appt = self._appt(period='上午')
        with self.assertRaises(CheckinError) as ctx:
            _ensure_can_checkin(appt, now=self._now(13, 0))
        self.assertEqual(ctx.exception.code, 'expired')

    def test_f5_p9_window_open_but_visit_ended(self):
        appt = self._appt(period='上午')
        with mock.patch('core.checkin_service.checkin_window_state',
                        return_value='open'), \
                mock.patch('core.checkin_service.is_visit_ended',
                           return_value=True):
            with self.assertRaises(CheckinError) as ctx:
                _ensure_can_checkin(appt, now=self._now(9))
        self.assertEqual(ctx.exception.code, 'expired')

    def test_f5_p10_busy_with_another_on_site(self):
        appt = self._appt(period='上午')
        self._appt(status='已取号', period='下午', slot_id=602, appointment_id=9001)
        with self.assertRaises(CheckinError) as ctx:
            _ensure_can_checkin(appt, now=self._now(9))
        self.assertEqual(ctx.exception.code, 'busy')

    def test_f5_p11_open(self):
        appt = self._appt(period='上午')
        self.assertEqual(_ensure_can_checkin(appt, now=self._now(8, 5)), 'open')
