import sys
import time
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from controller import Controls, ZERO, reset_action, restart_link

class ResetTests(unittest.TestCase):
    def setUp(self):
        self.r = Mock(monitor=False, ready=True, error='', grounded=True, motors=ZERO,
                      attitude=(1, 0), telemetry_at=time.monotonic(), motors_at=time.monotonic())
        self.r.healthy.return_value = True
        self.r.thread.is_alive.return_value = False

    def test_interlocks(self):
        self.assertEqual(reset_action(self.r, Controls()), 'Reset drone')
        self.assertIsNone(reset_action(self.r, Controls(enabled=True)))
        for name, value in [('grounded', False), ('monitor', True), ('motors', (0,1,0,0)),
                            ('motors_at', 0), ('telemetry_at', 0), ('attitude', (0, 90))]:
            with patch.object(self.r, name, value):
                self.assertIsNone(reset_action(self.r, Controls()), name)

    @patch('cflib.utils.power_switch.PowerSwitch')
    def test_disconnect_or_changed_conditions(self, switch):
        self.r.error = 'Lost'
        self.assertEqual(reset_action(self.r, Controls()), 'Reconnect')
        restart_link(self.r, 'Reconnect', threading.Event())
        restart_link(self.r, 'Reset drone', threading.Event())
        switch.assert_not_called()

    @patch('cflib.utils.power_switch.PowerSwitch')
    def test_reset(self, switch):
        switch.return_value.reboot_to_fw.side_effect = lambda: self.r.close.assert_called_once()
        cancelled = Mock()
        cancelled.is_set.return_value = False
        restart_link(self.r, 'Reset drone', cancelled)
        switch.return_value.reboot_to_fw.assert_called_once()
        switch.return_value.close.assert_called_once()

    @patch('cflib.utils.power_switch.PowerSwitch')
    def test_busy(self, switch):
        self.r.thread.is_alive.return_value = True
        with self.assertRaises(RuntimeError):
            restart_link(self.r, 'Reset drone', threading.Event())
        switch.assert_not_called()
