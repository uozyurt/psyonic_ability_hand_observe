"""Read one idle second, release the input before running any user code."""

import json
import re
import select
import socket
import time
from contextlib import ExitStack
from pathlib import Path

from hand_capture.studio.framing import FrameDecoder
from hand_capture.studio.hand_health import association_path
from hand_capture.studio.port_access import ensure_port_available, usb_port
from hand_capture.studio.runtime_paths import read_info
from hand_capture.studio.telemetry import decode_frame

from .traffic import HEADER


def stuff(raw):
    return b"~" + raw.replace(b"}", b"}]").replace(b"~", b"}^") + b"~"


def hub_frames(endpoint, deadline):
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(1)
        sock.connect(endpoint)
        sock.sendall(b'{"op":"hello","role":"observe"}\n')
        buf = b""
        while time.monotonic_ns() < deadline:
            if not select.select([sock], [], [], 0.01)[0]:
                continue
            data = sock.recv(262144)
            if not data:
                raise ConnectionError("Studio disconnected during baseline")
            buf += data
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                item = json.loads(line)
                row = item["data"]
                if item["kind"] == "sample":
                    yield (
                        row["monotonic_ns"],
                        b"R",
                        stuff(bytes.fromhex(row["raw_frame_hex"])),
                    )


def idle_frames(link, deadline, *, alternate=True):
    decoder = FrameDecoder()
    index = 0
    due = time.monotonic_ns()
    while time.monotonic_ns() < deadline:
        now = time.monotonic_ns()
        if now >= due and now + 4_000_000 < deadline:
            # Status requests only. Modes 0 and 1 both carry all 30 ADCs.
            code = 0xA0 + (index % 2 if alternate else 0)
            packet = stuff(bytes([0x50, code, (-0x50 - code) & 255]))
            link.write(packet)
            yield now, b"W", packet
            index += 1
            due = max(now + 4_000_000, due + 5_000_000)
        for byte in link.read(link.in_waiting or 1):
            raw = decoder.unstuff_byte(byte)
            if raw:
                yield time.monotonic_ns(), b"R", stuff(raw)


def capture(folder, port, args):
    path = folder / "baseline"

    hub = read_info(port)
    source = None
    if not args.no_baseline:
        if hub:
            source = "studio"
        elif args.baseline_baud or (
            usb_port(port)
            and association_path(port, args.model).is_file()
        ):
            source = "idle"
    if not source:
        if args.gui:
            time.sleep(1)
        return {"source": None}
    path.mkdir()
    sums = [0] * 30
    counts = [0] * 30
    received = 0
    with ExitStack() as stack:
        f = stack.enter_context((path / "traffic.bin").open("wb", buffering=0))
        if not hub:
            import serial

            ensure_port_available(port)
            link = stack.enter_context(
                serial.Serial(
                    port,
                    args.baseline_baud or 460800,
                    timeout=0.001,
                    # The demo peer is scheduled by the OS on a private PTY.
                    # macOS CI can take longer than one hardware write deadline.
                    write_timeout=0.25 if re.fullmatch(r"/dev/(?:pts/[0-9]+|ttys[0-9]+)", str(port)) else 0.02,
                    exclusive=True,
                )
            )
        # Port discovery can take over 100 ms. Start the clock only after setup.
        start = time.monotonic_ns()
        end = start + 1_000_000_000
        if hub:
            rows = hub_frames(hub["socket"], end)
        else:
            # Match the compact controller's idle polls before it opens the port.
            compact = Path(args.script).name == "exp_velocity_control_gui.py"
            alternate = not compact or "--alternate-replies" in args.args
            rows = idle_frames(link, end, alternate=alternate)
        stack.callback(rows.close)
        for stamp, kind, wire in rows:
            if not start <= stamp < end:
                continue
            f.write(HEADER.pack(0, stamp, stamp, kind, len(wire)) + wire)
            if kind == b"R":
                raw = wire[1:-1].replace(b"}^", b"~").replace(b"}]", b"}")
                try:
                    frame = decode_frame(raw)
                except ValueError:
                    continue
                received += 1
                for j, v in enumerate(frame["fsr_adc"] or []):
                    if v:  # zero is an absent site in Studio; retain it in the log
                        sums[j] += v
                        counts[j] += 1
    result = {
        "source": source,
        "start_ns": start,
        "end_ns": end,
        "replies": received,
        "adc_mean": [s / n if n else None for s, n in zip(sums, counts)],
        "adc_count": counts,
    }
    tmp = folder / "baseline.tmp"
    tmp.write_text(json.dumps(result, indent=2))
    tmp.replace(folder / "baseline.json")
    print(
        f"Baseline • {received} replies • {sum(bool(n) for n in counts)}/30 ADC channels",
        flush=True,
    )
    return result
