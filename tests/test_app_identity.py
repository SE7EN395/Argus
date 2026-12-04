"""Taskbar identity: the process id, the window's relaunch properties and the Start Menu shortcut must all
carry the same AppUserModelID, so pinning Argus pins Argus (not pythonw.exe).
Run: python -m unittest discover -s tests
"""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["ARGUS_DRY_RUN"] = "1"

from argus import app_identity as ai  # noqa: E402

try:
    from win32com.propsys import propsys  # noqa: F401
    HAVE_SHELL = sys.platform == "win32"
except Exception:  # pragma: no cover
    HAVE_SHELL = False


class Paths(unittest.TestCase):
    def test_pythonw_is_used_instead_of_python(self):
        self.assertEqual(ai.pythonw_path(r"C:\Argus\python\python.exe"), r"C:\Argus\python\pythonw.exe")
        self.assertEqual(ai.pythonw_path(r"C:\Argus\python\pythonw.exe"), r"C:\Argus\python\pythonw.exe")

    def test_relaunch_command_quotes_both_paths_and_is_isolated(self):
        cmd = ai.relaunch_command(r"C:\Program Files\Argus\app\argus.pyw", r"C:\Program Files\Argus\python\python.exe")
        self.assertEqual(cmd, '"C:\\Program Files\\Argus\\python\\pythonw.exe" -I "C:\\Program Files\\Argus\\app\\argus.pyw"')


@unittest.skipUnless(HAVE_SHELL, "needs Windows shell property support (pywin32)")
class Identity(unittest.TestCase):
    def test_process_id_is_set(self):
        self.assertTrue(ai.set_process_id())
        self.assertEqual(ai.get_process_id(), ai.APP_ID)

    def test_window_gets_id_and_relaunch_command(self):
        import ctypes
        import tkinter as tk
        root = tk.Tk()
        try:
            root.geometry("+-3000+-3000")
            root.update_idletasks()
            hwnd = ctypes.windll.user32.GetParent(root.winfo_id())
            cmd = ai.relaunch_command(r"C:\x\argus.pyw", r"C:\x\python.exe")
            self.assertTrue(ai.set_window_identity(hwnd, cmd, r"C:\x\argus.ico"))
            got = ai.read_window_identity(hwnd)
        finally:
            root.destroy()
        self.assertEqual(got["id"], ai.APP_ID)
        self.assertEqual(got["command"], cmd)
        self.assertEqual(got["name"], "Argus")
        self.assertEqual(got["icon"], r"C:\x\argus.ico,0")

    def test_bad_window_handle_is_not_fatal(self):
        self.assertFalse(ai.set_window_identity(0xDEADBEEF, "x", "y"))

    def test_shortcut_carries_target_arguments_icon_and_id(self):
        with tempfile.TemporaryDirectory() as d:
            lnk = os.path.join(d, "Argus.lnk")
            app = os.path.join(d, "app")
            os.makedirs(app)
            ai.make_start_menu_shortcut(lnk, app_dir=app, executable=os.path.join(d, "python", "python.exe"))
            got = ai.read_shortcut(lnk)
        self.assertEqual(got["target"], os.path.join(d, "python", "pythonw.exe"))
        self.assertEqual(got["args"], f'-I "{os.path.join(app, "argus.pyw")}"')
        self.assertEqual(got["icon"], os.path.join(app, "argus.ico"))
        self.assertEqual(got["workdir"], app)
        self.assertEqual(got["id"], ai.APP_ID)

    def test_shortcut_can_be_rewritten_in_place(self):
        with tempfile.TemporaryDirectory() as d:
            lnk = os.path.join(d, "Argus.lnk")
            ai.create_shortcut(lnk, r"C:\old\pythonw.exe", r'"C:\old\argus.pyw"', r"C:\old", r"C:\old\a.ico")
            ai.create_shortcut(lnk, r"C:\new\pythonw.exe", r'-I "C:\new\argus.pyw"', r"C:\new", r"C:\new\a.ico")
            got = ai.read_shortcut(lnk)
        self.assertEqual(got["target"], r"C:\new\pythonw.exe")
        self.assertEqual(got["id"], ai.APP_ID)


if __name__ == "__main__":
    unittest.main()
