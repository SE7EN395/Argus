"""Best-effort startup timing marks. One summary INFO line per start; never raises, no threads."""
import time

_T0 = time.perf_counter()        # taken when this module is first imported (very early in argus.pyw)
_marks = []                      # [(name, seconds since _T0)] in the order they were taken
_logged = False
_GIVE_UP_S = 45.0                # log the summary anyway if the controller never reports ready


def mark(name):
    """Record `name` once (first call wins). Never raises."""
    try:
        if any(n == name for n, _ in _marks):
            return
        _marks.append((str(name), time.perf_counter() - _T0))
    except Exception:
        pass


def summary():
    try:
        body = " ".join(f"{n}={t:.2f}" for n, t in _marks)
        return "startup timings (s since launch): " + body
    except Exception:
        return "startup timings (s since launch): unavailable"


def on_poll(ctrl, log):
    """Call after each completed UI poll. Marks first_poll / ctrl_ready, logs the summary once."""
    global _logged
    if _logged:
        return
    try:
        mark("first_poll")
        ready = bool(ctrl.snapshot().get("ready"))
        if ready:
            mark("ctrl_ready")
        if ready or time.perf_counter() - _T0 > _GIVE_UP_S:
            _logged = True
            log.info("%s", summary())
    except Exception:
        _logged = True            # best-effort: give up quietly rather than retry every poll
