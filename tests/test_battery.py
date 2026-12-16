import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from controller import BatteryWarning, battery_text

class BatteryTests(unittest.TestCase):
    def test_battery_text(self):
        self.assertEqual(battery_text(3.8, 20), '20%  3.80 V')
        self.assertEqual(battery_text(3.2, 0), '0%  3.20 V')
        self.assertEqual(battery_text(3.8, None), '3.80 V')

    def test_low_duration_and_rebound(self):
        w = BatteryWarning()
        for i in range(20):
            w.update(i / 20, 3.2)
        self.assertEqual(w.level, 0)
        w.update(1, 3.2)
        self.assertEqual(w.level, 1)
        w.update(2, 3.8)
        self.assertEqual(w.level, 1)

    def test_transient_and_gap(self):
        w = BatteryWarning()
        for i in range(30):
            w.update(i / 20, 3.5 if i == 14 else 3.15)
        w.update(4, 3.1)
        self.assertEqual(w.level, 0)

    def test_critical_immediate_and_latched(self):
        w = BatteryWarning()
        w.update(0, 3.0)
        self.assertEqual(w.level, 2)
        for i in range(30):
            w.update(i / 20, 3.15)
        self.assertEqual(w.level, 2)
        self.assertEqual(BatteryWarning().level, 0)
