"""POSIX serial discovery and ownership checks shared by recorder and baseline."""
import os
from pathlib import Path
import subprocess
import sys


def aliases(port):
    """macOS exposes two names for one USB endpoint. Never open both."""
    name = os.path.realpath(os.path.expanduser(port))
    prefix, dot, suffix = name.partition(".")
    if sys.platform == "darwin" and dot and prefix in ("/dev/cu", "/dev/tty"):
        other = "/dev/tty" if prefix == "/dev/cu" else "/dev/cu"
        return name, other + dot + suffix
    return (name,)


def usb_port(port):
    if sys.platform == "darwin":
        return str(port).startswith(("/dev/cu.", "/dev/tty.")) and "bluetooth" not in str(port).lower()
    return str(port).startswith(("/dev/ttyUSB", "/dev/ttyACM"))


def discover():
    if sys.platform != "darwin":
        return sorted(str(p) for glob in ("ttyUSB*", "ttyACM*") for p in Path("/dev").glob(glob))
    from serial.tools.list_ports import comports
    names = {p.device for p in comports() if usb_port(p.device) and
             (p.vid is not None or "usb" in p.device.lower() or "slab_" in p.device.lower())}
    # Some drivers omit USB metadata. Prefer the callout device over its dial-in twin.
    names.update(str(p) for p in Path("/dev").glob("cu.*")
                 if "usb" in p.name.lower() or "slab_" in p.name.lower())
    return sorted(p for p in names if p.startswith("/dev/cu.") or aliases(p)[1] not in names)


def choose_port(override=None):
    if override:
        return aliases(override)[0]
    devices = discover()
    if len(devices) > 1:
        raise SystemExit("Multiple serial devices found. Select the hand with --port before the script name.")
    if devices:
        return devices[0]
    if sys.platform == "darwin":
        raise SystemExit("No USB serial hand found. Use python -m serial.tools.list_ports and pass --port.")
    return "/dev/ttyUSB0"


def other_port_users(port):
    if not Path(port).exists():
        return []
    if sys.platform == "darwin":
        cmd = ["/usr/sbin/lsof", "-nP", "-t", *(p for p in aliases(port) if Path(p).exists())]
    elif sys.platform.startswith("linux"):
        cmd = ["fuser", str(port)]
    else:
        return []
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=2)
    except (OSError, subprocess.SubprocessError):
        return []
    return sorted({int(pid) for pid in result.stdout.split()
                   if pid.isdecimal() and int(pid) != os.getpid()})


def ensure_port_available(port):
    users = other_port_users(port)
    if users:
        raise RuntimeError(
            f"{port} is already open in process {', '.join(map(str, users))}. Close the other hand demo/controller before connecting; simultaneous readers corrupt telemetry."
        )
