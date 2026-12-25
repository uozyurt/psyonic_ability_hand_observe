"""Incremental decoder shared by the live window and offline export."""

import struct
from collections import Counter

from hand_capture.studio.framing import FrameDecoder
from hand_capture.studio.telemetry import CURRENT_COUNTS_PER_AMP, decode_frame

HEADER = struct.Struct("<QQQcI")
JOINTS = ("index", "middle", "ring", "pinky", "thumb_flex", "thumb_rotation")
NAMES = ("Index", "Middle", "Ring", "Pinky", "Thumb F", "Thumb R")
# Command units are the inverse of ah_wrapper/ah_api.py's encoder.
MODES = {
    1: ("position", "deg", 150 / 32767),
    2: ("velocity", "deg_s", 3000 / 32767),
    3: ("current", "a", 1 / CURRENT_COUNTS_PER_AMP),
    4: ("duty", "pct", 100 / 3546),
}


def command(frame):
    code = frame[1]
    mode = code >> 4
    if mode in MODES and len(frame) == 15 and code & 15 <= 2:
        name, unit, scale = MODES[mode]
        counts = struct.unpack_from("<6h", frame, 2)
        return name, unit, counts, [n * scale for n in counts]
    name = {
        0x7C: "exit",
        0x1D: "grip",
        0xDA: "read_register",
        0xDE: "write_register",
        0xA0: "poll",
        0xA1: "poll",
        0xA2: "poll",
    }.get(code, "other")
    return name, "", (), ()


def records(source):
    """Allow an observer to tail the same file without consuming SDK bytes."""
    while True:
        pos = source.tell()
        header = source.read(HEADER.size)
        if len(header) == HEADER.size:
            stream, start, end, kind, size = HEADER.unpack(header)
            data = source.read(size)
            if len(data) == size:
                yield stream, start, end, kind, data
                continue
        source.seek(pos)
        return


class Decoder:
    def __init__(self):
        self.streams = {}
        self.stats = Counter()

    def feed(self, source):
        for stream, start, end, kind, chunk in records(source):
            if kind == b"O":
                self.stats["opens"] += 1
                continue
            if kind in (b"E", b"S"):
                self.stats["write_errors" if kind == b"E" else "short_writes"] += 1
                continue
            key = (stream, kind)
            if key not in self.streams:
                self.streams[key] = FrameDecoder(), bytearray()
            decoder, wire = self.streams[key]
            for byte in chunk:
                if decoder.started and len(wire) < 1030:
                    wire.append(byte)
                frame = decoder.unstuff_byte(byte)
                if byte != 126:
                    continue
                packet = bytes(wire)
                wire[:] = b"~"
                if not frame:
                    continue
                if len(frame) < 3 or sum(frame) & 255:
                    self.stats["invalid_frames"] += 1
                    continue
                if kind == b"W":
                    yield "tx", stream, start, end, packet, frame, command(frame)
                else:
                    try:
                        sample = decode_frame(frame)
                    except ValueError:
                        sample = None  # Preserve other responses such as register data.
                        self.stats["other_rx"] += 1
                    yield "rx", stream, end, end, packet, frame, sample


class Speed:
    """Use a short encoder baseline only for position-only feedback (mode 0)."""

    def __init__(self):
        self.ref = self.last_tach = self.estimate = None

    def update(self, t, sample):
        if sample["shaft_velocity_deg_s"] is not None:
            self.last_tach = t
        if self.last_tach is not None and t - self.last_tach < 100_000_000:
            self.ref = self.estimate = None
        elif self.ref is None or t - self.ref[0] > 100_000_000:
            self.ref = t, sample["position_deg"]
            self.estimate = None
        elif t - self.ref[0] >= 20_000_000:
            dt = (t - self.ref[0]) / 1e9
            self.estimate = [
                (q - p) / dt for q, p in zip(sample["position_deg"], self.ref[1])
            ]
            self.ref = t, sample["position_deg"]
        return self.estimate
