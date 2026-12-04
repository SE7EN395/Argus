"""uninstall.ps1, previewed on temporary folders: nothing here removes anything. Run: python -m unittest discover -s tests"""
import os
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
POWERSHELL = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "WindowsPowerShell", "v1.0",
                          "powershell.exe")


class Preview(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dest, self.data = os.path.join(temp.name, "install"), os.path.join(temp.name, "data")
        for folder in (os.path.join(self.dest, "app"), os.path.join(self.dest, "python"), self.data):
            os.makedirs(folder)

    def preview(self):
        r = subprocess.run([POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                            os.path.join(ROOT, "uninstall.ps1"), "-DryRun", "-Dest", self.dest, "-DataDir", self.data],
                           capture_output=True, text=True, timeout=90)
        return r.returncode, " ".join((r.stdout + r.stderr).split())

    def put(self, folder, name, text=""):
        with open(os.path.join(folder, name), "w") as f:
            f.write(text)

    def test_a_preview_lists_the_removal_and_changes_nothing(self):
        self.put(self.data, "lowered_refresh.txt", "0")
        code, out = self.preview()
        self.assertEqual(code, 0, out)
        self.assertIn("would: delete " + self.dest, out)
        self.assertNotIn("has not put back", out)
        self.assertEqual(sorted(os.listdir(self.dest)), ["app", "python"])

    def test_a_folder_with_other_files_is_never_deleted(self):
        self.put(self.dest, "holiday.txt")
        code, out = self.preview()
        self.assertEqual(code, 1, out)
        self.assertIn("Nothing was removed", out)
        self.assertNotIn("would: delete", out)

    def test_settings_still_changed_are_named(self):
        self.put(self.data, "cpu_cap_restore.txt", "0,4000")
        self.put(self.data, "lowered_refresh.txt", "144")
        code, out = self.preview()
        self.assertIn("a CPU clock cap", out)
        self.assertIn("the screen refresh rate", out)


if __name__ == "__main__":
    unittest.main()
