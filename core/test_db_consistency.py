# -*- coding: utf-8 -*-
"""数据库一致性与可靠性测试（任务书第五节）。

全部在 MySQL 测试库上执行，不使用 SQLite 或纯 Mock 代替行锁/事务：
验证「总号源 = 已占用 + 剩余」恒等式、预约/取消/改约的数量变化、
异常注入下的事务回滚，以及历史记录保留。
"""

import datetime
from unittest import mock

from django.utils import timezone

from core.booking_service import (
    BookingError, cancel_appointment, create_appointment,
    reschedule_appointment,
)
from core.test_support import RegDBTestCase


class QuotaConsistencyTests(RegDBTestCase):
    """号源数量恒等式与业务动作的数量变化。"""

    def setUp(self):
        super().setUp()
        self.make_dept()
        self.make_doctor()
        self.make_patient()

    def test_create_keeps_invariant(self):
        slot = self.make_slot(total_quota=10)
        create_appointment(101, slot.slot_id)
        self.assert_quota_consistent(slot.slot_id)
        slot.refresh_from_db()
        self.assertEqual((slot.booked_qty, slot.remaining_quota), (1, 9))

    def test_cancel_keeps_invariant(self):
        slot = self.make_slot(total_quota=10)
        appt = create_appointment(101, slot.slot_id)
        cancel_appointment(101, appt.appointment_id)
        self.assert_quota_consistent(slot.slot_id)
        slot.refresh_from_db()
        self.assertEqual((slot.booked_qty, slot.remaining_quota), (0, 10))

    def test_reschedule_keeps_invariant_on_both_slots(self):
        date = timezone.localdate() + datetime.timedelta(days=1)
        old_slot = self.make_slot(slot_id=601, work_date=date, period='上午')
        new_slot = self.make_slot(slot_id=602, work_date=date, period='下午')
        appt = create_appointment(101, old_slot.slot_id)
        reschedule_appointment(101, appt.appointment_id, new_slot.slot_id)
        self.assert_quota_consistent(old_slot.slot_id)
        self.assert_quota_consistent(new_slot.slot_id)
        total = sum(s.total_quota for s in
                    __import__('core.models', fromlist=['ScheduleSlot'])
                    .ScheduleSlot.objects.filter(slot_id__in=[601, 602]))
        booked = sum(s.booked_qty for s in
                     __import__('core.models', fromlist=['ScheduleSlot'])
                     .ScheduleSlot.objects.filter(slot_id__in=[601, 602]))
        self.assertEqual(total, 20)
        self.assertEqual(booked, 1)  # 全局占用总量不变，只是换到新号源

    def test_queue_no_not_reused_after_cancel(self):
        from core.models import Appointment
        slot = self.make_slot(total_quota=10)
        self.make_patient(patient_id=102, name='李雷')
        self.make_patient(patient_id=103, name='韩梅')
        a1 = create_appointment(101, slot.slot_id)
        a2 = create_appointment(102, slot.slot_id)
        a3 = create_appointment(103, slot.slot_id)
        self.assertEqual([a1.queue_no, a2.queue_no, a3.queue_no], [1, 2, 3])
        cancel_appointment(102, a2.appointment_id)
        self.make_patient(patient_id=104, name='赵敏')
        a4 = create_appointment(104, slot.slot_id)
        # 已取消退出排队，序号继续向后，不复用 2
        self.assertEqual(a4.queue_no, 4)
        self.assertEqual(Appointment.objects.filter(
            slot_id=slot.slot_id, queue_no=2).count(), 1)

    def test_cancel_rejects_corrupted_quota(self):
        slot = self.make_slot(total_quota=10)
        appt = create_appointment(101, slot.slot_id)
        # 人为把号源数量改坏，取消必须拒绝而不是继续回补
        self.exec_sql('UPDATE schedule_slot SET remaining_quota = 10 '
                      'WHERE slot_id = %s', [slot.slot_id])
        with self.assertRaises(BookingError) as ctx:
            cancel_appointment(101, appt.appointment_id)
        self.assertIn('号源数量异常', str(ctx.exception))
        appt.refresh_from_db()
        self.assertEqual(appt.status, '预约')  # 未产生任何状态变更

    def test_stop_slot_keeps_appointment_history(self):
        from core.models import Appointment, ScheduleSlot
        slot = self.make_slot()
        appt = create_appointment(101, slot.slot_id)
        self.exec_sql('UPDATE schedule_slot SET status = 0 WHERE slot_id = %s',
                      [slot.slot_id])
        slot.refresh_from_db()
        self.assertEqual(slot.status, 0)
        # 停诊不删除号源，也不删除已有预约
        self.assertTrue(ScheduleSlot.objects.filter(slot_id=slot.slot_id).exists())
        self.assertTrue(Appointment.objects.filter(
            appointment_id=appt.appointment_id, status='预约').exists())


class TransactionRollbackTests(RegDBTestCase):
    """异常注入：任一环节失败必须整体回滚。"""

    def setUp(self):
        super().setUp()
        self.make_dept()
        self.make_doctor()
        self.make_patient()

    def test_create_rolls_back_when_log_fails(self):
        from core.models import Appointment
        slot = self.make_slot()
        with mock.patch('core.booking_service.write_log',
                        side_effect=RuntimeError('模拟日志表写入失败')):
            with self.assertRaises(RuntimeError):
                create_appointment(101, slot.slot_id)
        slot.refresh_from_db()
        self.assertEqual((slot.booked_qty, slot.remaining_quota), (0, 10))
        self.assertEqual(Appointment.objects.count(), 0)

    def test_reschedule_rolls_back_when_new_booking_fails(self):
        from core.models import Appointment, OperationLog
        date = timezone.localdate() + datetime.timedelta(days=1)
        old_slot = self.make_slot(slot_id=601, work_date=date, period='上午')
        full_slot = self.make_slot(slot_id=602, work_date=date, period='下午',
                                   total_quota=1, booked_qty=1)
        appt = create_appointment(101, old_slot.slot_id)
        logs_before = OperationLog.objects.count()
        with self.assertRaises(BookingError):
            reschedule_appointment(101, appt.appointment_id, full_slot.slot_id)
        appt.refresh_from_db()
        old_slot.refresh_from_db()
        full_slot.refresh_from_db()
        self.assertEqual(appt.status, '预约')
        self.assertEqual(old_slot.booked_qty, 1)
        self.assertEqual(full_slot.booked_qty, 1)
        self.assertEqual(Appointment.objects.count(), 1)
        # 取消旧单产生的「取消预约」日志也必须一起回滚
        self.assertEqual(OperationLog.objects.count(), logs_before)

    def test_create_rolls_back_on_unknown_integrity_error(self):
        from core.models import Appointment
        from django.db import IntegrityError
        slot = self.make_slot()
        with mock.patch.object(Appointment.objects, 'create',
                               side_effect=IntegrityError('其他约束冲突')):
            with self.assertRaises(IntegrityError):
                create_appointment(101, slot.slot_id)
        slot.refresh_from_db()
        self.assertEqual(slot.booked_qty, 0)
