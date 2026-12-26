"""Opt-in end-to-end GUI check. Use Xvfb or a local display."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


class TestDemo(unittest.TestCase):
    @unittest.skipUnless(
        os.getenv("OBSERVE_GUI_TEST"), "set OBSERVE_GUI_TEST=1 to test Tk"
    )
    def test_private_hand(self):
        with tempfile.TemporaryDirectory() as output:
            subprocess.run(
                [sys.executable, "-m", "hand_capture.demo", "--gui", "-o", output],
                check=True,
                timeout=90,
            )
            (folder,) = Path(output).iterdir()
            names = {p.name for p in folder.rglob("*") if p.is_file()}
            self.assertEqual(names, {"session.json", "gui_stats.json", "traffic.bin"})
            target = Path(output) / "offline"
            from hand_capture.storage import offline
            offline(["--export", str(folder), "-o", str(target)])
            info = json.loads((target / "session.json").read_text())
            stats = json.loads((folder / "gui_stats.json").read_text())
            self.assertEqual(info["tx"], 800)
            self.assertEqual(info["valid_replies"], 800)
            self.assertEqual(info["adc_rows"], 400)
            self.assertEqual(info["unparsed_tail_bytes"], 0)
            self.assertTrue(all(info["baseline"]["adc_count"]))
            self.assertGreater(stats["frames"], 0)
            self.assertEqual(stats["errors"], 0)
            self.assertFalse((folder / "report.pdf").exists())
