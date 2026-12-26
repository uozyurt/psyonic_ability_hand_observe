"""Full-rate export. Rendering starts only after the experiment has exited."""

import csv
import gzip
import json
from array import array
from collections import Counter, defaultdict
from contextlib import ExitStack

from hand_capture.studio.telemetry import (
    CURRENT_COUNTS_PER_AMP,
    GEAR_RATIOS,
    MOTOR_NM_PER_AMP,
)

from .traffic import JOINTS, MODES, NAMES, Decoder, Speed

AXES = (
    "position_deg",
    "current_a",
    "shaft_velocity_deg_s",
    "motor_torque_estimate_nm",
    "rotor_velocity_rad_s",
    "position_counts",
    "current_counts",
    "rotor_velocity_counts",
)
SITES = ("fsr_adc", "force_estimate_n", "fsr_present")
UNITS = [mode[1] for mode in MODES.values()]
EMPTY = [None] * 6


def export(folder, info, *, output, render=False, health_path=None):
    decoder = Decoder()
    codes = Counter()
    speeds = defaultdict(Speed)
    tx_seq = {}
    estimates = 0
    sent, measured = array("d"), array("d")
    health_path = health_path or folder / "health.jsonl"
    health = []
    if health_path.exists():
        health = [json.loads(s) for s in health_path.read_text().splitlines() if s]
    # The shared BLE service may deliver its cached snapshot at connection.
    # Keep that raw event but don't count it as a new observation.
    health = [
        r
        for r in health
        if r.get("available")
        and info["capture_start_ns"] <= r["timestamp_monotonic_ns"] <= info["end_ns"]
    ]
    index = -1
    t0 = None
    flags = Counter()
    with ExitStack() as stack:

        def table(file, header):
            path = output / file
            f = (
                stack.enter_context(gzip.open(path, "wt", newline="", compresslevel=2))
                if file.endswith(".gz")
                else stack.enter_context(path.open("w", newline=""))
            )
            writer = csv.writer(f)
            writer.writerow(header)
            return writer.writerow

        common = ["monotonic_ns", "elapsed_s", "stream"]
        packet_fields = common + ["sequence", "wire_hex", "raw_frame_hex", "header"]
        tx = table(
            "tx.csv",
            packet_fields
            + ["return_ns", "command", "unit"]
            + ["counts_" + j for j in JOINTS]
            + [f"sent_{u}_{j}" for u in UNITS for j in JOINTS],
        )
        rx = table("rx.csv", packet_fields)
        telemetry = table(
            "telemetry.csv.gz",
            common
            + [
                "rx_sequence",
                "latest_tx_sequence",
                "header",
                "reply_mode",
                "status_byte",
                *["limit_" + j for j in JOINTS],
                "bit_6",
                "bit_7",
                *[
                    k + "_" + j
                    for k in (*AXES, "encoder_velocity_estimate_deg_s", "driver_temp_c")
                    for j in JOINTS
                ],
                "health_age_s",
                "battery_voltage_v",
                "battery_percent",
                *[f"{k}_{j}" for k in SITES for j in range(30)],
            ],
        )
        adc = table(
            "fsr_adc.csv.gz",
            common
            + [
                "rx_sequence",
                *[f"{j}_adc_{n}" for j in (*JOINTS[:4], "thumb") for n in range(6)],
            ],
        )
        source = stack.enter_context((folder / "traffic.bin").open("rb"))
        streams = stack.enter_context((output / "io.csv").open("w", newline=""))
        io = csv.writer(streams)
        io.writerow(["stream", "start_ns", "return_ns", "operation", "data_hex"])
        from .traffic import records

        for stream, start, end, kind, chunk in records(source):
            io.writerow([stream, start, end, kind.decode(), chunk.hex()])
        info["unparsed_tail_bytes"] = (
            folder / "traffic.bin"
        ).stat().st_size - source.tell()
        source.seek(0)
        for kind, stream, stamp, end, packet, raw, obj in decoder.feed(source):
            if t0 is None:
                t0 = stamp
            t = (stamp - t0) * 1e-9
            key = [stamp, t, stream]
            decoder.stats[kind] += 1
            seq = decoder.stats[kind]
            if kind == "tx":
                name, unit, counts, vals = obj
                codes[name] += 1
                tx_seq[stream] = seq
                tx(
                    key
                    + [
                        seq,
                        packet.hex(),
                        raw.hex(),
                        hex(raw[1]),
                        end,
                        name,
                        unit,
                        *(counts or EMPTY),
                        *[v for u in UNITS for v in (vals if u == unit else EMPTY)],
                    ]
                )
                sent.extend([t, raw[1], *(vals or [float("nan")] * 6)])
                continue
            rx(key + [seq, packet.hex(), raw.hex(), hex(raw[0])])
            if obj is None:
                continue
            if obj["fsr_adc"] is not None:
                adc(key + [seq, *obj["fsr_adc"]])
                decoder.stats["adc_rows"] += 1
            flags[hex(obj["status_byte"])] += 1
            while (
                index + 1 < len(health)
                and health[index + 1]["timestamp_monotonic_ns"] <= stamp
            ):
                index += 1
            h = health[index] if index >= 0 else {}
            age = (stamp - h["timestamp_monotonic_ns"]) * 1e-9 if h else None
            if age is not None and age > 15:
                h = {}
            estimate = speeds[stream].update(stamp, obj)
            estimates += estimate is not None
            telemetry(
                key
                + [
                    seq,
                    tx_seq.get(stream),
                    hex(raw[0]),
                    obj["reply_mode"],
                    obj["status_byte"],
                    *[(obj["status_byte"] >> bit) & 1 for bit in range(8)],
                    *[v for k in AXES for v in (obj[k] or EMPTY)],
                    *(estimate or EMPTY),
                    *(h.get("temperatures_c") or EMPTY),
                    age,
                    h.get("battery_voltage_v"),
                    h.get("battery_percent"),
                    *[v for k in SITES for v in (obj[k] or [None] * 30)],
                ]
            )
            measured.extend(
                [
                    t,
                    obj["status_byte"],
                    *obj["position_deg"],
                    *(obj["shaft_velocity_deg_s"] or estimate or [float("nan")] * 6),
                    *(obj["current_a"] or [float("nan")] * 6),
                ]
            )
        info.update(decoder.stats)
    info.update(
        joints=JOINTS,
        first_packet_ns=t0,
        commands=codes,
        status_histogram=flags,
        valid_replies=sum(flags.values()),
        temperature_samples=sum(bool(h.get("temperatures_c")) for h in health),
        encoder_speed_rows=estimates,
        counts_per_amp=CURRENT_COUNTS_PER_AMP,
        gear_ratios=GEAR_RATIOS,
        motor_nm_per_amp=MOTOR_NM_PER_AMP,
    )
    (output / "session.json").write_text(json.dumps(info, indent=2) + "\n")
    if render and (sent or measured):
        plots(output, info, sent, measured, health)


