"""Run the actual recorder on a private POSIX pseudo-terminal, without a hand."""

import argparse
import math
import os
import select
import struct
import threading
from pathlib import Path

from .baseline import stuff
from .cli import main as record
from .studio.framing import FrameDecoder


def reply(request, step):
    code = request[1]
    idle = code in (0xA0, 0xA1)
    mode = code & 15
    target = [0] * 6 if idle else struct.unpack_from("<6h", request, 2)
    phase = step * 0.03
    pairs = []
    for j, goal in enumerate(target):
        lag = 0 if idle else round(520 * math.cos(phase + j))
        current = 0 if idle else round(38 * math.cos(phase + j - 0.25))
        pairs.extend([goal - lag, current if mode != 1 else 0])
    body = struct.pack("<B12h", code, *pairs)
    if mode == 2:
        body += struct.pack(
            "<6h", *(round(1350 * math.cos(phase + j)) for j in range(6))
        )
    else:
        adc = [180 + 7 * j for j in range(30)]
        if not idle:
            for j in range(30):
                adc[j] += round(2400 * max(0, math.sin(phase + j / 3)) ** 4)
        body += sum(v << (12 * j) for j, v in enumerate(adc)).to_bytes(45, "little")
    body += bytes([0 if idle else 1 << ((step // 100) % 6)])
    return stuff(body + bytes([-sum(body) & 255]))


def emulate(master, stop):
    decoder = FrameDecoder()
    step = 0
    while not stop.is_set():
        if not select.select([master], [], [], 0.05)[0]:
            continue
        for byte in os.read(master, 4096):
            request = decoder.unstuff_byte(byte)
            if request and not sum(request) & 255:
                os.write(master, reply(request, step))
                if len(request) == 15:
                    step += 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gui", action="store_true")
    parser.add_argument("-o", "--output", default="ability_hand_recordings")
    args = parser.parse_args()
    master, slave = os.openpty()
    port = os.ttyname(slave)
    stop = threading.Event()
    thread = threading.Thread(target=emulate, args=(master, stop), daemon=True)
    thread.start()
    try:
        script = Path(__file__).with_name("simulated_controller.py")
        return record(
            [
                *(["--gui"] if args.gui else []),
                "-o",
                args.output,
                "--port",
                port,
                "--baseline-baud",
                "115200",
                "--no-health",
                str(script),
                port,
            ]
        )
    finally:
        stop.set()
        thread.join()
        os.close(slave)
        os.close(master)


if __name__ == "__main__":
    raise SystemExit(main())
