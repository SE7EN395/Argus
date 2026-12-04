"""Perf changes: gauge render cache (pixel-identical hits), whole-degree quantising, graph repaint
cap, and the startup timing helper."""
import logging
import os
import sys
import time
import unittest
from unittest import mock

os.environ.setdefault("ARGUS_DRY_RUN", "1")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from argus import startup_timing  # noqa: E402
from argus import ui_widgets as ui  # noqa: E402

try:
    import tkinter as tk
    _ROOT = tk.Tk()
    _ROOT.withdraw()
except Exception:                    # no display: skip the widget tests
    _ROOT = None


@unittest.skipIf(_ROOT is None, "no Tk")
class GaugeCacheTests(unittest.TestCase):
    def setUp(self):
        ui._RENDER_CACHE.clear()
        ui.render_stats.update(hits=0, misses=0)

    def _gauge(self):
        g = ui.RingGauge(_ROOT, "CPU")
        g.winfo_viewable = lambda: True
        g.winfo_width = lambda: 250
        g.winfo_height = lambda: 150
        g.after_idle = lambda f: None            # we call _render() ourselves
        return g

    def test_quantised_to_whole_degrees(self):
        g = self._gauge()
        g.set(67.6, sub="x")
        self.assertEqual(g.value, 68.0)
        g.request = mock.Mock()
        g.set(68.4, sub="x")                     # still 68: no repaint
        g.request.assert_not_called()
        g.set(69.2, sub="x")
        g.request.assert_called_once()

    def test_cache_hit_is_pixel_identical_to_uncached_render(self):
        g = self._gauge()
        g.set(71.2, sub="35 W · 3.2 GHz")
        g._render()
        self.assertEqual(ui.render_stats["misses"], 1)
        first = g._photo
        g.set(75, sub="35 W · 3.2 GHz")
        g._render()
        g.set(71.0, sub="35 W · 3.2 GHz")
        g._render()
        self.assertEqual(ui.render_stats["hits"], 1)
        self.assertIs(g._photo, first)           # same cached image object
        cached_img = ui._RENDER_CACHE[g._cache_key(250, 150)][0]
        fresh = g._paint(250, 150)               # uncached render of the same state
        self.assertEqual(cached_img.tobytes(), fresh.tobytes())

    def test_key_covers_every_visible_input(self):
        g = self._gauge()
        base = (g.set(60, text=None, sub="a"), g._cache_key(250, 150))[1]
        for kw in (dict(value=61, text=None, sub="a"), dict(value=60, text="x", sub="a"),
                   dict(value=60, text=None, sub="b"), dict(value=60, text=None, sub="a", asleep=True)):
            g.set(**kw)
            self.assertNotEqual(g._cache_key(250, 150), base, kw)
        g.set(60, sub="a")
        self.assertNotEqual(g._cache_key(300, 150), base)

    def test_unchanged_image_not_redrawn(self):
        g = self._gauge()
        g.set(60, sub="a")
        g._render()
        with mock.patch.object(g, "_paint") as paint, mock.patch.object(g, "create_image") as ci:
            g._render()
            paint.assert_not_called()
            ci.assert_not_called()

    def test_lru_is_bounded(self):
        g = self._gauge()
        for v in range(30, 30 + ui._RENDER_CACHE_MAX + 6):
            g.set(v, sub="a")
            g._render()
        self.assertEqual(len(ui._RENDER_CACHE), ui._RENDER_CACHE_MAX)

    def test_graph_never_cached(self):
        gr = ui.LiveGraph(_ROOT)
        self.assertIsNone(gr._cache_key(500, 100))


@unittest.skipIf(_ROOT is None, "no Tk")
class GraphThrottleTests(unittest.TestCase):
    def test_repaint_rate_capped_with_trailing_repaint(self):
        gr = ui.LiveGraph(_ROOT)
        gr.request = mock.Mock()
        gr.after = mock.Mock(return_value="job")
        clock = [100.0]
        with mock.patch.object(ui.time, "monotonic", lambda: clock[0]):
            for _ in range(6):                   # 6 samples inside 0.5 s
                gr.push(60, 50, 30)
                clock[0] += 0.1
        self.assertEqual(gr.request.call_count, 1)
        gr.after.assert_called_once()            # one trailing timer, not one per sample
        gr._trailing()
        self.assertEqual(gr.request.call_count, 2)
        self.assertEqual(len(gr.cpu), 6)         # data is never dropped


class StartupTimingTests(unittest.TestCase):
    def setUp(self):
        self._saved = (list(startup_timing._marks), startup_timing._logged)
        startup_timing._marks.clear()
        startup_timing._logged = False

    def tearDown(self):
        startup_timing._marks[:] = self._saved[0]
        startup_timing._logged = self._saved[1]

    def test_order_format_and_first_wins(self):
        for n in ("a", "b", "a", "c"):
            startup_timing.mark(n)
        self.assertEqual([n for n, _ in startup_timing._marks], ["a", "b", "c"])
        ts = [t for _, t in startup_timing._marks]
        self.assertEqual(ts, sorted(ts))
        s = startup_timing.summary()
        self.assertTrue(s.startswith("startup timings (s since launch): a="))
        self.assertRegex(s, r"a=\d+\.\d\d b=\d+\.\d\d c=\d+\.\d\d$")

    def test_never_raises(self):
        startup_timing.mark(None)
        with mock.patch.object(startup_timing.time, "perf_counter", side_effect=RuntimeError):
            startup_timing.mark("x")
        class Bad:
            def snapshot(self):
                raise RuntimeError("boom")
        log = mock.Mock()
        startup_timing.on_poll(Bad(), log)       # swallowed
        startup_timing.on_poll(Bad(), log)       # and not retried
        log.info.assert_not_called()

    def test_summary_logged_once_when_ready(self):
        ctrl = mock.Mock()
        ctrl.snapshot.side_effect = [{"ready": False}, {"ready": True}, {"ready": True}]
        log = mock.Mock()
        # The give-up timer counts from import time; inside a long full-suite run it would already be over.
        with mock.patch.object(startup_timing, "_GIVE_UP_S", 1e9):
            startup_timing.on_poll(ctrl, log)
            log.info.assert_not_called()
            startup_timing.on_poll(ctrl, log)
            startup_timing.on_poll(ctrl, log)
        log.info.assert_called_once()
        line = log.info.call_args[0][1]
        self.assertIn("first_poll=", line)
        self.assertIn("ctrl_ready=", line)
        self.assertLess(line.index("first_poll="), line.index("ctrl_ready="))

    def test_gives_up_waiting_for_ready(self):
        ctrl = mock.Mock()
        ctrl.snapshot.return_value = {"ready": False}
        log = mock.Mock()
        with mock.patch.object(startup_timing, "_GIVE_UP_S", -1.0):
            startup_timing.on_poll(ctrl, log)
        log.info.assert_called_once()
        self.assertNotIn("ctrl_ready", log.info.call_args[0][1])


if __name__ == "__main__":
    unittest.main()
