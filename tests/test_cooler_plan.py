"""Cooler idle and power-plan switches: the held Max processor state must follow the plan in use, and a plan that
was deleted must not leave writes going nowhere. Run: python -m unittest discover -s tests
"""
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["ARGUS_DRY_RUN"] = "1"

from argus import controller as C                  # noqa: E402
from test_controller import make        # noqa: E402

A = "aaaaaaaa-0000-0000-0000-000000000001"
B = "bbbbbbbb-0000-0000-0000-000000000002"


class Plans:
    """A tiny fake of the Windows power schemes: {guid: Max processor state (AC %)} and the active one."""

    def __init__(self, active, values, fail_write_on=()):
        self.active, self.values, self.fail = active, dict(values), set(fail_write_on)
        self.writes = []

    def write(self, pct, scheme=None):
        target = scheme or self.active
        if target not in self.values or target in self.fail:
            return False
        self.values[target] = pct
        self.writes.append((target, pct))
        return True

    def patches(self):
        s = staticmethod
        return [mock.patch.object(C.Controller, "_active_scheme", s(lambda: self.active)),
                mock.patch.object(C.Controller, "_scheme_exists", s(lambda g: g in self.values)),
                mock.patch.object(C.Controller, "_procthrottlemax_ac",
                                  s(lambda scheme=None: self.values.get(scheme or self.active))),
                mock.patch.object(C.Controller, "_set_procthrottlemax_ac", s(self.write))]


class Base(unittest.TestCase):
    def plans(self, active, values, **kw):
        p = Plans(active, values, **kw)
        for m in p.patches():
            m.start()
            self.addCleanup(m.stop)
        return p

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.c = make(cooler_idle=True, idle_max_pct=99, game_cpu_max_pct=100)
        self.c._state_path = os.path.join(self.dir.name, "state.txt")
        self.backup = os.path.join(self.dir.name, "max_state_restore.txt")

    def backup_text(self):
        if not os.path.exists(self.backup):
            return None
        with open(self.backup, encoding="utf-8") as f:
            return f.read()

    def game_start(self):
        self.c._boosting = True
        self.c._req_max_state(True)

    def game_end(self):
        self.c._boosting = False
        self.c._req_max_state(False)


