"""Adaptive AMD sampling: slow only when cool, flat and not gaming; any change brings back the fast rate.
Run: python -m unittest discover -s tests"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from argus.sensors import FastSensors  # noqa: E402


def sensor(samples, gaming=False, economy=False):
    fs = FastSensors()
    fs.gaming, fs.economy = gaming, economy
    for s in samples:
        fs._recent.append(s)
    return fs


STEADY = [(45.0, 6.0)] * 5


class PacingTests(unittest.TestCase):
    def test_cool_and_steady_is_slow(self):
        self.assertEqual(sensor(STEADY)._amd_pause(), FastSensors.IDLE_PERIOD_S)

    def test_too_few_samples_is_fast(self):
        self.assertEqual(sensor(STEADY[:3])._amd_pause(), 0.02)

    def test_gaming_is_fast(self):
        self.assertEqual(sensor(STEADY, gaming=True)._amd_pause(), 0.02)

    def test_warm_is_fast(self):
        self.assertEqual(sensor([(70.0, 6.0)] * 5)._amd_pause(), 0.02)

    def test_rising_temperature_is_fast(self):
        self.assertEqual(sensor([(45, 6), (45, 6), (46, 6), (47, 6), (49, 6)])._amd_pause(), 0.02)

    def test_power_jump_is_fast(self):
        self.assertEqual(sensor([(45, 6), (45, 6), (45, 6), (45, 25), (45, 30)])._amd_pause(), 0.02)

    def test_battery_keeps_its_slower_rate(self):
        self.assertEqual(sensor(STEADY, economy=True)._amd_pause(), 0.8)


if __name__ == "__main__":
    unittest.main()
