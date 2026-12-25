"""Child-only pySerial tap. Never open, close, poll or configure a serial port."""

import os
import sys


def install():
    import struct
    import time

    import serial

    directory = os.environ["AH_CAPTURE_RUN"]
    try:
        from _ah_capture import append
    except ImportError:
        append = None
    ports = os.environ["AH_CAPTURE_PORTS"].split(os.pathsep)
    header = struct.Struct("<QQQcI")  # stream, start, end, kind, payload length
    original_open = serial.Serial.open
    original_read = serial.Serial.read
    original_write = serial.Serial.write
    fd = None
    failed = False

    def record(stream, kind, data, start=0):
        nonlocal fd, failed
        if failed:
            return
        try:
            if fd is None:
                fd = os.open(directory + "/traffic.bin", os.O_APPEND | os.O_WRONLY)
                if append:
                    with open(directory + "/native", "a"):
                        pass
            if append:
                append(fd, stream, start, kind, data)
                return
            end = time.monotonic_ns()
            entry = header.pack(stream, start or end, end, kind, len(data)) + data
            # One append per nonempty operation. No parsing, flush or GUI IPC here.
            if os.write(fd, entry) != len(entry):
                raise OSError("short append")
        except (OSError, ValueError, struct.error, OverflowError) as exc:
            failed = True
            print("Ability Hand capture error:", exc, file=sys.stderr, flush=True)
            try:
                with open(directory + "/capture.error", "a") as f:
                    print(repr(exc), file=f)
            except OSError:
                pass

    def opened(device, *args, **kwargs):
        result = original_open(device, *args, **kwargs)
        device._ah_stream = None
        if os.path.realpath(device.port) in (os.path.realpath(p) for p in ports):
            device._ah_stream = time.monotonic_ns()
            record(device._ah_stream, b"O", os.fsencode(device.port))
        return result

    def read(device, *args, **kwargs):
        data = original_read(device, *args, **kwargs)
        if data and getattr(device, "_ah_stream", None):
            record(device._ah_stream, b"R", data)
        return data

    def write(device, data, *args, **kwargs):
        stream = getattr(device, "_ah_stream", None)
        if stream is None:
            return original_write(device, data, *args, **kwargs)
        start = time.monotonic_ns()
        try:
            count = original_write(device, data, *args, **kwargs)
        except BaseException as exc:
            record(stream, b"E", repr(exc).encode(), start)
            raise
        # Only inspect buffers after the driver has accepted them. Do not
        # iterate a one-shot input a second time or alter the return value.
        if not isinstance(data, (bytes, bytearray, memoryview, list, tuple)):
            record(stream, b"S", b"unsupported write buffer", start)
            return count
        payload = data if isinstance(data, bytes) else bytes(data)
        if count:
            record(stream, b"W", payload[:count], start)
        if count != len(payload):
            record(stream, b"S", str((count, len(payload))).encode(), start)
        return count

    serial.Serial.open = opened
    serial.Serial.read = read
    serial.Serial.write = write


# The shared hub is a separate Python process. Only tap the experiment end
# of the PTY, never record the hub's own polls or duplicate forwarded traffic.
if os.getenv("AH_CAPTURE_RUN") and not os.path.realpath(sys.argv[0]).endswith("/hand_studio/serial_hub.py"):
    install()
