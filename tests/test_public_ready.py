"""Protections of the elevated process against files other programs can change.
Run: python -m unittest discover -s tests"""
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("ARGUS_DRY_RUN", "1")

from argus import power_control, system_tools                 # noqa: E402

TRY = r"""
import ctypes, os, shutil, subprocess, sys, tempfile
sys.path.insert(0, sys.argv[1])
from argus import startup
base = tempfile.mkdtemp()
real, link = os.path.join(base, "real"), os.path.join(base, "link")
os.makedirs(real)
subprocess.run(["cmd", "/c", "mklink", "/J", link, real], check=True, capture_output=True)
print(startup.block_untrusted_junctions())
for folder in (link, real):
    try:
        open(os.path.join(folder, "x.txt"), "w").close()
        print("written")
    except OSError:
        print("refused")
os.rmdir(link)
shutil.rmtree(base)
"""


class Junctions(unittest.TestCase):
    @unittest.skipIf(__import__("ctypes").windll.shell32.IsUserAnAdmin(), "a junction made as admin is trusted")
    def test_a_junction_made_without_admin_rights_is_not_followed(self):
        r = subprocess.run([sys.executable, "-I", "-c", TRY, ROOT], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        protected, through, direct = r.stdout.split()
        if protected != "True":
            self.skipTest("this Windows version has no such protection")
        self.assertEqual((through, direct), ("refused", "written"))


class Shell(unittest.TestCase):
    def test_files_open_through_the_windows_explorer(self):
        with mock.patch.object(system_tools.subprocess, "Popen") as popen:
            system_tools.open_in_shell(__file__)
        exe, target = popen.call_args[0][0]
        self.assertTrue(os.path.isabs(exe) and exe.lower().endswith("explorer.exe"), exe)
        self.assertEqual(target, __file__)

    def test_a_missing_file_is_an_error(self):
        with mock.patch.object(system_tools.subprocess, "Popen") as popen, self.assertRaises(OSError):
            system_tools.open_in_shell(os.path.join(ROOT, "no-such-file"))
        popen.assert_not_called()


class RestoreFiles(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = temp.name

    def load(self, which, text):
        p = os.path.join(self.dir, "restore.txt")
        with open(p, "w") as f:
            f.write(text)
        c = power_control.PowerControl()
        c._pct_backup_path = c._cap_backup_path = lambda: p
        with self.assertLogs("argus") if which.endswith("bad") else mock.patch.object(power_control, "log"):
            return c._load_pct_backup() if which.startswith("pct") else c._load_cap_backup()

    def test_sensible_values_are_accepted(self):
        for text in ("100", "99,guid", "50,,4"):
            self.assertTrue(self.load("pct", text), text)
        for text in ("0,0", "0,4000", "3900,3900,guid"):
            self.assertTrue(self.load("cap", text), text)

    def test_absurd_values_are_refused(self):
        for text in ("0", "1", "-5", "101", "99,,77"):
            self.assertFalse(self.load("pct bad", text), text)
        for text in ("1,0", "0,-1", "999999,0"):
            self.assertFalse(self.load("cap bad", text), text)


if __name__ == "__main__":
    unittest.main()