def plots(folder, info, tx, rx, health):
    import matplotlib
    import numpy as np

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.backends.backend_pdf import PdfPages

    tx = np.frombuffer(tx).reshape(-1, 8)
    rx = np.frombuffer(rx).reshape(-1, 20)
    colors = ["#007976", "#2364ad", "#aa5014", "#7845a4", "#b23865", "#497329"]
    plt.rcParams.update(
        {
            "axes.spines.top": False,
            "axes.spines.right": False,
            "axes.spines.left": False,
            "axes.edgecolor": "#c7d4da",
            "text.color": "#132c3b",
            "axes.titlelocation": "left",
            "axes.titleweight": "bold",
            "xtick.color": "#415968",
            "ytick.color": "#415968",
            "font.size": 9,
            "axes.grid": True,
            "grid.color": "#deeaed",
            "axes.axisbelow": True,
        }
    )

    def grid(rows, cols, title, caption):
        fig, axes = plt.subplots(
            rows,
            cols,
            figsize=(16, max(6, rows * 2.0 + 1.5)),
            sharex=True,
            squeeze=False,
        )
        fig.subplots_adjust(
            left=0.065, right=0.98, top=0.85, bottom=0.09, hspace=0.4, wspace=0.25
        )
        fig.text(0.045, 0.94, title, fontsize=19, weight="bold")
        fig.text(0.045, 0.89, caption, fontsize=11, color="#415968")
        fig.supxlabel("Seconds since first packet", fontsize=10)
        return fig, axes

    def save(name):
        for ax in fig.axes:
            if ax.axison and ax.has_data():
                ax.axhline(0, lw=1.05, color="#506577", zorder=1.8)
        pdf.savefig(fig)
        plt.close(fig)

    def trace(ax, mode, j, factor=1):
        mask = ((tx[:, 1].astype(int) >> 4) == mode) & np.isfinite(tx[:, 2 + j])
        if mask.any():
            ax.step(
                tx[:, 0],
                np.where(mask, tx[:, j + 2] * factor, np.nan),
                where="post",
                color="#162f43",
                lw=1,
                ls="--",
                marker=".",
                ms=1.5,
                rasterized=True,
            )

    with PdfPages(folder / "report.pdf") as pdf:
        if len(tx):
            modes = [k for k, (name, _, _) in MODES.items() if name in info["commands"]]
            fig, axes = grid(
                len(modes) + 1,
                1,
                "Sent commands   /   " + info["script"],
                f"{len(tx):,} transmitted frames   ·   Each mark in the first row represents a frame, including repeats and probes.",
            )
            ax = axes[0, 0]
            codes = sorted(set(tx[:, 1].astype(int)))
            ax.scatter(
                tx[:, 0],
                np.searchsorted(codes, tx[:, 1]),
                s=6,
                color="#167f80",
                rasterized=True,
            )
            ax.set_yticks(range(len(codes)), [hex(k) for k in codes])
            ax.set_title("Command byte")
            for row, k in enumerate(modes, 1):
                ax = axes[row, 0]
                sel = (tx[:, 1].astype(int) >> 4) == k
                for j in range(6):
                    ax.step(
                        tx[:, 0],
                        np.where(sel, tx[:, 2 + j], np.nan),
                        where="post",
                        lw=1.2,
                        color=colors[j],
                        marker=".",
                        ms=2,
                        label=NAMES[j],
                        rasterized=True,
                    )
                ax.set_title(
                    {
                        1: "Position (°)",
                        2: "Velocity (°/s)",
                        3: "Current (A)",
                        4: "Duty (%)",
                    }[k]
                )
                ax.legend(ncol=6, loc="upper right", fontsize=8)
            save("commands")
        if len(rx):
            fig, axes = grid(
                6,
                4,
                "Ability Hand   /   " + info["script"],
                f"{len(rx):,} replies   ·   Colored lines show feedback. Dashed lines show sent commands.   "
                + (
                    "Speed includes 20 ms encoder estimates."
                    if info["encoder_speed_rows"]
                    else "Speed uses tachometer feedback when present."
                ),
            )
            for j in range(6):
                for k, title in enumerate(
                    ("Position °", "Speed °/s", "Current mA", "Est. motor torque mN·m")
                ):
                    ax = axes[j, k]
                    if j == 0:
                        ax.set_title(title)
                    if k == 0:
                        ax.set_ylabel(NAMES[j], color=colors[j], weight="bold")
                    f = [1, 1, 1000, 1000 * MOTOR_NM_PER_AMP][k]
                    y = rx[:, 2 + min(k, 2) * 6 + j] * f
                    ok = np.isfinite(y)
                    if ok.any():
                        ax.plot(
                            rx[ok, 0], y[ok], color=colors[j], lw=0.95, rasterized=True
                        )
                    else:
                        ax.text(
                            0.5,
                            0.5,
                            "No measurement",
                            ha="center",
                            transform=ax.transAxes,
                        )
                    trace(ax, min(k + 1, 3), j, f)
            save("telemetry")
            fig, axes = grid(
                3,
                1,
                "Motor flags and driver temperatures",
                "Status bits 0–5 follow joint order. Temperatures and battery use separate Bluetooth samples.",
            )
            flags = rx[:, 1].astype(int)
            for j in range(6):
                active = (flags & (1 << j)) != 0
                axes[0, 0].scatter(
                    rx[:, 0],
                    np.full(len(rx), 5 - j),
                    s=8,
                    color="#ceeaeb",
                    marker="s",
                    rasterized=True,
                )
                # Draw flags last so brief bursts are visible even in a dense run.
                axes[0, 0].scatter(
                    rx[active, 0],
                    np.full(active.sum(), 5 - j),
                    s=22,
                    color="#c43935",
                    marker="s",
                    rasterized=True,
                )
            axes[0, 0].set_yticks(range(6), NAMES[::-1])
            axes[0, 0].set_title("Motor limit active in red")
            for row, (key, label) in enumerate(
                [
                    ("temperatures_c", "Temperature °C"),
                    ("battery_voltage_v", "Battery V"),
                ],
                1,
            ):
                ax = axes[row, 0]
                ax.set_title(label)
                valid = [e for e in health if e.get(key) is not None]
                if not valid:
                    ax.text(
                        0.5,
                        0.5,
                        "No Bluetooth measurement",
                        ha="center",
                        transform=ax.transAxes,
                    )
                else:
                    t = [
                        (e["timestamp_monotonic_ns"] - info["first_packet_ns"]) * 1e-9
                        for e in valid
                    ]
                    values = [e[key] for e in valid]
                    if row == 1:
                        for j in range(6):
                            ax.plot(
                                t,
                                [v[j] for v in values],
                                ".-",
                                color=colors[j],
                                label=NAMES[j],
                            )
                        ax.margins(y=0.25)
                        ax.legend(ncol=6, loc="upper right", fontsize=8)
                    else:
                        ax.plot(t, values, ".-", color=colors[0])
                        ax.ticklabel_format(useOffset=False, axis="y")
            save("health")
