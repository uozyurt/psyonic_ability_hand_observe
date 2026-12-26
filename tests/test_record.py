"""End-to-end CLI checks against a private pseudo-terminal. No hand required."""

import csv
import gzip
import json
import os
import select
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

CLI = Path(__file__).resolve().parents[1] / "record.py"


def packet(body):
    raw = body + bytes([-sum(body) & 255])
    return b"~" + raw.replace(b"}", b"}]").replace(b"~", b"}^") + b"~"


class TestRecord(unittest.TestCase):
    def offline(self, run, baseline=False):
        expected = {"traffic.bin", "session.json"}
        if baseline:
            expected.add("baseline/traffic.bin")

        def snapshot():
            return {str(p.relative_to(run)): p.read_bytes() for p in run.rglob("*") if p.is_file()}

        original = snapshot()
        self.assertEqual(set(original), expected)
        output = run.parent.parent / "exported"
        subprocess.run([sys.executable, str(CLI), "--export", str(run), "-o", str(output)],
                       check=True, timeout=20)
        self.assertEqual(snapshot(), original)
        self.assertFalse(any(output.rglob("*.png")))
        self.assertFalse(any(output.rglob("*.pdf")))
        return output

    def test_traffic(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            master, slave = os.openpty()
            self.addCleanup(os.close, master)
            self.addCleanup(os.close, slave)
            port = os.ttyname(slave)
            tx = [
                packet(struct.pack("<BB6h", 80, code, 126, 125, 4, 5, 6, -10))
                for code in (16, 16, 33, 50, 64)
            ]
            rx = [
                packet(
                    bytes([code])
                    + struct.pack("<12h", *range(12))
                    + bytes(12 if code == 50 else 45)
                    + bytes([0x95])
                )
                for code in (16, 33, 50)
            ]
            script = root / "script with spaces.py"
            script.write_text(f"""
import os, serial, sys
assert sys.argv[1:] == ['--output', 'script arg']
with serial.Serial({port!r}, 115200, timeout=1) as s:
    tx={b"".join(tx)!r}
    rx={b"".join(rx)!r}
    assert s.write(data=tx[:4]) == 4
    assert s.write(bytearray(tx[4:])) == len(tx)-4
    os.write(0, rx)
    assert s.read(4) + s.read(len(rx)-4) == rx
sys.exit(7)
""")
            result = subprocess.run(
                [
                    sys.executable,
                    str(CLI),
                    "--port",
                    port,
                    "-o",
                    "logs",
                    script.name,
                    "--output",
                    "script arg",
                ],
                cwd=root,
                stdin=master,
                check=False,
                timeout=30,
            )
            self.assertEqual(result.returncode, 7)
            self.assertTrue(select.select([master], [], [], 1)[0])
            self.assertEqual(os.read(master, 4096), b"".join(tx))
            self.assertFalse(select.select([master], [], [], 0)[0])
            (run,) = (root / "logs").iterdir()
            run = self.offline(run)
            for name, expected in [("tx", tx), ("rx", rx)]:
                with (run / (name + ".csv")).open() as f:
                    self.assertEqual(
                        [row["wire_hex"] for row in csv.DictReader(f)],
                        [p.hex() for p in expected],
                    )
            with gzip.open(run / "telemetry.csv.gz", "rt") as f:
                rows = list(csv.DictReader(f))
            self.assertEqual([r["reply_mode"] for r in rows], ["0", "1", "2"])
            self.assertEqual(rows[0]["fsr_adc_29"], "0")
            self.assertEqual(rows[0]["shaft_velocity_deg_s_index"], "")
            self.assertEqual(rows[1]["current_a_index"], "")
            self.assertEqual(rows[2]["fsr_adc_0"], "")
            self.assertEqual(rows[2]["limit_index"], "1")
            self.assertEqual(rows[2]["bit_7"], "1")
            self.assertEqual(rows[2]["position_counts_thumb_rotation"], "10")
            info = json.loads((run / "session.json").read_text())
            self.assertEqual(
                info["commands"],
                {"position": 2, "velocity": 1, "current": 1, "duty": 1},
            )
            self.assertEqual(info["valid_replies"], 3)
            self.assertFalse((run / "report.pdf").exists())

    def test_without_serial(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "example.py").write_text('print("ordinary script")\n')
            output = subprocess.check_output(
                [
                    sys.executable,
                    str(CLI),
                    "--port",
                    str(root / "unused"),
                    "-o",
                    "logs",
                    "-m",
                    "example",
                ],
                cwd=root,
                timeout=10,
            )
            self.assertIn(b"ordinary script", output)
            (run,) = (root / "logs").iterdir()
            self.assertEqual((run / "traffic.bin").stat().st_size, 0)
            self.assertFalse((run / "report.pdf").exists())

    def test_baseline_releases_private_port_and_preserves_adc(self):
        import threading

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            master, slave = os.openpty()
            self.addCleanup(os.close, master)
            port = os.ttyname(slave)
            os.close(slave)
            stop = threading.Event()
            polls = []
            # Include zero, max, and bytes that require PPP escaping.
            adc = [0, 4095, 125, 126] + list(range(100, 126))
            packed = sum(n << (12 * j) for j, n in enumerate(adc)).to_bytes(
                45, "little"
            )

            def worker():
                while not stop.is_set():
                    if select.select([master], [], [], 0.02)[0]:
                        try:
                            data = os.read(master, 4096)
                        except OSError:  # PTY slave closed between phases
                            stop.wait(0.001)
                            continue
                        for j in range(0, len(data), 5):
                            code = data[j + 2]
                            polls.append(code)
                            os.write(
                                master,
                                packet(bytes([code]) + bytes(24) + packed + bytes([0])),
                            )

            thread = threading.Thread(target=worker)
            thread.start()
            try:
                (root / "idle.py").write_text(
                    f"import serial\nwith serial.Serial({port!r},exclusive=True) as s: pass\n"
                )
                subprocess.run(
                    [
                        sys.executable,
                        str(CLI),
                        "--port",
                        port,
                        "--baseline-baud",
                        "115200",
                        "-o",
                        "logs",
                        "idle.py",
                    ],
                    cwd=root,
                    timeout=15,
                    check=True,
                )
            finally:
                stop.set()
                thread.join()
            (run,) = (root / "logs").iterdir()
            run = self.offline(run, baseline=True)
            info = json.loads((run / "session.json").read_text())
            base = info["baseline"]
            self.assertEqual(set(polls), {160, 161})
            self.assertGreater(base["replies"], 50)
            self.assertEqual(base["end_ns"] - base["start_ns"], 1_000_000_000)
            self.assertGreaterEqual(info["start_ns"], base["end_ns"])
            self.assertEqual(base["adc_mean"], [None] + adc[1:])
            self.assertEqual(info["valid_replies"], 0)
            with gzip.open(run / "baseline" / "fsr_adc.csv.gz", "rt") as f:
                header, *rows = csv.reader(f)
            self.assertEqual(len(rows), base["replies"])
            self.assertEqual(len(header), 34)
            self.assertEqual(list(map(int, rows[0][4:])), adc)
            self.assertLess(int(rows[0][0]) - base["start_ns"], 100_000_000)
