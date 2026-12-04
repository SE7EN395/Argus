"""Follow-ups from the audit verification: repeated fan-write failures hand the fans to the BIOS, and a
deleted power scheme no longer leaves the cap / max-state restore retrying forever.
Run: python -m unittest discover -s tests
"""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["ARGUS_DRY_RUN"] = "1"

from argus import controller as C                              # noqa: E402
from test_controller import make, FakeBios          # noqa: E402
from test_audit_controller import Tmp, GUID, static  # noqa: E402


class FailingWrites(FakeBios):
    def __init__(self):
        super().__init__()
        self.releases = 0

    def set_fan_levels(self, a, b):
        raise RuntimeError("bios write failed")

    def release_to_bios(self):
        self.releases += 1


class FanWriteFailures(unittest.TestCase):
    def setUp(self):
        self.c = make()
        self.c.bios = FailingWrites()
        self.c._last_keepalive = 1e12           # keep the keep-alive out of the way

    def test_three_failed_writes_in_a_row_release_the_fans(self):
        for _ in range(C.FAN_WRITE_FAILS_RELEASE - 1):
            self.c._apply((30, 30))
        self.assertEqual(self.c.bios.releases, 0)
        self.c._apply((30, 30))
        self.assertEqual(self.c.bios.releases, 1)
        self.assertEqual(self.c._write_fails, 0)

    def test_a_good_write_resets_the_count(self):
        self.c._apply((30, 30))
        self.c._apply((30, 30))
        self.assertEqual(self.c._write_fails, 2)
        self.c.bios = FakeBios()
        self.c._last_keepalive = 1e12
        self.c._apply((31, 31))
        self.assertEqual(self.c._write_fails, 0)


class DeletedScheme(Tmp):
    def cap_file(self):
        return os.path.join(self.dir, "cpu_cap_restore.txt")

    def test_cap_backup_for_a_deleted_scheme_is_dropped(self):
        with mock.patch.object(C.Controller, "_active_scheme", static(lambda: GUID)):
            self.c._cap_apply(3000)
        self.assertTrue(os.path.exists(self.cap_file()))
        calls = len(C.Controller.dry_calls)
        with mock.patch.object(C.Controller, "_scheme_exists", static(lambda s: False)):
            self.c._cap_clear()
        self.assertFalse(os.path.exists(self.cap_file()))
        self.assertIsNone(self.c._cpu_cap_saved)
        self.assertFalse(self.c._cap_clear_pending)
        self.assertEqual(self.c._cap_now, 0)
        self.assertEqual(len(C.Controller.dry_calls), calls)      # nothing was written to another plan

    def test_a_new_cap_can_be_applied_afterwards(self):
        with mock.patch.object(C.Controller, "_active_scheme", static(lambda: GUID)):
            self.c._cap_apply(3000)
            with mock.patch.object(C.Controller, "_scheme_exists", static(lambda s: False)):
                self.c._cap_clear()
            self.c._cap_apply(3200)
        self.assertEqual(self.c._cap_now, 3200)
        self.assertEqual(self.c._cap_scheme, GUID)

    def test_max_state_backup_for_a_deleted_scheme_is_dropped(self):
        self.c.game_cpu_max_pct = 100
        with mock.patch.object(C.Controller, "_active_scheme", static(lambda: GUID)):
            self.c._max_state(True)
        pct_file = os.path.join(self.dir, "max_state_restore.txt")
        self.assertTrue(os.path.exists(pct_file))
        with mock.patch.object(C.Controller, "_scheme_exists", static(lambda s: False)):
            self.c._max_state(False)
        self.assertFalse(os.path.exists(pct_file))
        self.assertIsNone(self.c._pct_saved)
        self.assertFalse(self.c._pct_restore_pending)

    def test_an_existing_scheme_is_still_restored(self):
        with mock.patch.object(C.Controller, "_active_scheme", static(lambda: GUID)):
            self.c._cap_apply(3000)
            self.c._cap_clear()
        self.assertEqual(C.Controller.dry_calls[-1], (0, 4000))
        self.assertFalse(os.path.exists(self.cap_file()))

    def test_scheme_exists_reads_powercfg_list(self):
        out = f"Existing Power Schemes\n  Power Scheme GUID: {GUID}  (Balanced) *\n"
        res = mock.Mock(returncode=0, stdout=out)
        with mock.patch.dict(os.environ, {"ARGUS_DRY_RUN": "0"}), \
                mock.patch.object(C.system_tools, "run_system_tool", return_value=res):
            self.assertTrue(C.Controller._scheme_exists(GUID))
            self.assertFalse(C.Controller._scheme_exists("11111111-2222-3333-4444-555555555555"))
        failed = mock.Mock(returncode=1, stdout="")
        with mock.patch.dict(os.environ, {"ARGUS_DRY_RUN": "0"}), \
                mock.patch.object(C.system_tools, "run_system_tool", return_value=failed):
            self.assertTrue(C.Controller._scheme_exists(GUID))     # unclear: still attempt the restore


if __name__ == "__main__":
    unittest.main()
