"""The double-click install and the release ZIP. Run: python -m unittest discover -s tests"""
import os
import shutil
import subprocess
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "tools"), os.path.dirname(os.path.abspath(__file__))]
import build_release                          # noqa: E402
import scratch                                # noqa: E402

POWERSHELL = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "WindowsPowerShell", "v1.0",
                          "powershell.exe")


def read(*parts):
    with open(os.path.join(ROOT, *parts), encoding="utf-8") as f:
        return f.read()


class BundledPython(unittest.TestCase):
    def test_the_installer_takes_the_python_next_to_it(self):
        folder = scratch.folder("argus-zip-")
        for name in ("install_secure.ps1", "install_swap.ps1", "argus.pyw", os.path.join("argus", "__init__.py"),
                     os.path.join("python", "pythonw.exe")):
            os.makedirs(os.path.dirname(os.path.join(folder, name)), exist_ok=True)
            if name.startswith("install"):
                shutil.copy(os.path.join(ROOT, name), os.path.join(folder, name))
            else:
                open(os.path.join(folder, name), "w").close()
        r = subprocess.run([POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                            os.path.join(folder, "install_secure.ps1"), "-DryRun", "-Dest",
                            os.path.join(folder, "dest")], capture_output=True, text=True, timeout=120)
        out = r.stdout + r.stderr
        line = next((x for x in out.splitlines() if x.startswith("Source Python")), "")
        self.assertTrue(line.lower().endswith(os.path.join(os.path.basename(folder), "python").lower()), out)
        self.assertFalse(os.path.exists(os.path.join(folder, "dest")))

    def test_the_bundled_python_is_not_copied_into_the_app(self):
        script = read("install_secure.ps1")
        self.assertIn("$bundle   = Join-Path $src 'python'", script)
        app_copy = script[script.index("Copy-Tree $src $appNext"):script.index("Copy-Tree $PythonDir $pyNext")]
        self.assertIn("$bundle", app_copy)


class Zip(unittest.TestCase):
    def test_it_holds_what_installing_needs_and_no_tests_or_notes(self):
        if not os.path.isdir(os.path.join(ROOT, ".git")):
            self.skipTest("not a git checkout")
        files = build_release.app_files()
        for name in ("Install.cmd", "Uninstall.cmd", "update.ps1", "install_secure.ps1", "install_swap.ps1",
                     "uninstall.ps1", "argus.pyw", "argus/welcome.py", "tools/pack_deps.py", "LICENSE"):
            self.assertIn(name, files)
        self.assertEqual([f for f in files if f.startswith(("tests/", "docs/", ".git"))
                          or f in ("AUDIT.md", "HANDOFF.md", "ROADMAP.md")], [])

    def test_python_is_shipped_without_its_setup_program_and_tests(self):
        source, target = scratch.folder("argus-py-"), os.path.join(scratch.folder("argus-py-"), "python")
        for name in ("python.exe", "pythonw.exe", "python3.dll", "python-3.12.10-amd64.exe", "Lib/os.py",
                     "Lib/test/test_os.py", "Lib/idlelib/idle.py", "Lib/unittest/test/keep.py",
                     "Lib/venv/scripts/x.exe", "DLLs/x.pyd", "Doc/readme.txt"):
            path = os.path.join(source, *name.split("/"))
            os.makedirs(os.path.dirname(path), exist_ok=True)
            open(path, "w").close()
        build_release.copy_python(source, target)
        copied = sorted(os.path.relpath(os.path.join(f, n), target).replace(os.sep, "/")
                        for f, _, names in os.walk(target) for n in names)
        self.assertEqual(copied, ["DLLs/x.pyd", "Lib/os.py", "Lib/unittest/test/keep.py", "python.exe",
                                  "python3.dll", "pythonw.exe"])

    def test_the_double_click_files_run_the_scripts_and_say_so_when_not_extracted(self):
        for cmd, script in (("Install.cmd", "update.ps1"), ("Uninstall.cmd", "uninstall.ps1")):
            text = read(cmd)
            self.assertIn(f'-File "%~dp0{script}"', text)
            self.assertIn("Extract the whole ZIP first", text)


if __name__ == "__main__":
    unittest.main()
