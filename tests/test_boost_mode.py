"""Cooler idle also switches processor boost mode off (AC only) and gives the user's own mode back for games, on
exit and after a crash. Run: python -m unittest discover -s tests
"""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["ARGUS_DRY_RUN"] = "1"     # never touch the real power plan

from argus import controller as C                          # noqa: E402
from test_controller import make                # noqa: E402
from test_controller_loop import LoopHarness    # noqa: E402
from test_cooler_idle import Base, cmd, reset   # noqa: E402

GUID = "381b4222-f694-41f0-9685-ff5bb260df2e"


class BoostBase(Base):
    def setUp(self):
        super().setUp()
        reset(99)                               # the user's own value already is 99
        C.Controller.dry_boost_calls.clear()
        C.Controller.dry_boost_value = 4

    def tearDown(self):
        C.Controller.dry_boost_calls.clear()
        C.Controller.dry_boost_value = None
        super().tearDown()

    def saved_text(self):
        with open(self.backup, encoding="utf-8") as f:
            return f.read()


class BoostMode(BoostBase):
    def test_idle_switches_boost_off_even_when_max_state_already_matches(self):
        self.c._req_max_state(False)
        self.assertEqual(C.Controller.dry_boost_value, 0)
        self.assertEqual(self.c._boost_saved, 4)
        self.assertEqual(self.saved_text(), "99,,4")
        self.assertTrue(self.c._cooler_holding())

    def test_a_game_gets_the_users_boost_mode_and_idle_takes_it_again(self):
        self.c._req_max_state(False)
        self.game_start()
        self.assertEqual((C.Controller.dry_pct_value, C.Controller.dry_boost_value), (100, 4))
        self.game_end()
        self.assertEqual((C.Controller.dry_pct_value, C.Controller.dry_boost_value), (99, 0))
        self.assertEqual(self.c._boost_saved, 4)                    # still the user's value, not our 0

    def test_a_game_started_before_idle_held_anything_leaves_boost_mode_alone(self):
        self.game_start()
        self.assertEqual(C.Controller.dry_boost_calls, [])
        self.game_end()
        self.assertEqual(C.Controller.dry_boost_value, 0)
        self.assertEqual(self.c._boost_saved, 4)

    def test_switching_cooler_idle_off_restores_both(self):
        self.c._req_max_state(False)
        cmd(self.c, False)
        self.assertEqual((C.Controller.dry_pct_value, C.Controller.dry_boost_value), (99, 4))
        self.assertIsNone(self.c._boost_saved)
        self.assertFalse(os.path.exists(self.backup))

    def test_app_exit_restores_both(self):
        self.c._req_max_state(False)
        self.c._stopping = True
        self.c._req_max_state(False)
        self.assertEqual(C.Controller.dry_boost_value, 4)
        self.assertFalse(os.path.exists(self.backup))

    def test_a_crash_is_recovered_from_the_backup(self):
        self.c._req_max_state(False)
        other = make()
        other._state_path = self.c._state_path
        other._recover_max_state()
        self.assertEqual(C.Controller.dry_boost_value, 4)
        self.assertFalse(os.path.exists(self.backup))

    def test_an_old_backup_without_boost_mode_still_loads(self):
        with open(self.backup, "w", encoding="utf-8") as f:
            f.write("100," + GUID)
        self.assertTrue(self.c._load_pct_backup())
        self.assertEqual((self.c._pct_saved, self.c._pct_scheme, self.c._boost_saved), (100, GUID, None))
        self.assertTrue(self.c._restore_pct())
        self.assertEqual(C.Controller.dry_boost_calls, [])

    def test_the_backup_keeps_the_scheme_next_to_the_boost_mode(self):
        self.c._boost_saved = 4
        self.c._write_pct_backup(99, GUID)
        self.c._boost_saved = None
        self.assertTrue(self.c._load_pct_backup())
        self.assertEqual((self.c._pct_scheme, self.c._boost_saved), (GUID, 4))

    def test_a_failed_boost_write_is_not_reported_as_holding(self):
        with mock.patch.object(C.Controller, "_set_procboost_ac", staticmethod(lambda mode, scheme=None: False)):
            self.c._req_max_state(False)
        self.assertFalse(self.c._cooler_holding())
        self.c._req_max_state(False)                                # the next attempt works
        self.assertEqual(C.Controller.dry_boost_value, 0)
        self.assertEqual(self.c._boost_saved, 4)

    def test_a_failed_boost_restore_is_retried(self):
        self.c._req_max_state(False)
        self.c._stopping = True
        with mock.patch.object(C.Controller, "_set_procboost_ac", staticmethod(lambda mode, scheme=None: False)):
            self.c._req_max_state(False)
        self.assertTrue(self.c._pct_restore_pending)
        self.assertTrue(os.path.exists(self.backup))
        self.c._max_state(False)
        self.assertEqual(C.Controller.dry_boost_value, 4)

    def test_boost_already_disabled_by_the_user_is_not_touched(self):
        C.Controller.dry_boost_value = 0
        self.c._req_max_state(False)
        self.assertEqual(C.Controller.dry_boost_calls, [])
        self.assertFalse(os.path.exists(self.backup))

    def test_without_cooler_idle_boost_mode_is_never_written(self):
        c = make(game_cpu_max_pct=100)
        c._state_path = self.c._state_path
        c._boosting = True
        c._req_max_state(True)
        c._boosting = False
        c._req_max_state(False)
        self.assertEqual(C.Controller.dry_boost_calls, [])

    def test_the_real_write_is_ac_only(self):
        writes = []
        with mock.patch.object(C.Controller, "_dry", staticmethod(lambda: False)), \
                mock.patch.object(C.Controller, "_write_scheme",
                                  staticmethod(lambda scheme, w: writes.append(w) or True)):
            self.assertTrue(C.Controller._set_procboost_ac(0, GUID))
        self.assertEqual(writes, [(("/setacvalueindex", "PERFBOOSTMODE", 0),)])


class ThroughTheWorker(BoostBase):
    """The installed app applies the wish on the power worker, not on the tick."""

    def setUp(self):
        super().setUp()
        self.c._offtick_wait = False
        self.c._start_workers()

    def tearDown(self):
        self.c._stop_workers()
        super().tearDown()

    def done(self):
        self.assertTrue(self.c._power_w.wait_idle(5))
        return C.Controller.dry_boost_value

    def test_idle_game_and_idle_again(self):
        self.c._req_max_state(False)
        self.assertEqual(self.done(), 0)
        self.game_start()
        self.assertEqual(self.done(), 4)
        self.game_end()
        self.assertEqual(self.done(), 0)


class InTheLoop(LoopHarness, unittest.TestCase):
    def setUp(self):
        super().setUp()
        reset(99)
        C.Controller.dry_boost_calls.clear()
        C.Controller.dry_boost_value = 4

    def tearDown(self):
        super().tearDown()
        C.Controller.dry_boost_calls.clear()
        C.Controller.dry_boost_value = None

    def test_off_while_running_and_restored_on_exit(self):
        c = self.start(cooler_idle=True)
        self.wait(lambda: C.Controller.dry_boost_value == 0, "boost mode was not switched off")
        backup = os.path.join(os.path.dirname(c._state_path), "max_state_restore.txt")
        self.stop()
        self.assertEqual(C.Controller.dry_boost_value, 4, "app exit did not restore boost mode")
        self.assertFalse(os.path.exists(backup))


if __name__ == "__main__":
    unittest.main()
