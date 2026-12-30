# -*- coding: utf-8 -*-
"""并发测试（任务书第六节）：MySQL 真库多连接竞争。

每个场景都用 threading + Barrier 让所有请求在同一时刻发起，实际竞争同一行
数据（select_for_update 在真实 InnoDB 上生效），并汇总线程异常后断言。
不使用 SQLite，也不把“线程跑过一遍”当作通过。
"""

import datetime
import threading
from collections import Counter
from unittest import mock

from django.db import connections
from django.utils import timezone

from core.booking_service import (
    BookingError, cancel_appointment, create_appointment,
)
from core.checkin_service import (
    CheckinError, confirm_checkin, make_checkin_token,
)
from core.test_support import RegDBTestCase


class ConcurrencyTests(RegDBTestCase):

    def setUp(self):
        super().setUp()
        self.make_dept()
        self.make_doctor()

    # ------------------------------------------------------------------
    # 并发执行工具
    # ------------------------------------------------------------------
    def run_concurrently(self, func, count):
        """同时发起 count 个请求，返回 (成功结果列表, 异常列表)。"""
        barrier = threading.Barrier(count, timeout=60)
        results, errors = [], []
        lock = threading.Lock()

        def worker(index):
            try:
                barrier.wait()
                value = func(index)
            except Exception as exc:  # 线程异常必须收集，不能吞掉
                with lock:
                    errors.append(exc)
            else:
                with lock:
                    results.append(value)
            finally:
                connections.close_all()

        threads = [threading.Thread(target=worker, args=(i,))
                   for i in range(count)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=120)
        alive = [t for t in threads if t.is_alive()]
        self.assertEqual(alive, [], '存在未结束的并发线程')
        return results, errors

    def make_patients(self, count, start=101):
        for offset in range(count):
            pid = start + offset
            self.make_patient(patient_id=pid, name='患者%d' % pid)

    def error_summary(self, errors):
        return Counter(type(e).__name__ for e in errors)

    # ------------------------------------------------------------------
    # 场景
    # ------------------------------------------------------------------
    def test_5_patients_compete_for_1_slot(self):
        from core.models import Appointment
        slot = self.make_slot(total_quota=1, booked_qty=0)
        self.make_patients(5)
        results, errors = self.run_concurrently(
            lambda i: create_appointment(101 + i, slot.slot_id), 5)
        self.assertEqual(len(results), 1, '只有 1 个号源，成功数必须为 1')
        self.assertEqual(len(errors), 4)
        self.assertTrue(all(isinstance(e, BookingError) for e in errors),
                        self.error_summary(errors))
        self.assertTrue(any('已约满' in str(e) for e in errors), errors)
        slot.refresh_from_db()
        self.assertEqual((slot.booked_qty, slot.remaining_quota), (1, 0))
        self.assert_quota_consistent(slot.slot_id)
        self.assertEqual(Appointment.objects.filter(
            slot_id=slot.slot_id, status='预约').count(), 1)

    def test_50_patients_compete_for_10_slots(self):
        from core.models import Appointment
        slot = self.make_slot(total_quota=10)
        self.make_patients(50)
        results, errors = self.run_concurrently(
            lambda i: create_appointment(101 + i, slot.slot_id), 50)
        self.assertEqual(len(results), 10)
        self.assertEqual(len(errors), 40)
        self.assertTrue(all(isinstance(e, BookingError) for e in errors))
        slot.refresh_from_db()
        self.assertEqual((slot.booked_qty, slot.remaining_quota), (10, 0))
        self.assert_quota_consistent(slot.slot_id)
        self.assertEqual(Appointment.objects.filter(
            slot_id=slot.slot_id).count(), 10)
        queue_nos = sorted(a.queue_no for a in Appointment.objects.filter(
            slot_id=slot.slot_id))
        self.assertEqual(queue_nos, list(range(1, 11)), '就诊序号必须连续不重号')

    def test_same_patient_double_submit_same_slot(self):
        from core.models import Appointment
        slot = self.make_slot(total_quota=10)
        self.make_patient()
        results, errors = self.run_concurrently(
            lambda i: create_appointment(101, slot.slot_id), 5)
        self.assertEqual(len(results), 1)
        self.assertEqual(len(errors), 4)
        self.assertTrue(all(isinstance(e, BookingError) for e in errors))
        self.assertTrue(any('重复' in str(e) or '已有该时段' in str(e)
                            for e in errors), errors)
        slot.refresh_from_db()
        self.assertEqual(slot.booked_qty, 1)
        self.assertEqual(Appointment.objects.count(), 1)

    def test_same_patient_double_submit_overlapping_periods(self):
        date = timezone.localdate() + datetime.timedelta(days=1)
        self.make_slot(slot_id=601, work_date=date, period='上午')
        self.make_slot(slot_id=602, work_date=date, period='08:30-09:00')
        self.make_patient()
        slot_ids = [601, 602]

        def submit(index):
            return create_appointment(101, slot_ids[index])

        results, errors = self.run_concurrently(submit, 2)
        self.assertEqual(len(results), 1, '同一患者只能挂到一个重叠时段')
        self.assertEqual(len(errors), 1)
        self.assertTrue(any('时间重叠' in str(e) for e in errors), errors)

    def test_concurrent_cancel_same_appointment(self):
        slot = self.make_slot(total_quota=5)
        self.make_patient()
        appt = create_appointment(101, slot.slot_id)

        def cancel(_):
            return cancel_appointment(101, appt.appointment_id)

        results, errors = self.run_concurrently(cancel, 5)
        self.assertEqual(len(results), 1, '同一预约只能被成功取消一次')
        self.assertEqual(len(errors), 4)
        self.assertTrue(all(isinstance(e, BookingError) for e in errors))
        self.assertTrue(any('状态不允许取消' in str(e) for e in errors))
        slot.refresh_from_db()
        self.assertEqual((slot.booked_qty, slot.remaining_quota), (0, 5),
                         '号源只能回补一次')
        self.assert_quota_consistent(slot.slot_id)

    def test_concurrent_checkin_same_qr(self):
        from core.models import Appointment, OperationLog
        slot = self.make_slot(work_date=timezone.localdate(), period='上午')
        self.make_patient()
        appt = self.make_appointment(slot_id=slot.slot_id,
                                     visit_date=slot.work_date)
        token = make_checkin_token(appt)
        # 冻结取号时间窗判定，保证并发结果与真实运行时刻无关
        with mock.patch('core.checkin_service.checkin_window_state',
                        return_value='open'), \
                mock.patch('core.checkin_service.is_visit_ended',
                           return_value=False):
            results, errors = self.run_concurrently(
                lambda i: confirm_checkin(token), 5)
        self.assertEqual(errors, [], self.error_summary(errors))
        changed = [changed for _, changed in results]
        self.assertEqual(changed.count(True), 1, '只允许一次真正取号')
        self.assertEqual(changed.count(False), 4, '其余为幂等重复扫码')
        self.assertEqual(Appointment.objects.get(
            appointment_id=appt.appointment_id).status, '已取号')
        self.assertEqual(OperationLog.objects.filter(action='自助取号').count(), 1)
