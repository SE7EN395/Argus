"""Runs the real Controller thread (Controller.run) against a fake BIOS and fake sensors.

Everything that touches the machine (display, refresh rate, NVIDIA service, powercfg, Afterburner)
is replaced, so these tests are safe to run anywhere. Run: python -m unittest discover -s tests
"""
import os
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["ARGUS_DRY_RUN"] = "1"     # never touch the real power plan or start real programs
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import scratch                            # noqa: E402

from argus import battery                      # noqa: E402
from argus import cpu_info                     # noqa: E402
from argus import controller as C              # noqa: E402
from argus import game_handling                            # noqa: E402
from argus import display                      # noqa: E402
from argus import drr                          # noqa: E402
from argus import nvservice                    # noqa: E402
from argus.hp_bios import LEVEL_MAX   # noqa: E402

CURVE = [[45, 2000], [55, 2800], [65, 3600], [75, 4500], [85, 5500]]
BASE_MHZ = 3800     # the processor these tests describe, whatever the PC running them has


class Bios:
    def __init__(self):
        self.levels = (20, 20)
        self.maxfan = False
        self.released = False
        self.perf = False
        self.calls = []
        self.fail_levels = False
        self.lock = threading.Lock()

    def fan_levels(self):
        if self.fail_levels:
            raise RuntimeError("wmi hiccup")
        return self.levels

    def max_fan(self):
        return self.maxfan

    def set_max_fan(self, on):
        self.maxfan = on
        self.calls.append(("maxfan", on))

    def set_fan_levels(self, a, b):
        self.levels, self.released = (a, b), False
        self.calls.append(("levels", a, b))

    def set_hp_mode(self, perf):
        self.perf = perf
        self.calls.append(("mode", perf))

    def release_to_bios(self):
        self.released = True
        self.calls.append(("release",))


class Sensors(threading.Thread):
    temp = 50.0
    gpu = None
    ppt = 20.0
    stale = False

    def __init__(self):
        super().__init__(daemon=True)
        self.ready = threading.Event()
        self.ready.set()
        self.watch_gpu = self.gaming = self.economy = False

    def run(self):
        pass

    def stop(self):
        pass

    def get(self):
        now = time.monotonic()
        t = now - 60 if Sensors.stale else now
        return {"cpu": Sensors.temp, "cpu_t": t, "ppt": Sensors.ppt, "gpu": Sensors.gpu, "gpu_t": now,
                "cpu_source": "AMD", "gpu_name": "GPU", "gpu_awake": Sensors.gpu is not None,
                "gpu_w": None, "gpu_thermal": None}


class NoNvidia:
    state = "fake"

    def __init__(self, enabled=True): pass
    def start(self): pass
    def set_needed(self, n): pass
    def set_enabled(self, e): pass
    def hold(self, m=30): pass
    def open_control_panel(self): pass
    def stop_manager(self): pass


class NoBattery:
    def read(self):
        return {"percent": 50}


class LoopHarness:
    """setUp/tearDown/start/wait/stop for tests that run the real Controller thread (mix-in)."""

    def setUp(self):
        alive = [t for t in threading.enumerate() if isinstance(t, C.Controller) and t.is_alive()]
        if alive:   # a previous test left its controller running: it would write into this test's records
            raise AssertionError(f"{len(alive)} controller thread(s) leaked from an earlier test")
        self.saved = (C.HpBios, C.FastSensors, C.TICK_S, game_handling.GAME_END_GRACE_S, display.on_battery,
                      display.internal_display, drr.state, drr.set_dynamic, nvservice.NvidiaServiceManager,
                      battery.BatteryInfo)
        self.saved_base, cpu_info.base_mhz = cpu_info.base_mhz, lambda: BASE_MHZ
        self.c = None
        self.bios = Bios()
        Sensors.temp, Sensors.gpu, Sensors.ppt, Sensors.stale = 50.0, None, 20.0, False
        C.HpBios = lambda: self.bios
        C.FastSensors = Sensors
        C.TICK_S = 0.04
        game_handling.GAME_END_GRACE_S = 0.2
        display.on_battery = lambda: False
        display.internal_display = lambda: None          # no display changes, ever
        drr.state = lambda: {}
        drr.set_dynamic = lambda *a, **k: 0
        nvservice.NvidiaServiceManager = NoNvidia
        battery.BatteryInfo = NoBattery
        self.found = None

    def tearDown(self):
        if self.c is not None and self.c.is_alive():    # a failed test never reached stop()
            self.c.stop(timeout=5)
        cpu_info.base_mhz = self.saved_base
        (C.HpBios, C.FastSensors, C.TICK_S, game_handling.GAME_END_GRACE_S, display.on_battery, display.internal_display,
         drr.state, drr.set_dynamic, nvservice.NvidiaServiceManager, battery.BatteryInfo) = self.saved

    def start(self, **over):
        settings = {"curve": CURVE, "curve_gpu": CURVE, "manual": [3000, 3000], "mode": "auto",
                    "_state_path": os.path.join(scratch.folder(), "state.txt"), "game_boost": True,
                    "game_afterburner": False, "game_cpu_cap_mhz": 0, "nvidia_sleep": False,
                    "ppt_lead_c": 0, "ctrl_tau": 0.5, "target_temp_c": 75}
        settings.update(over)
        self.c = C.Controller(settings, settings.pop("support", None))
        self.c.games.find = lambda: self.found
        self.c.start()
        self.wait(lambda: self.c.snapshot().get("ready"), "controller never became ready")
        return self.c

    def wait(self, cond, msg, timeout=6.0):
        end = time.time() + timeout
        while time.time() < end:
            if cond():
                return
            time.sleep(0.02)
        self.fail(msg + f" | state={ {k: v for k, v in self.c.snapshot().items() if k in ('error', 'mode', 'target', 'boosting')} }"
                        f" | last calls={self.bios.calls[-6:]}")

    def stop(self):
        self.c.stop(timeout=5)
        self.assertFalse(self.c.is_alive(), "controller thread did not stop")


