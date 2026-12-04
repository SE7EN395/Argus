"""The installer's swap step (install_swap.ps1), run on temporary folders. Run: python -m unittest discover -s tests"""
import os
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
POWERSHELL = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "WindowsPowerShell", "v1.0",
                          "powershell.exe")


class Swap(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dest = temp.name

    def put(self, folder, text):
        full = os.path.join(self.dest, folder)
        os.makedirs(full, exist_ok=True)
        with open(os.path.join(full, "who.txt"), "w") as f:
            f.write(text)

    def read(self, folder):
        with open(os.path.join(self.dest, folder, "who.txt")) as f:
            return f.read()

    def both(self, prefix, text):
        for part in ("app", "python"):
            self.put(os.path.join(prefix, part), f"{text} {part}")

    def run_ps(self, call):
        script = os.path.join(ROOT, "install_swap.ps1")
        code = f"$ErrorActionPreference='Stop'; . '{script}'; {call} '{self.dest}'"
        return subprocess.run([POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", code],
                              capture_output=True, text=True, timeout=90)

    def installed(self):
        return [self.read("app"), self.read("python")]

    def top(self):
        return sorted(os.listdir(self.dest))

    def test_the_new_copy_replaces_the_old_and_nothing_is_left_over(self):
        self.both("", "old")
        self.put("app", "old app")
        with open(os.path.join(self.dest, "app", "gone.py"), "w") as f:
            f.write("x")
        self.both("next", "new")
        r = self.run_ps("Invoke-ArgusSwap")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.installed(), ["new app", "new python"])
        self.assertEqual(self.top(), ["app", "python"])
        self.assertFalse(os.path.exists(os.path.join(self.dest, "app", "gone.py")))

    def test_a_first_install_works(self):
        self.both("next", "new")
        r = self.run_ps("Invoke-ArgusSwap")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.installed(), ["new app", "new python"])

    def test_a_folder_that_cannot_move_puts_the_previous_copy_back(self):
        for locked in ("python", os.path.join("next", "python")):
            with self.subTest(locked=locked):
                self.both("", "old")
                self.both("next", "new")
                with open(os.path.join(self.dest, locked, "who.txt")):          # an open file blocks the rename
                    r = self.run_ps("Invoke-ArgusSwap")
                self.assertNotEqual(r.returncode, 0)
                self.assertIn("previous copy is back", " ".join((r.stdout + r.stderr).split()))
                self.assertEqual(self.installed(), ["old app", "old python"])
                self.assertEqual(self.read(os.path.join("next", "app")), "new app")
                self.assertNotIn("swapping", self.top())

    def test_a_run_cut_off_half_way_is_undone(self):
        self.put("app", "new app")                          # app already swapped, python moved out only
        self.put(os.path.join("old", "app"), "old app")
        self.put(os.path.join("old", "python"), "old python")
        self.put(os.path.join("next", "python"), "new python")
        open(os.path.join(self.dest, "swapping"), "w").close()
        r = self.run_ps("Undo-ArgusSwap")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.installed(), ["old app", "old python"])
        self.assertNotIn("swapping", self.top())

    def test_leftovers_of_a_finished_run_are_never_restored(self):
        self.both("", "new")
        self.both("old", "old")                             # could not be removed: no marker
        r = self.run_ps("Undo-ArgusSwap")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.installed(), ["new app", "new python"])

    def test_nothing_new_changes_nothing(self):
        self.both("", "old")
        r = self.run_ps("Invoke-ArgusSwap")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(self.installed(), ["old app", "old python"])


if __name__ == "__main__":
    unittest.main()
