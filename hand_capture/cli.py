#!/usr/bin/env python3
"""Record an unchanged Python experiment, optionally with a live Observe window."""

import argparse
import datetime as dt
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

from hand_capture.baseline import capture
from hand_capture.storage import finish, offline, save_session, summary

# isort: split
from hand_capture.studio.runtime_paths import endpoints
from hand_capture.studio.port_access import aliases, choose_port, usb_port

CAPTURE = Path(__file__).resolve().parent


def arguments(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False,
        epilog="Offline only: --export RUN -o NEW_DIRECTORY [--report]")
    parser.add_argument(
        "--gui",
        action="store_true",
        help="show passive Observe, wait for its first draw, then wait 1 s",
    )
    parser.add_argument(
        "--fps", type=int, default=30, metavar="1-60", choices=range(1, 61),
        help="maximum live display refresh rate (default 30), independent of capture",
    )
    parser.add_argument(
        "-o",
        "--output",
        "--output-dir",
        type=Path,
        default=Path.cwd() / "ability_hand_recordings",
        help="parent directory of timestamped runs",
    )
    parser.add_argument(
        "--port",
        help="only observe this port or its Studio endpoint, without redirecting the script",
    )
    parser.add_argument(
        "--no-baseline", action="store_true", help="skip pre-script UART sampling"
    )
    parser.add_argument(
        "--baseline-baud",
        type=int,
        help="explicitly enable one second of pre-script status polls on this port at BAUD",
    )
    parser.add_argument(
        "--no-health", action="store_true", help="skip separate Bluetooth readings"
    )
    parser.add_argument(
        "--model",
        choices=["right_small", "right_large", "left_small", "left_large"],
        default="right_small",
    )
    parser.add_argument(
        "-m",
        "--module",
        action="store_true",
        help="run a Python module in place of a .py file",
    )
    parser.add_argument("script")
    parser.add_argument("args", nargs=argparse.REMAINDER)
    return parser.parse_args(argv)


def serial_port(args):
    return choose_port(args.port or os.getenv("ABILITY_HAND_PORT"))


def open_window(folder, args):
    proc = subprocess.Popen(
        [
            sys.executable,
            str(CAPTURE / "window.py"),
            str(folder),
            args.script,
            args.model,
            str(args.fps),
        ],
        start_new_session=True,
    )
    deadline = time.monotonic() + 35
    try:
        while not (folder / "ready").exists():
            if proc.poll() is not None or time.monotonic() > deadline:
                raise SystemExit(
                    "Observe could not start. Experiment was not launched."
                )
            time.sleep(0.025)
        print("Observe ready. Starting in one second.", flush=True)
        if proc.poll() is not None:
            raise SystemExit("Observe closed before startup. Experiment cancelled.")
        return proc
    except BaseException:
        (folder / "finished").touch()
        raise


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["--export"]:
        return offline(argv)
    args = arguments(argv)
    port = serial_port(args)
    folder = args.output.expanduser().resolve() / (
        dt.datetime.now().strftime("%Y%m%d_%H%M%S_%f_") + Path(args.script).name
    )
    folder.mkdir(parents=True, mode=0o700)
    (folder / "traffic.bin").touch()
    print("Recording to", folder, flush=True)
    env = os.environ.copy()
    # Preserve the normal interpreter, working directory, SDK selection and script arguments.
    env["PYTHONPATH"] = os.pathsep.join(
        filter(None, [str(CAPTURE / "hook"), env.get("PYTHONPATH")])
    )
    env["AH_CAPTURE_RUN"] = str(folder)
    env["AH_CAPTURE_PORTS"] = os.pathsep.join([*aliases(port), str(endpoints(port)["control"])])
    command = [
        sys.executable,
        *(["-m"] if args.module else []),
        args.script,
        *args.args,
    ]
    info = {
        "script": args.script,
        "python": sys.executable,
        "cwd": os.getcwd(),
        "port": port,
        "model": args.model,
        "gui": args.gui,
        "fps_limit": args.fps if args.gui else None,
        "capture_start_ns": time.monotonic_ns(),
        "utc": dt.datetime.now(dt.timezone.utc).isoformat(),
    }
    window = health = None
    with (folder / "health.jsonl").open("w", buffering=1) as events:
        try:
            if sys.platform.startswith("linux") and not args.no_health and usb_port(port):
                from hand_capture.studio.hand_health import HealthClient

                health = HealthClient(
                    lambda e: print(json.dumps(e), file=events),
                    port=port,
                    model=args.model,
                )
                if health.config_path.is_file():
                    health.start()
                else:
                    health = None
            if args.gui:
                window = open_window(folder, args)
                info["gui_ready_ns"] = int((folder / "ready").read_text())
            info["baseline"] = capture(folder, port, args)
            if window and window.poll() is not None:
                raise SystemExit(
                    "Observe closed during baseline. Experiment cancelled."
                )
            info["start_ns"] = time.monotonic_ns()
            save_session(folder, info)
            child = subprocess.Popen(command, env=env)

            # Terminal Ctrl+C reaches both processes. Give the child time to run
            # its original handler and finally block before processing the log.
            def forward(sig, frame):
                if child.poll() is None:
                    if sig == signal.SIGINT:
                        try:
                            child.wait(0.25)
                            return
                        except subprocess.TimeoutExpired:
                            pass
                    child.send_signal(sig)

            saved = {sig: signal.signal(sig, forward) for sig in (signal.SIGINT, signal.SIGTERM)}
            try:
                while child.poll() is None:
                    time.sleep(0.025)
                info["returncode"] = child.returncode
            finally:
                for sig, handler in saved.items():
                    signal.signal(sig, handler)
        finally:
            info["end_ns"] = time.monotonic_ns()
            (folder / "finished").touch()
            if health:
                health.stop()
                health.thread.join(2)
            if window:
                try:
                    window.wait(4)
                except subprocess.TimeoutExpired:
                    window.terminate()
                    window.wait()
            finish(folder, info)
    stats = summary(folder)
    print(
        f"Recorded {stats['tx']:,} commands and {stats['valid_replies']:,} replies in {folder}",
        flush=True,
    )
    if (folder / "capture.error").exists() or any(
        stats.get(key)
        for key in (
            "unparsed_tail_bytes",
            "short_writes",
            "write_errors",
            "invalid_frames",
        )
    ):
        print(
            "Incomplete traffic log. Check capture.error and the raw log.",
            file=sys.stderr,
        )
    if not stats.get("tx") and not stats.get("rx"):
        print(
            "No framed traffic captured. Check the selected port and pySerial usage.",
            file=sys.stderr,
        )
    return info["returncode"] if info["returncode"] >= 0 else 128 - info["returncode"]


if __name__ == "__main__":
    sys.exit(main())