class Loop(LoopHarness, unittest.TestCase):
    # ------------------------------------------------------------------------
    def test_auto_mode_follows_temperature(self):
        self.start()
        self.wait(lambda: self.bios.levels[0] == C.curve_level(CURVE, 50), "fans did not reach the 50 C level")
        Sensors.temp = 80.0
        self.wait(lambda: self.bios.levels[0] >= C.curve_level(CURVE, 78), "fans did not speed up at 80 C")
        self.assertIsNone(self.c.snapshot()["error"])
        self.stop()

    def test_critical_temperature_forces_full_speed(self):
        self.start()
        Sensors.temp = 97.0
        self.wait(lambda: self.c.snapshot()["critical"], "critical latch never set at 97 C")
        self.assertEqual(self.bios.levels, (LEVEL_MAX, LEVEL_MAX))
        Sensors.temp = 60.0
        self.wait(lambda: not self.c.snapshot()["critical"], "critical latch never released at 60 C")
        self.stop()

    def test_bios_mode_hands_fans_back_and_back_again(self):
        c = self.start()
        c.send("mode", "bios")
        self.wait(lambda: self.bios.released, "fans not handed to the BIOS")
        c.send("mode", "manual")
        self.wait(lambda: self.bios.levels == (30, 30) and not self.bios.released, "manual speed not applied")
        c.send("mode", "target")
        self.wait(lambda: self.c.snapshot().get("mode") == "target" and not self.bios.released, "target mode idle")
        self.stop()

    def test_target_mode_raises_fans_when_hot(self):
        c = self.start(mode="target", target_temp_c=60)
        Sensors.temp = 62.0
        self.wait(lambda: self.c.snapshot().get("target") is not None, "no target level")
        first = self.c.snapshot()["target"][0]
        Sensors.temp = 72.0
        self.wait(lambda: self.c.snapshot()["target"][0] > first + 3, "fans did not climb above the target")
        self.assertIsNone(c.snapshot()["error"])
        self.stop()

    def test_sensor_loss_hands_fans_back(self):
        self.start()
        self.wait(lambda: not self.bios.released and self.bios.levels[0] >= 20, "never took control")
        Sensors.stale = True
        self.wait(lambda: self.bios.released, "fans not handed back when the sensor went stale")
        self.assertIsNone(self.c.snapshot()["error"])
        self.stop()

    def test_game_boost_cycle(self):
        c = self.start()
        self.found = "game.exe"
        self.wait(lambda: c.snapshot().get("boosting"), "boost did not start")
        self.wait(lambda: self.bios.perf and self.bios.levels == (LEVEL_MAX, LEVEL_MAX), "no Performance + max fans")
        self.found = None
        self.wait(lambda: not c.snapshot().get("boosting"), "boost did not end")
        self.wait(lambda: not self.bios.perf, "Performance mode left on")
        self.stop()

    def test_restore_everything_during_a_game(self):
        c = self.start()
        self.found = "game.exe"
        self.wait(lambda: c.snapshot().get("boosting"), "boost did not start")
        c.send("maxfan", True)
        self.wait(lambda: self.bios.maxfan, "max fan not set")
        c.send("restore_all")
        self.wait(lambda: self.bios.released and not self.bios.maxfan and not self.bios.perf, "not fully restored")
        time.sleep(0.4)
        self.assertFalse(c.snapshot().get("boosting"), "boost came back for the same game")
        self.assertTrue(self.bios.released)
        self.stop()

    def test_max_fan_toggle_and_exit_cleanup(self):
        c = self.start()
        c.send("maxfan", True)
        self.wait(lambda: self.bios.maxfan and c.snapshot().get("maxfan"), "max fan not reported")
        time.sleep(0.3)
        self.assertTrue(self.bios.maxfan, "the guard switched our own max-fan back off")
        self.stop()
        self.assertFalse(self.bios.maxfan, "max fan left on at exit")
        self.assertTrue(self.bios.released, "fans not handed back at exit")

    def test_external_max_fan_is_switched_off_in_auto(self):
        self.start()
        self.bios.maxfan = True                      # e.g. OMEN Hub turning it on at boot
        self.wait(lambda: not self.bios.maxfan, "external max fan not cleared", timeout=8)
        self.stop()

    def test_survives_bios_read_errors(self):
        self.start()
        self.bios.fail_levels = True
        time.sleep(0.5)
        self.assertTrue(self.c.is_alive())
        self.assertIsNone(self.c.snapshot()["error"])
        self.bios.fail_levels = False
        Sensors.temp = 80.0
        self.wait(lambda: self.bios.levels[0] >= C.curve_level(CURVE, 78), "control did not recover")
        self.stop()

    def test_exit_in_performance_mode_restores_default(self):
        self.start()
        self.found = "game.exe"
        self.wait(lambda: self.bios.perf, "perf not on")
        self.stop()
        self.assertFalse(self.bios.perf, "Performance mode left on at exit")

    def test_resume_gap_reasserts_control(self):
        self.start()
        self.wait(lambda: not self.bios.released and self.bios.levels[0] >= 20, "never took control")
        self.bios.calls.clear()
        real = time.time
        time.time = lambda: real() + 100             # the clock jumps: the PC slept
        try:
            self.wait(lambda: ("mode", False) in self.bios.calls, "no re-assert after the clock jump")
        finally:
            time.time = real
        self.stop()


if __name__ == "__main__":
    unittest.main()
