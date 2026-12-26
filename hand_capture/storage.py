"""Minimal recording metadata and explicit offline decoding. No serial access."""
import argparse
import json
from pathlib import Path

from .export import CURRENT_COUNTS_PER_AMP, GEAR_RATIOS, MOTOR_NM_PER_AMP, export
from .traffic import Decoder


def save_session(folder, info):
    # The baseline mean is needed only by the live GUI. Its inputs are in the log.
    base = info.get("baseline", {})
    meta = dict(info, baseline={k: base[k] for k in ("source", "start_ns", "end_ns") if k in base},
                counts_per_amp=CURRENT_COUNTS_PER_AMP, gear_ratios=GEAR_RATIOS,
                motor_nm_per_amp=MOTOR_NM_PER_AMP)
    tmp = folder / "session.tmp"
    tmp.write_text(json.dumps(meta, indent=2) + "\n")
    tmp.replace(folder / "session.json")


def finish(folder, info):
    info["capture_backend"] = "C++" if (folder / "native").exists() else "Python"
    save_session(folder, info)
    for marker in ("native", "ready", "finished", "baseline.json"):
        (folder / marker).unlink(missing_ok=True)
    health = folder / "health.jsonl"
    if health.stat().st_size == 0:
        health.unlink()


def summary(folder):
    # Keep integrity warnings and console counts without producing export files.
    decoder = Decoder()
    with (folder / "traffic.bin").open("rb") as stream:
        for kind, *_, value in decoder.feed(stream):
            decoder.stats[kind] += 1
            if kind == "rx" and value:
                decoder.stats["valid_replies"] += 1
        decoder.stats["unparsed_tail_bytes"] = (folder / "traffic.bin").stat().st_size - stream.tell()
    return decoder.stats


def baseline_summary(folder):
    sums, counts = [0] * 30, [0] * 30
    replies = 0
    with (folder / "traffic.bin").open("rb") as source:
        for kind, *_, frame in Decoder().feed(source):
            if kind == "rx" and frame:
                replies += 1
                for j, v in enumerate(frame["fsr_adc"] or []):
                    if v:
                        counts[j] += 1
                        sums[j] += v
    return dict(replies=replies, adc_count=counts,
                adc_mean=[s / n if n else None for s, n in zip(sums, counts)])


def offline(argv):
    parser = argparse.ArgumentParser(description="Decode a saved Observe run without a controller or device.")
    parser.add_argument("--export", type=Path, required=True, metavar="RUN")
    parser.add_argument("-o", "--output", type=Path, required=True, metavar="NEW_DIRECTORY")
    parser.add_argument("--report", action="store_true", help="also generate a PDF report")
    args = parser.parse_args(argv)
    root = args.export.expanduser().resolve()
    out = args.output.expanduser().resolve()
    if not (root / "traffic.bin").is_file() or not (root / "session.json").is_file():
        parser.error("select a recorded run containing session.json and traffic.bin")
    if out.exists() or out.is_relative_to(root):
        parser.error("choose a new directory outside the recording")
    info = json.loads((root / "session.json").read_text())
    if "end_ns" not in info:
        parser.error("the session has not finished")
    base = info.get("baseline", {})
    if base.get("source"):
        base.update(baseline_summary(root / "baseline"))
    out.mkdir(mode=0o700, parents=True)
    export(root, info, output=out, render=args.report)
    if base.get("source"):
        (out / "baseline").mkdir()
        export(root / "baseline", dict(script="Baseline", capture_start_ns=info["capture_start_ns"], **base),
               output=out / "baseline", health_path=root / "health.jsonl")
    print(f"Decoded telemetry in {out}")
    return 0
