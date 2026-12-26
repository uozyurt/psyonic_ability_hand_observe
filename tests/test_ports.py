import sys
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from serial.tools import list_ports
from hand_capture.studio import port_access as ports


@patch.object(sys, "platform", "darwin")
class MacPorts(unittest.TestCase):
    def test_aliases_and_filter(self):
        devices = [SimpleNamespace(device='/dev/'+s, vid=None) for s in
                   ('cu.Bluetooth-Incoming-Port','cu.debug-console','tty.SLAB_USBtoUART','cu.SLAB_USBtoUART')]
        with patch.object(list_ports, 'comports', return_value=devices), patch.object(Path,'glob',return_value=[]):
            self.assertEqual(ports.choose_port(), '/dev/cu.SLAB_USBtoUART')
            self.assertEqual(ports.aliases(ports.choose_port()),('/dev/cu.SLAB_USBtoUART','/dev/tty.SLAB_USBtoUART'))
            devices.append(SimpleNamespace(device='/dev/cu.other',vid=4292))
            with self.assertRaises(SystemExit):
                ports.choose_port()
            self.assertEqual(ports.choose_port('/dev/tty.other'), '/dev/tty.other')
            devices.clear()
            with self.assertRaises(SystemExit):
                ports.choose_port()

    def test_busy_twin(self):
        with patch.object(Path,'exists',return_value=True), patch.object(ports.subprocess, 'run') as run:
            run.return_value.stdout = '4141414\n'
            with self.assertRaisesRegex(RuntimeError, '4141414'):
                ports.ensure_port_available('/dev/cu.usbserial001')
            self.assertIn('/dev/tty.usbserial001',run.call_args.args[0])

    def test_virtual_only(self):
        import subprocess
        script=Path(ports.__file__).parents[1]/'simulated_controller.py'
        for name in ('/dev/cu.usbserial001','/dev/tty.usbmodem1','/dev/ttyUSB0'):
            result=subprocess.run([sys.executable,str(script),name],capture_output=True,text=True)
            self.assertIn("hand_capture.demo",result.stderr)
