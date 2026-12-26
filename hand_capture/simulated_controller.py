"""Demo traffic generator. Only runs on a virtual terminal created by the demo."""

import math
import re
import struct
import sys
import time

import serial


def packet(step):
    angles = [45 + 25 * math.sin(step * 0.03 + j) for j in range(6)]
    angles[5] *= -1
    counts = [round(a * 32767 / 150) for a in angles]
    body = struct.pack("<BB6h", 0x50, 0x10 if step % 2 == 0 else 0x12, *counts)
    data = body + bytes([-sum(body) & 255])
    return b"~" + data.replace(b"}", b"}]").replace(b"~", b"}^") + b"~"


if __name__ == "__main__":
    if len(sys.argv) != 2 or not re.fullmatch(r"/dev/(?:pts/[0-9]+|ttys[0-9]+)", sys.argv[1]):
        raise SystemExit("Run python -m hand_capture.demo instead.")
    with serial.Serial(sys.argv[1], 115200, timeout=1) as link:
        for step in range(800):
            link.write(packet(step))
            if link.read() != b"~" or not link.read_until(b"~").endswith(b"~"):
                raise RuntimeError("Missing virtual reply")
            time.sleep(0.01)
