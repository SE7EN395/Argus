"""Argus - the all-seeing control panel for HP Victus laptops: temperatures, fans, power, games.

Modes
  HP Default : fans run on the HP BIOS's own logic (what you had before).
  Auto       : this app sets fan speed from the hotter of CPU/GPU using your curve.
  Manual     : fixed CPU/GPU fan speeds from the sliders.
Safety: in Auto/Manual, fans go to full speed near the CPU's limit.
On exit the fans are always handed back to the HP BIOS.
"""
import ctypes
import logging
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from argus import startup  # noqa: E402  (stdlib only; importing it changes nothing)

startup.harden_env()
elevated = bool(ctypes.windll.shell32.IsUserAnAdmin())
junctions_blocked = elevated and startup.block_untrusted_junctions()   # before the first write to the data folder
from argus import startup_timing  # noqa: E402  (stdlib only; its clock starts here)

startup.setup_logging()
startup.ensure_admin(os.path.abspath(__file__))      # before the slow imports: a plain launch ends here
if elevated and not junctions_blocked:
    logging.getLogger("argus").warning("this Windows version cannot block redirected folders")
_MUTEX, show_event = startup.single_instance()       # the mutex is held for as long as the process lives
from argus import app_identity, priority  # noqa: E402

priority.raise_priority()
app_identity.set_process_id()      # Argus's own taskbar identity (so it can be pinned), not "pythonw.exe"
startup_timing.mark("admin")

if __name__ == "__main__":
    try:
        from argus import app  # noqa: E402

        app.run(show_event)
    except Exception:
        logging.getLogger("argus").exception("fatal")
        raise