class PlanSwitchWhileIdleHolds(Base):
    def test_a_plan_switch_is_noticed_and_the_new_plan_gets_the_idle_value(self):
        p = self.plans(A, {A: 100, B: 100})
        self.c._req_max_state(False)                       # idle holds 99 on A, original 100 saved
        self.assertEqual(p.values, {A: 99, B: 100})
        self.assertEqual(self.backup_text(), f"100,{A}")
        p.active = B                                        # the user switches plan
        self.assertTrue(self.c._plan_changed())
        self.c._req_max_state(False)
        self.assertEqual(p.values, {A: 100, B: 99})         # A put back, B cooled
        self.assertEqual(self.backup_text(), f"100,{B}")
        self.assertEqual(self.c._pct_scheme, B)
        self.assertTrue(self.c._cooler_holding())

    def test_a_game_on_the_new_plan_gets_its_value_written_to_that_plan(self):
        p = self.plans(A, {A: 100, B: 99})
        self.c._req_max_state(False)                       # A: 100 saved, 99 held
        p.active = B                                        # the owner's plan: Max already 99
        self.game_start()
        self.assertEqual(p.values, {A: 100, B: 100})        # the game's 100 landed on B, not on A
        self.assertEqual(self.backup_text(), f"99,{B}")
        self.game_end()
        self.assertEqual(p.values, {A: 100, B: 99})
        self.assertEqual(self.backup_text(), f"99,{B}")     # idle holds the same value as the original
        self.c.cooler_idle = False
        self.c._req_max_state(False)
        self.assertEqual(p.values, {A: 100, B: 99})
        self.assertIsNone(self.backup_text())

    def test_the_old_plans_value_is_restored_even_if_the_new_plan_needs_nothing(self):
        p = self.plans(A, {A: 100, B: 99})
        self.c._req_max_state(False)
        p.active = B
        self.c._req_max_state(False)                        # B already holds 99: nothing to save there
        self.assertEqual(p.values, {A: 100, B: 99})
        self.assertIsNone(self.backup_text())
        self.assertTrue(self.c._cooler_holding())

    def test_if_the_old_plan_cannot_be_restored_nothing_is_written_to_the_new_one(self):
        p = self.plans(A, {A: 100, B: 100}, fail_write_on=())
        self.c._req_max_state(False)
        p.active = B
        p.fail = {A}                                        # writing the old plan fails
        before = list(p.writes)
        self.c._req_max_state(False)
        self.assertEqual(p.writes, before)                  # B untouched
        self.assertTrue(self.c._pct_restore_pending)
        self.assertEqual(self.backup_text(), f"100,{A}")    # the backup stays for the retry

    def test_a_failed_old_plan_restore_is_retried_by_the_periodic_check(self):
        p = self.plans(A, {A: 100, B: 100})
        self.c._req_max_state(False)
        p.active = B
        p.fail = {A}
        self.c._req_max_state(False)                        # fails: the old plan cannot be written right now
        self.assertTrue(self.c._pct_restore_pending)
        p.fail = set()                                      # powercfg works again
        self.c._retry_pending(10_000.0)
        self.assertEqual(p.values, {A: 100, B: 99})
        self.assertFalse(self.c._pct_restore_pending)
        self.assertEqual(self.backup_text(), f"100,{B}")

    def test_a_deleted_plan_drops_its_backup_and_the_active_plan_takes_over(self):
        p = self.plans(A, {A: 100, B: 100})
        self.c._req_max_state(False)
        del p.values[A]                                     # the held plan is deleted; B becomes active
        p.active = B
        self.assertTrue(self.c._plan_changed())
        self.c._req_max_state(False)
        self.assertEqual(p.values, {B: 99})
        self.assertEqual(self.backup_text(), f"100,{B}")

    def test_an_old_format_backup_without_a_plan_never_counts_as_changed(self):
        self.plans(A, {A: 100, B: 100})
        self.c._pct_saved, self.c._pct_scheme = 100, None
        self.assertFalse(self.c._plan_changed())


class Periodic(Base):
    def test_the_tick_check_rechecks_once_a_minute_and_does_nothing_when_the_plan_is_unchanged(self):
        p = self.plans(A, {A: 100, B: 100})
        self.c._req_max_state(False)
        writes = list(p.writes)
        t = 1000.0
        self.c._retry_pending(t)
        self.c._retry_pending(t + C.COOLER_CHECK_S + 1)
        self.assertEqual(p.writes, writes)                  # no churn while nothing changed
        p.active = B
        self.c._retry_pending(t + C.COOLER_CHECK_S + 5)      # too soon after the last check
        self.assertEqual(p.writes, writes)
        self.c._retry_pending(t + 2 * C.COOLER_CHECK_S + 10)
        self.assertEqual(p.values, {A: 100, B: 99})          # noticed and fixed

    def test_no_check_while_a_game_boosts_or_cooler_idle_is_off(self):
        p = self.plans(A, {A: 100, B: 100})
        self.c._req_max_state(False)
        p.active = B
        self.c._boosting = True
        self.c._retry_pending(5000.0)
        self.assertEqual(p.values, {A: 99, B: 100})
        self.c._boosting = False
        self.c.cooler_idle = False
        self.c._retry_pending(9000.0)
        self.assertEqual(p.values, {A: 99, B: 100})

    def test_the_worker_pass_handles_the_check_request(self):
        p = self.plans(A, {A: 100, B: 100})
        self.c._req_max_state(False)
        p.active = B
        with self.c._off_lock:
            self.c._want_pct, self.c._plan_check_req = 99, True
        self.c._power_pass()
        self.assertEqual(p.values, {A: 100, B: 99})
        writes = list(p.writes)
        with self.c._off_lock:
            self.c._plan_check_req = True
        self.c._power_pass()
        self.assertEqual(p.writes, writes)                   # unchanged plan: the request costs no writes


if __name__ == "__main__":
    unittest.main()
