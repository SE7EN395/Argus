"""Gives Argus its own Windows taskbar identity, so it can be pinned and launched from the pin.

Without this, Windows treats the window as "pythonw.exe": pinning it pins Python itself (Python icon, no
arguments), and clicking the pin starts nothing useful. With an explicit AppUserModelID shared by
  * the process,
  * the main window (plus the command Windows should run to relaunch it), and
  * the Start Menu shortcut,
the taskbar button, the pin and the Start Menu entry are one app that launches `pythonw -I argus.pyw`
(the launcher then asks the elevated scheduled task to start or show Argus, as before).

Command line (used by install_secure.ps1; run it with the installed Python):
    python app_identity.py make-shortcut [path\\to\\Argus.lnk]
"""
import ctypes
import os
import sys

APP_ID = "Argus.FanControl"
DISPLAY_NAME = "Argus"
START_MENU_LNK = "Argus.lnk"


def pythonw_path(executable=None):
    """The windowless interpreter next to `executable` (default: the running one)."""
    exe = executable or sys.executable
    d, name = os.path.split(exe)
    return os.path.join(d, "pythonw.exe") if name.lower() == "python.exe" else exe


def relaunch_command(script=None, executable=None):
    """The command line that starts Argus (non-elevated launcher: it asks the task to start/show the app)."""
    script = script or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "argus.pyw")
    return f'"{pythonw_path(executable)}" -I "{script}"'


def set_process_id(app_id=APP_ID):
    """Call once, before any window exists. Returns True on success."""
    try:
        return ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(ctypes.c_wchar_p(app_id)) == 0
    except Exception:
        return False


def get_process_id():
    try:
        out = ctypes.c_wchar_p()
        if ctypes.windll.shell32.GetCurrentProcessExplicitAppUserModelID(ctypes.byref(out)) != 0:
            return None
        return out.value
    except Exception:
        return None


def _props():
    from win32com.propsys import propsys, pscon
    return propsys, pscon


def set_window_identity(hwnd, command=None, icon_path=None, name=DISPLAY_NAME, app_id=APP_ID):
    """Stamp the top-level window with the app id and the relaunch command/icon/name Windows uses when the
    running window is pinned. Best effort: returns True when all properties were written."""
    try:
        propsys, pscon = _props()
        store = propsys.SHGetPropertyStoreForWindow(int(hwnd), propsys.IID_IPropertyStore)
        pv = propsys.PROPVARIANTType
        store.SetValue(pscon.PKEY_AppUserModel_ID, pv(app_id))
        if command:
            store.SetValue(pscon.PKEY_AppUserModel_RelaunchCommand, pv(command))
            store.SetValue(pscon.PKEY_AppUserModel_RelaunchDisplayNameResource, pv(name))
            if icon_path:
                store.SetValue(pscon.PKEY_AppUserModel_RelaunchIconResource, pv(f"{icon_path},0"))
        store.Commit()
        return True
    except Exception:
        return False


def read_window_identity(hwnd):
    """{'id', 'command', 'name', 'icon'} as stored on the window (for tests and diagnostics)."""
    propsys, pscon = _props()
    store = propsys.SHGetPropertyStoreForWindow(int(hwnd), propsys.IID_IPropertyStore)

    def get(key):
        try:
            return store.GetValue(key).GetValue()
        except Exception:
            return None
    return {"id": get(pscon.PKEY_AppUserModel_ID),
            "command": get(pscon.PKEY_AppUserModel_RelaunchCommand),
            "name": get(pscon.PKEY_AppUserModel_RelaunchDisplayNameResource),
            "icon": get(pscon.PKEY_AppUserModel_RelaunchIconResource)}


def start_menu_shortcut_path():
    appdata = os.environ.get("APPDATA") or os.path.expanduser(r"~\AppData\Roaming")
    return os.path.join(appdata, "Microsoft", "Windows", "Start Menu", "Programs", START_MENU_LNK)


def create_shortcut(lnk_path, target, arguments, workdir, icon_path, description="Argus", app_id=APP_ID):
    """Write a .lnk that carries the same AppUserModelID as the running app, so pinning it (from the Start
    Menu or from a running window) pins Argus, not Python."""
    import pythoncom
    from win32com.shell import shell
    propsys, pscon = _props()
    link = pythoncom.CoCreateInstance(shell.CLSID_ShellLink, None, pythoncom.CLSCTX_INPROC_SERVER,
                                      shell.IID_IShellLink)
    link.SetPath(target)
    link.SetArguments(arguments)
    link.SetWorkingDirectory(workdir)
    link.SetIconLocation(icon_path, 0)
    link.SetDescription(description)
    store = link.QueryInterface(propsys.IID_IPropertyStore)
    store.SetValue(pscon.PKEY_AppUserModel_ID, propsys.PROPVARIANTType(app_id))
    store.Commit()
    os.makedirs(os.path.dirname(lnk_path), exist_ok=True)
    link.QueryInterface(pythoncom.IID_IPersistFile).Save(lnk_path, 0)


def read_shortcut(lnk_path):
    """{'target', 'args', 'icon', 'workdir', 'id'} of a .lnk (for tests and diagnostics)."""
    import pythoncom
    from win32com.shell import shell
    propsys, pscon = _props()
    link = pythoncom.CoCreateInstance(shell.CLSID_ShellLink, None, pythoncom.CLSCTX_INPROC_SERVER,
                                      shell.IID_IShellLink)
    link.QueryInterface(pythoncom.IID_IPersistFile).Load(lnk_path, 0)
    store = link.QueryInterface(propsys.IID_IPropertyStore)
    try:
        app_id = store.GetValue(pscon.PKEY_AppUserModel_ID).GetValue()
    except Exception:
        app_id = None
    return {"target": link.GetPath(0)[0], "args": link.GetArguments(), "icon": link.GetIconLocation()[0],
            "workdir": link.GetWorkingDirectory(), "id": app_id}


def make_start_menu_shortcut(lnk_path=None, app_dir=None, executable=None):
    """(Re)create the Start Menu shortcut for the copy of Argus that is running this code."""
    app_dir = app_dir or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    script = os.path.join(app_dir, "argus.pyw")
    lnk = lnk_path or start_menu_shortcut_path()
    create_shortcut(lnk, pythonw_path(executable), f'-I "{script}"', app_dir, os.path.join(app_dir, "argus.ico"))
    return lnk


if __name__ == "__main__":
    if len(sys.argv) >= 2 and sys.argv[1] == "make-shortcut":
        path = make_start_menu_shortcut(sys.argv[2] if len(sys.argv) > 2 else None)
        print("shortcut written:", path)
        print(read_shortcut(path))
    else:
        print(__doc__)
