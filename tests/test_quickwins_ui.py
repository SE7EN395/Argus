"""Quick-win UI helpers: hardware name cleaning, labels, gauge sub-labels, hotkey timeout detection."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["ARGUS_DRY_RUN"] = "1"

from argus import hotkey                                   # noqa: E402
from argus import ui_widgets as ui                         # noqa: E402
from argus import version                                  # noqa: E402


class CleanNames(unittest.TestCase):
    def test_cpu(self):
        c = ui.clean_cpu_name
        self.assertEqual(c("AMD Ryzen 7 260 w/ Radeon 780M Graphics"), "Ryzen 7 260")
        self.assertEqual(c("AMD Ryzen 7 260 with Radeon Graphics"), "Ryzen 7 260")
        self.assertEqual(c("Intel(R) Core(TM) i7-13620H"), "Core i7-13620H")
        self.assertEqual(c("12th Gen Intel(R) Core(TM) i7-12700H"), "Core i7-12700H")
        self.assertEqual(c("Intel(R) Core(TM) i7-9750H CPU @ 2.60GHz"), "Core i7-9750H")
        self.assertEqual(c("AMD Ryzen 9 7940HS  8-Core Processor"), "Ryzen 9 7940HS")
        self.assertEqual(c(None), "")

    def test_model(self):
        m = ui.clean_model_name
        self.assertEqual(m("HP Victus by HP Laptop 15-fb3xxx"), "Victus 15-fb3xxx")
        self.assertEqual(m("OMEN by HP Gaming Laptop 16-xf0xxx"), "OMEN 16-xf0xxx")
        self.assertEqual(m("To be filled by O.E.M."), "")
        self.assertEqual(m(""), "")

    def test_gpu(self):
        self.assertEqual(ui.clean_gpu_name("NVIDIA GeForce RTX 5050 Laptop GPU"), "RTX 5050")
        self.assertEqual(ui.pick_gpu(["AMD Radeon(TM) Graphics", "NVIDIA GeForce RTX 5050 Laptop GPU"]), "RTX 5050")
        self.assertEqual(ui.pick_gpu(["AMD Radeon(TM) Graphics"]), "")          # integrated only
        self.assertEqual(ui.pick_gpu(["Intel(R) UHD Graphics"]), "")
        self.assertEqual(ui.pick_gpu(["AMD Radeon RX 7600M XT"]), "Radeon RX 7600M XT")
        self.assertIn("A370M", ui.pick_gpu(["Intel(R) Arc(TM) A370M Graphics"]))
        self.assertEqual(ui.pick_gpu([]), "")

    def test_header(self):
        self.assertEqual(ui.header_text(), ui.HEADER_PLACEHOLDER)
        self.assertEqual(ui.header_text("Ryzen 7 260", "Victus 15-fb3xxx", "RTX 5050"),
                         "Ryzen 7 260 · RTX 5050 · Victus 15-fb3xxx")
        self.assertEqual(ui.header_text(cpu="Ryzen 7 260"), "Ryzen 7 260")


class Labels(unittest.TestCase):
    def test_cap_label(self):
        self.assertEqual(ui.cap_label(4200), "Cap CPU at 4.2 GHz")
        self.assertEqual(ui.cap_label(3800), "Cap CPU at 3.8 GHz")
        self.assertEqual(ui.cap_label(0), "Cap CPU speed in games")
        self.assertEqual(ui.cap_label(None), "Cap CPU speed in games")

    def test_subs_stable_under_jitter(self):
        self.assertEqual(ui.cpu_sub(31.6, 3456), ui.cpu_sub(32.2, 3499))
        self.assertEqual(ui.cpu_sub(31.6, 3456), "32 W · 3.5 GHz")
        self.assertEqual(ui.gpu_sub(55.4, 1834), ui.gpu_sub(55.0, 1829))
        self.assertEqual(ui.gpu_sub(55.4, 1834), "55 W · 1830 MHz")
        self.assertEqual(ui.cpu_sub(None, None), "")
        self.assertEqual(ui.gpu_sub(None, 0), "")

    def test_version(self):
        self.assertRegex(version.__version__, r"^\d+\.\d+\.\d+$")


class HotkeyTimeout(unittest.TestCase):
    class _Exc(Exception):
        def __init__(self, scode):
            super().__init__("com error")
            self.excepinfo = (0, "SWbemEventSource", "Timed out", None, 0, scode)

    def test_timeout_recognised(self):
        self.assertTrue(hotkey.is_wbem_timeout(self._Exc(hotkey.WBEM_S_TIMEDOUT)))

    def test_other_errors_not_timeout(self):
        self.assertFalse(hotkey.is_wbem_timeout(self._Exc(-2147217407)))
        self.assertFalse(hotkey.is_wbem_timeout(RuntimeError("x")))
        self.assertFalse(hotkey.is_wbem_timeout(None))

    def test_backoff_unchanged(self):
        self.assertEqual(hotkey.backoff_s(1), 0.2)
        self.assertEqual(hotkey.backoff_s(10), 5.0)


if __name__ == "__main__":
    unittest.main()
