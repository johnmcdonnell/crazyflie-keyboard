import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
import json
import tempfile
import time
import subprocess

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from controller import Controls, OutputGate, ZERO, flight_status, Radio, StreamRecorder
import threading
from collections import deque


class ControlTests(unittest.TestCase):
    def test_stream_survives_abrupt_process_exit(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'stream.jsonl'
            code = """
from controller import StreamRecorder
from pathlib import Path
import sys, time
r = StreamRecorder(Path(sys.argv[1]), {'uri': 'test-only'})
r.append({'stream': 'motors', 'data': {'motor.m4': 10000}})
while r.saved < 1:
    time.sleep(.01)
print('persisted', flush=True)
time.sleep(60)
"""
            proc = subprocess.Popen([sys.executable, '-c', code, str(path)],
                                    cwd=Path(__file__).resolve().parents[1],
                                    stdout=subprocess.PIPE, text=True)
            try:
                import select
                self.assertTrue(select.select([proc.stdout], [], [], 5)[0])
                self.assertEqual(proc.stdout.readline().strip(), 'persisted')
            finally:
                proc.kill()
                proc.wait(timeout=3)
                proc.stdout.close()
            rows = [json.loads(line) for line in path.read_text().splitlines()]
            self.assertEqual(rows[-1]['data']['motor.m4'], 10000)

    def test_stream_close_drains_pending_samples(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'stream.jsonl'
            r = StreamRecorder(path, {'uri': 'test-only'})
            for i in range(100):
                r.append({'sequence': i})
            r.close()
            self.assertFalse(r.error)
            rows = [json.loads(line) for line in path.read_text().splitlines()][1:]
            self.assertEqual([v['sequence'] for v in rows], list(range(100)))

    def test_sent_commands_are_recorded_after_transport(self):
        cf = Mock()
        events = []
        gate = OutputGate(cf, lambda ts, data, stream: events.append((stream, data)))
        gate.tick(True, (0, 0, 0, 12000), 0, True)
        gate.tick(True, (0, 0, 0, 12000), 0, True)
        gate.stop()
        self.assertEqual(events, [('sent_setpoint', {'setpoint': ZERO}),
                                 ('sent_setpoint', {'setpoint': (0, 0, 0, 12000)}),
                                 ('sent_stop', {}), ('sent_setpoint', {'setpoint': ZERO})])

    def test_close_saves_after_slow_radio_shutdown(self):
        r = Radio.__new__(Radio)
        r.lock = threading.Lock()
        r.closed = threading.Event()
        r.thread = threading.Thread(target=lambda: (r.closed.wait(), time.sleep(3.1)))
        r.thread.start()
        with patch.object(r, 'save_recording') as save:
            r.close()
            self.assertFalse(r.thread.is_alive())
            save.assert_called_once_with()
        self.assertEqual(r.snapshot[0:2], (False, ZERO))

    def test_save_recording_preserves_samples_even_if_shutdown_stalls(self):
        r = Radio.__new__(Radio)
        r.uri = 'test-only'
        r.error = ''
        r.records = deque([{'data': {'motor.m4': 12000}}])
        r.thread = Mock()
        r.thread.is_alive.return_value = True
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'trace.json'
            r.save_recording(path)
            saved = json.loads(path.read_text())
        self.assertEqual(saved['samples'], list(r.records))
        self.assertFalse(saved['shutdown_complete'])

    def test_recording_copies_telemetry_and_requested_input_without_transport(self):
        r = Radio.__new__(Radio)
        r.lock = threading.Lock()
        r.snapshot = (True, (0, 0, 0, 20000), 1.0)
        r.records = deque(maxlen=2)
        data = {'motor.m4': 0}
        r.record(123, data, 'motors')
        data['motor.m4'] = 10000
        r.snapshot = (False, ZERO, 2.0)
        self.assertEqual(r.records[0]['data']['motor.m4'], 0)
        self.assertEqual(r.records[0]['requested_setpoint'], (0, 0, 0, 20000))
        self.assertTrue(r.records[0]['output_requested'])
        self.assertEqual(r.records[0]['drone_timestamp_ms'], 123)

    def test_disconnect_preserves_original_fault(self):
        r = Radio.__new__(Radio)
        r.closed = threading.Event()
        r.error = ''
        r.ready = True
        r.fail('DRONE LOCKED')
        r.fail('Radio disconnected')
        self.assertEqual(r.error, 'DRONE LOCKED')
        self.assertFalse(r.ready)

    def test_drone_lock_prevents_controls_and_transport(self):
        for info in [None, 0x44, 0x04, 0x8E, 0x2E]:
            allowed, reason = flight_status(info)
            self.assertFalse(allowed)
            self.assertTrue(reason)
            c = Controls()
            c.enable(set(), True, allowed)
            self.assertEqual(c.step({'space', 'up'}, True, allowed, .02), ZERO)
            cf = Mock()
            gate = OutputGate(cf)
            gate.tick(True, (0, 0, 0, 40000), 0, allowed)
            self.assertEqual(cf.mock_calls, [])
        self.assertTrue(flight_status(0x0E)[0])

    def flying(self):
        c = Controls()
        c.enable(set(), True, True)
        c.step({'space'}, True, True, .02)
        for _ in range(100):
            c.step({'space', 'up'}, True, True, .02)
        self.assertGreater(c.throttle, 0)
        return c

    def test_disabled_and_non_neutral_enable(self):
        c = Controls()
        for keys, focus, ready in [({'space'}, True, True), (set(), False, True), (set(), True, False)]:
            c.enable(keys, focus, ready)
            self.assertFalse(c.enabled)
            self.assertEqual(c.step({'space', 'up'}, focus, ready, .02), ZERO)

    def test_cuts_latch_and_zero_throttle(self):
        for keys, focus, ready, dt in [(set(), True, True, .02), ({'space'}, False, True, .02),
                                      ({'space'}, True, False, .02), ({'space'}, True, True, .21),
                                      ({'space', 'escape'}, True, True, .02)]:
            c = self.flying()
            self.assertEqual(c.step(keys, focus, ready, dt), ZERO)
            self.assertFalse(c.enabled)
            self.assertEqual(c.throttle, 0)
            self.assertEqual(c.step({'space', 'up'}, True, True, .02), ZERO)

    def test_cap_release_and_restart(self):
        c = self.flying()
        for _ in range(1000):
            target = c.step({'space', 'up', 'd', 'w', 'e'}, True, True, .02)
        self.assertEqual(c.throttle, 65)
        self.assertEqual(target, (8, 8, 60, int(.65 * 65535)))
        self.assertEqual(c.step({'space'}, True, True, .02), (0, 0, 0, target[3]))
        c.step(set(), True, True, .02)
        c.enable(set(), True, True)
        self.assertEqual(c.step({'space', 'up'}, True, True, .02), ZERO)

    def test_transport_never_arms_from_disabled_input(self):
        cf = Mock()
        gate = OutputGate(cf)
        gate.tick(False, (8, 8, 60, 40000), 0, True)
        self.assertEqual(cf.mock_calls, [])

    def test_transport_initial_zero_and_watchdog_latch(self):
        for age, healthy in [(.21, True), (.01, False)]:
            cf = Mock()
            gate = OutputGate(cf)
            gate.tick(True, (8, 8, 60, 40000), 0, True)
            cf.commander.send_setpoint.assert_called_once_with(*ZERO)
            cf.supervisor.send_arming_request.assert_not_called()
            gate.tick(True, (8, 8, 60, 40000), .01, True)
            cf.commander.send_setpoint.assert_called_with(8, 8, 60, 40000)
            gate.tick(True, (8, 8, 60, 40000), age, healthy)
            self.assertTrue(gate.fault)
            cf.commander.send_stop_setpoint.assert_called_once()
            cf.supervisor.send_arming_request.assert_not_called()
            cf.reset_mock()
            gate.tick(True, (8, 8, 60, 40000), 0, True)
            cf.commander.send_setpoint.assert_called_once_with(*ZERO)
            cf.supervisor.send_arming_request.assert_not_called()

    def test_transport_release(self):
        cf = Mock()
        gate = OutputGate(cf)
        gate.tick(True, ZERO, 0, True)
        gate.tick(False, ZERO, 0, True)
        self.assertFalse(gate.active)
        cf.commander.send_stop_setpoint.assert_called_once()
        cf.supervisor.send_arming_request.assert_not_called()
        cf.reset_mock()
        # Continue zero setpoints while firmware's flying hysteresis expires.
        for _ in range(150):
            gate.tick(False, ZERO, 0, True)
        self.assertEqual(cf.commander.send_setpoint.call_count, 150)
        for call in cf.commander.send_setpoint.call_args_list:
            self.assertEqual(call.args, ZERO)
        cf.supervisor.send_arming_request.assert_not_called()


if __name__ == '__main__':
    unittest.main()
