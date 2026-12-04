"""No file uses a global name it never defines or imports (moving code between files loses imports easily).
Run: python -m unittest discover -s tests"""
import ast
import builtins
import glob
import os
import subprocess
import symtable
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ALWAYS = set(dir(builtins)) | {"__file__", "__name__", "__doc__", "__class__", "WindowsError"}


def undefined(path):
    with open(path, encoding="utf-8") as f:
        top = symtable.symtable(f.read(), path, "exec")
    defined = {s.get_name() for s in top.get_symbols() if s.is_assigned() or s.is_imported() or s.is_namespace()}
    used = {}
    stack = [top]
    while stack:
        t = stack.pop()
        stack += t.get_children()
        for s in t.get_symbols():
            if s.is_declared_global() and s.is_assigned():
                defined.add(s.get_name())
            if s.is_referenced() and (t is top or s.is_global()):
                used.setdefault(s.get_name(), t.get_name())
    return {n: where for n, where in used.items() if n not in defined and n not in ALWAYS}


class Names(unittest.TestCase):
    def test_no_undefined_globals(self):
        files = glob.glob(os.path.join(ROOT, "argus", "*.py")) + glob.glob(os.path.join(ROOT, "*.pyw"))
        self.assertGreater(len(files), 30)
        bad = {os.path.basename(p): u for p in files if (u := undefined(p))}
        self.assertEqual(bad, {})

    def test_the_check_notices_a_missing_import(self):
        with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False) as f:
            f.write("import os\nclass A:\n    def f(self):\n        return os.sep + ctk.nothing\n")
        self.addCleanup(os.remove, f.name)
        self.assertEqual(list(undefined(f.name)), ["ctk"])


class Package(unittest.TestCase):
    def test_the_package_is_not_shadowed_by_the_launcher(self):
        """argus.pyw and argus/ share a name; the folder wins only while it has an __init__.py."""
        sys.path.insert(0, ROOT)
        import argus
        self.assertEqual(os.path.normcase(argus.__file__), os.path.normcase(os.path.join(ROOT, "argus", "__init__.py")))

    def test_own_modules_are_only_imported_through_the_package(self):
        """A bare `import sensors` would load a second copy, which patches and `except` clauses would miss."""
        own = {os.path.basename(p)[:-3] for p in glob.glob(os.path.join(ROOT, "argus", "*.py"))}
        bad = []
        for folder in ("argus", "tools", "tests"):
            for p in glob.glob(os.path.join(ROOT, folder, "*.py")):
                with open(p, encoding="utf-8") as f:
                    for n in ast.walk(ast.parse(f.read())):
                        names = ([a.name for a in n.names] if isinstance(n, ast.Import) else
                                 [n.module] if isinstance(n, ast.ImportFrom) else [])
                        bad += [(os.path.basename(p), x) for x in names if x in own]
        self.assertEqual(bad, [])

    def test_importing_the_window_starts_nothing(self):
        """No elevation, single instance, log file or thread until the launcher asks."""
        code = ("import sys, logging, threading; sys.path.insert(0, sys.argv[1]); from argus import app, startup; "
                "print(len(logging.getLogger().handlers), threading.active_count(), app._SHOW_EVENT)")
        with tempfile.TemporaryDirectory() as d:
            r = subprocess.run([sys.executable, "-c", code, ROOT], capture_output=True, text=True, timeout=60,
                               env=dict(os.environ, APPDATA=d, ARGUS_DRY_RUN="1"))
        self.assertEqual(r.stdout.split(), ["0", "1", "None"], r.stderr)


if __name__ == "__main__":
    unittest.main()
