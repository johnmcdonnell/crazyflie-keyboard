import csv
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import flow_bench as bench


class FlowTest(unittest.TestCase):
    def test_heading(self):
        a = (0, 0, 10, 20, 90)
        x, y, yaw = bench.relative(a, (1, 1, 9, 22, 90))
        self.assertAlmostEqual(x, 2)
        self.assertAlmostEqual(y, 1)
        self.assertEqual(yaw, 0)

    def test_wrap(self):
        self.assertEqual(bench.relative([0, 0, 0, 0, 179], [0, 0, 0, 0, -179])[2], 2)

    def test_csv(self):
        with (
            tempfile.TemporaryDirectory() as d,
            patch.object(bench, "WORK_DIR", Path(d)),
        ):
            samples = [(t, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 20, 176, 2) for t in (1, 5, 15, 17)]
            name = bench.save(samples, 5, 1.8288, True)
            with (Path(d) / name).open() as src:
                rows = list(csv.DictReader(src))
            self.assertEqual(
                [r["phase"] for r in rows], ["hold", "move", "settle", "done"]
            )
            self.assertEqual(rows[0]["motion.motion"], "176")
            self.assertEqual(rows[0]["reset_messages_seen"], "2")
            self.assertEqual(rows[0]["pm.batteryLevel"], "20")
            self.assertEqual(rows[0]["motion.deltaY"], "7")
            self.assertEqual(rows[0]["motion.squal"], "11")
            self.assertEqual(rows[0]["stateEstimate.vy"], "10")

    def test_axes(self):
        a = (0, 0, 0, 0, 90)
        b = (1, 1, 0, 1, 90, 400, -4, 1, 3.9, 0, 2, None)
        raw, quality, velocity, pos = bench.traces(a, b)
        self.assertEqual(raw, (-4, 1))
        self.assertEqual(quality, (None,))
        self.assertAlmostEqual(velocity[0], 2)
        self.assertAlmostEqual(velocity[1], 0)
        self.assertAlmostEqual(pos[0], 1)

    def test_optional_quality(self):
        from cflib.crazyflie.log import LogConfig

        for present in (True, False):
            log = LogConfig("Test", 50)
            bench.configure(log, {"motion": {"squal": 1, "motion": 1}, "pm": {"batteryLevel": 1}} if present else {})
            self.assertEqual(
                len(log.variables) + len(log.default_fetch_as), 9 + 3 * present
            )

    @patch("flow_bench.shutil.which", return_value="/usr/bin/say")
    @patch("flow_bench.subprocess.Popen")
    def test_voice(self, speak, which):
        voice = bench.Voice()
        for step in ("hold", "hold", "move", "move", "settle", "done"):
            voice.announce(step)
        self.assertEqual(
            [c.args[0][-1] for c in speak.call_args_list],
            ["Hold still", "Move forward", "Hold still", "Done. Saved."],
        )
        voice.enabled = False
        voice.announce("hold")
        self.assertEqual(speak.call_count, 4)

    def test_live_diagnostics(self):
        def row(t, flag, resets=0):
            return (t, *([0]*8), 3, 4, 60, 70, flag, resets)
        rows = [row(1,48), row(2,48), row(3,176)]
        flag, speed, status, color = bench.diagnostics(rows, 3)
        self.assertEqual((flag, speed), ("0xB0   ·   50% B0", "5.00 m/s"))
        self.assertEqual(color, bench.GOLD)
        self.assertEqual(bench.diagnostics(rows, 3.5)[2], "No live data")
        self.assertEqual(bench.diagnostics([row(3,None,2)],3)[0], "Unavailable")
        self.assertEqual(bench.diagnostics([row(3,48,2)],3)[2], "Reset messages: 2")
