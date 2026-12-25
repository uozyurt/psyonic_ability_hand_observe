"""Stable, user-private local endpoints for one shared UART service per device."""

import hashlib
import json
import os
from pathlib import Path


def runtime_dir():
    root = (
        Path(os.environ.get("XDG_RUNTIME_DIR", f"/tmp/ability-hand-{os.getuid()}"))
        / "ability-hand-studio"
    )
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    root.chmod(0o700)
    return root


def endpoints(port):
    key = hashlib.sha256(os.path.realpath(port).encode()).hexdigest()[:12]
    root = runtime_dir()
    return dict(
        socket=root / f"{key}.sock",
        info=root / f"{key}.json",
        lock=root / f"{key}.lock",
        control=root / f"{key}-control",
    )


def read_info(port):
    try:
        data = json.loads(endpoints(port)["info"].read_text())
        os.kill(data["pid"], 0)
        if not Path(data["socket"]).exists():
            return None
        return data
    except (OSError, ValueError, KeyError):
        return None
