"""Builds the release ZIP: Argus together with a private Python, so that installing needs no Python and no typing.

    python tools/build_release.py --python <Python 3.12 folder with requirements.txt installed> --out <folder>

GitHub runs this for every release (.github/workflows/release.yml). The ZIP holds the same files as the code,
plus python\\, which install_secure.ps1 prefers over any Python on the PC.
"""
import argparse
import fnmatch
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP = ("argus.pyw", "argus.ico", "argus/*.py", "Install.cmd", "Uninstall.cmd", "install_autostart.ps1",
       "install_secure.ps1", "install_swap.ps1", "update.ps1", "uninstall.ps1", "requirements.txt",
       "tools/pack_deps.py", "README.md", "CHANGELOG.md", "LICENSE", "SECURITY.md")
# the same folders install_secure.ps1 leaves out; site-packages is rebuilt with only what Argus needs
PYTHON_SKIP = {"__pycache__", "doc", "include", "libs", "site-packages", "scripts"}
LIB_SKIP = {"test", "ensurepip", "idlelib"}       # Python's own tests, pip's installer and its editor
PROGRAMS = {"python.exe", "pythonw.exe"}         # GitHub's Python folder also holds its own 27 MB setup program
DEPS = ("customtkinter", "pywin32", "psutil", "nvidia-ml-py", "pillow", "pystray")
CHECK = r"""
import os, sys
stage = os.path.normcase(sys.argv[1]) + os.sep
sys.path.insert(0, sys.argv[1])
import tkinter, customtkinter, win32api, win32event, win32security, pythoncom, win32com.client, psutil, pynvml, PIL, pystray
from argus import app, startup, gpu_curves, nvservice, amd_sensor, battery
window = tkinter.Tk()
tcl = window.tk.eval("info library")
window.destroy()
for path in (sys.prefix, tcl, tkinter.__file__, customtkinter.__file__, win32api.__file__, psutil.__file__, app.__file__):
    assert os.path.normcase(os.path.abspath(path)).startswith(stage), path
print("ok", sys.version.split()[0])
"""


def version(root=ROOT):
    with open(os.path.join(root, "argus", "version.py"), encoding="utf-8") as f:
        return re.search(r'__version__ = "([^"]+)"', f.read()).group(1)


def app_files(root=ROOT):
    """The repository's tracked files that belong in the ZIP."""
    tracked = subprocess.run(["git", "ls-files", "-z"], cwd=root, check=True, capture_output=True).stdout
    names = [n for n in tracked.decode("utf-8").split("\0") if n]
    return sorted(n for n in names if any(fnmatch.fnmatchcase(n, p) for p in APP)
                  and n.count("/") <= 1)


def copy_python(source, target):
    source = os.path.abspath(source)

    def left_out(folder, names):
        at = os.path.normcase(os.path.relpath(folder, source))
        skip = []
        for n in names:
            low = n.lower()
            if os.path.isdir(os.path.join(folder, n)):
                if low in PYTHON_SKIP or (at == "lib" and low in LIB_SKIP):
                    skip.append(n)
            elif at == "." and low.endswith(".exe") and low not in PROGRAMS:
                skip.append(n)
        return skip

    shutil.copytree(source, target, ignore=left_out)


def build(python_dir, out, root=ROOT):
    os.makedirs(out, exist_ok=True)
    name = f"Argus-{version(root)}-windows.zip"
    with tempfile.TemporaryDirectory(prefix="argus-release-") as work:
        stage = os.path.join(work, "Argus")
        files = app_files(root)
        for rel in files:
            dst = os.path.join(stage, *rel.split("/"))
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy2(os.path.join(root, *rel.split("/")), dst)
        python = os.path.join(stage, "python")
        copy_python(python_dir, python)
        pack = os.path.join(stage, "tools", "pack_deps.py")
        subprocess.run([os.path.join(python_dir, "python.exe"), pack,
                        os.path.join(python, "Lib", "site-packages"), *DEPS], check=True)
        own = os.path.join(python, "python.exe")
        env = dict(os.environ, APPDATA=os.path.join(work, "appdata"), ARGUS_DRY_RUN="1")
        subprocess.run([own, "-I", "-B", "-c", CHECK, stage], check=True, env=env)
        # what the installer will do on the user's PC: copy the packages again, out of the ZIP's own Python
        subprocess.run([own, "-I", "-B", pack, os.path.join(work, "again"), *DEPS], check=True, env=env,
                       stdout=subprocess.DEVNULL)
        path = os.path.join(out, name)
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
            for folder, dirs, names in os.walk(stage):
                dirs[:] = [d for d in dirs if d != "__pycache__"]
                for n in names:
                    full = os.path.join(folder, n)
                    z.write(full, os.path.relpath(full, work))
    return path, len(files)


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--python", required=True, help="the Python folder to ship")
    ap.add_argument("--out", required=True, help="where to write the ZIP")
    a = ap.parse_args()
    path, count = build(os.path.abspath(a.python), os.path.abspath(a.out))
    print(f"Built {path}: {count} Argus files and a private Python, {os.path.getsize(path) / 1e6:.0f} MB")


if __name__ == "__main__":
    sys.exit(main())
