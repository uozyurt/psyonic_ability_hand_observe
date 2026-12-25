"""Detect an existing UART reader before opening the device (Linux)."""

import os
from pathlib import Path
import subprocess
import sys


def other_port_users(port):
    if not sys.platform.startswith("linux") or not Path(port).exists():
        return []
    try:
        result = subprocess.run(
            ["fuser", str(port)], capture_output=True, text=True, timeout=2
        )
    except (OSError, subprocess.SubprocessError):
        return []
    return sorted(
        {
            int(pid)
            for pid in result.stdout.split()
            if pid.isdecimal() and int(pid) != os.getpid()
        }
    )


def ensure_port_available(port):
    users = other_port_users(port)
    if users:
        raise RuntimeError(
            f"{port} is already open in process {', '.join(map(str, users))}. Close the other hand demo/controller before connecting; simultaneous readers corrupt telemetry."
        )
