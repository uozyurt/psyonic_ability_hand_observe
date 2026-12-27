"""Read-only Observe layout. The only inputs are the growing capture files."""

import json
import os
import queue
import sys
import threading
import time
import traceback
from bisect import bisect_left, bisect_right
from collections import Counter, deque
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from hand_capture.traffic import NAMES, Decoder, Speed

# isort: split
from hand_capture.studio.tk_runtime import prefer_system_tk

prefer_system_tk()
import tkinter as tk
from tkinter import font, ttk

import numpy as np
from hand_capture.studio.force_view import ForceView
from hand_capture.studio.pose_view import PoseView
from hand_capture.studio.sensor_map import physical_values

from hand_capture.scope import COLORS, Scope, WINDOW

BG, PANEL, LINE = "#0b1220", "#121e30", "#22354c"
TEXT, MUTED, TEAL, WARN = "#e6eef9", "#adc2d8", "#64e3c7", "#ffb36b"


def signed_levels(adc, means, gain=1):
    """Signed display fractions, relative to each site's remaining 12-bit range."""
    if adc is None or means is None:
        return None
    return [
        None if not v or m is None or not 0 <= m < 4095
        else min(1.0, max(-1.0, gain * (v - m) / (4095 - m)))
        for v, m in zip(adc, means, strict=True)
    ]


def arrow_levels(adc, means, gain=1):
    levels = signed_levels(adc, means, gain)
    return None if levels is None else [None if x is None else max(0, x) for x in levels]


def status_fields(mask):
    """Extended API torque-limit bitmap, ICD section 3.4.7, table 12."""
    for bit, name in enumerate(NAMES):
        value = None if mask is None else (mask >> bit) & 1
        state = "—" if value is None else "Limited" if value else "Clear"
        yield bit, name, value, state


def possible_stalls(scope, now, limited=0):
    """Display-only heuristic for sustained position errors on fresh feedback."""
    if not scope.sent or not scope.times or now - scope.times[-1] > 0.10:
        return 0
    end = scope.times[-1]
    if end - scope.sent[0] < 0.25 or scope.sent[-1] > now:
        return 0
    goal = scope.refs[-1][2, 0]
    current = scope.refs[-1][2, 2]
    if not np.isfinite(goal).any() and not (limited and np.isfinite(current).any()):
        return 0
    start = max(0, bisect_right(scope.times, end - 0.25) - 1)
    stamps = scope.times[start:]
    if len(stamps) < 6 or end - stamps[0] < 0.25 or np.diff(stamps).max() > 0.06:
        return 0
    samples = np.asarray(scope.data[start:])
    angles = samples[:, 0]
    low, high = np.percentile(angles, [5, 95], axis=0)
    # Align each sample to its command. One axis changing must not reset
    # every other joint. A direction reversal or a mode switch resets the test.
    first = bisect_right(scope.sent, stamps[0]) - 1
    if first < 0:
        return 0
    indices = np.searchsorted(scope.sent[first:], stamps, side="right") - 1
    if not np.isfinite(goal).any():
        # Reply 1 has no measured current. Report a possible torque stall only
        # with sustained same-direction demand, a flat encoder and a limit bit.
        requests = np.asarray(scope.refs[first:])[:, 2, 2][indices]
        sustained = np.all(requests * np.sign(current) > 0, axis=0)
        stalled = (high - low < .15) & sustained
        return limited & sum(1 << int(j) for j in np.flatnonzero(stalled))
    goals = np.asarray(scope.refs[first:])[:, 2, 0]
    error = goals[indices] - angles
    direction = np.sign(goal - angles[-1])
    load = samples[:, 2] * direction  # mA
    lead = error * direction
    # Large sustained offset or a smaller loaded plateau on a limited ramp.
    # These are display heuristics, not a firmware stall signal.
    large = (lead > 3) & (load > 40)
    recent = scope.refs[bisect_left(scope.sent, end - 0.65) :]
    ramp = False
    if len(recent) >= 4:
        steps = np.diff(np.asarray(recent)[:, 2, 0], axis=0)
        ramp = np.count_nonzero(np.isfinite(steps) & (steps != 0), axis=0) >= 3
    # A slowly moving finger can travel less than half a degree in 250 ms.
    # Only count near-flat readings for the smaller ramp offset.
    loaded = (lead > 1.1) & (load > 100) & ramp & (high - low < 0.05)
    # A halted drive can draw very little current after the limit event.
    flagged = (int(limited) & (1 << np.arange(6))) != 0
    plateau = flagged & (high - low < 0.15) & (lead >= 0.5)
    stuck = (
        (high - low < 0.5)
        & np.all(lead > 0, axis=0)
        & ((large | loaded | plateau).mean(axis=0) >= 0.8)
    )
    return sum(1 << int(j) for j in np.flatnonzero(stuck))


def tail_capture(path, rows, stop):
    """Decode only the capture copy. Backpressure here cannot block the SDK."""
    decoder = Decoder()
    try:
        with path.open("rb") as source:
            while not stop.is_set():
                for row in decoder.feed(source):
                    while not stop.is_set():
                        try:
                            rows.put(row, timeout=0.05)
                            break
                        except queue.Full:
                            continue
                    if stop.is_set():
                        return
                stop.wait(0.003)
    except Exception:  # noqa: BLE001 - preserve unexpected decoder failures in the session
        with (path.parent / "gui_errors.log").open("a") as log:
            traceback.print_exc(file=log)


class PlotCanvas(tk.Canvas):
    """Keep Tk text items and their font resources across trace redraws."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.labels = {}
        self.counts = Counter()

    def begin_frame(self):
        self.counts.clear()
        self.delete("!label&&!grid")

    def create_line(self, *coords, **options):
        tags = options.get("tags", ())
        if tags not in ("guide", ("guide", "zero"), ()):
            return super().create_line(*coords, **options)
        key = ("grid", tags)
        index = self.counts[key]
        self.counts[key] += 1
        previous = self.labels.get((key, index))
        if previous is None:
            labels = ("grid", tags) if isinstance(tags, str) else ("grid", *tags)
            item = super().create_line(*coords, **dict(options, tags=labels))
            self.tag_lower(item)
        else:
            item, old, old_opts = previous
            if coords != old:
                self.coords(item, *coords)
            if options != old_opts:
                self.itemconfigure(item, **options)
        self.labels[key, index] = item, coords, options
        return item

    def create_text(self, x, y, **options):
        tags = options.pop("tags", ())
        if isinstance(tags, str):
            tags = (tags,)
        key = tags, self.counts[tags]
        self.counts[tags] += 1
        previous = self.labels.get(key)
        if previous is None:
            item = super().create_text(x, y, tags=("label", *tags), **options)
        else:
            item, old_x, old_y, old = previous
            if old_x != x or old_y != y:
                self.coords(item, x, y)
            if options != old:
                self.itemconfigure(item, **options)
        self.labels[key] = item, x, y, options
        return item

    def end_frame(self):
        for tags, index in list(self.labels):
            if index >= self.counts[tags]:
                self.delete(self.labels.pop((tags, index))[0])
        self.tag_raise("label")


class Window(tk.Tk):
    def __init__(self, folder, script, model, fps=30):
        super().__init__()
        self.folder = folder
        self.fps = int(fps)
        self.timing = None
        if os.getenv("AH_OBSERVE_TIMING") == "1":
            self.timing = (folder / "gui_frames.csv").open("w")
            self.timing.write("monotonic_ns,cpu_ns,tx,rx,visible\n")
        self.plot_key = None
        self.last_command = None
        self.exit_time = None
        self.wait_start = None
        self.last_prune = 0.0
        self.finishing = False
        self.rows = queue.Queue(maxsize=2048)
        self.stop_reader = threading.Event()
        self.reader = threading.Thread(
            target=tail_capture,
            daemon=True,
            args=(folder / "traffic.bin", self.rows, self.stop_reader),
        )
        self.stats = {
            "frames": 0,
            "fps_limit": self.fps,
            "errors": 0,
            "max_gap_ms": 0.0,
            "live_gap_ms": 0.0,
            "stalls": [],
            "max_queue": 0,
        }
        self.last_mask = 0

        self.health_file = (folder / "health.jsonl").open()
        self.title("Ability Hand Observe  ·  " + script)
        w, h = self.winfo_screenwidth(), self.winfo_screenheight()
        # X11 can report the combined width of two displays.
        self.geometry(
            f"{int((16 * h / 9 if w > 3 * h else w) * 0.95)}x{int(h * 0.89)}+10+10"
        )
        self.minsize(940, 620)
        self.configure(bg=BG)
        size = 12
        self.fonts = {
            key: font.Font(
                family="DejaVu Sans Mono" if key == "mono" else "DejaVu Sans",
                size=-s,
                weight="bold" if key == "heading" else "normal",
            )
            for key, s in [
                ("body", size + 1),
                ("mono", size),
                ("small", size),
                ("heading", int(size * 1.32)),
            ]
        }
        style = ttk.Style(self)
        style.theme_use("clam")
        style.configure(
            ".",
            background=PANEL,
            foreground=TEXT,
            font=self.fonts["body"],
            bordercolor=LINE,
            lightcolor=LINE,
            darkcolor=LINE,
        )
        style.configure("TNotebook.Tab", padding=(8, 4))
        style.map(
            "TNotebook.Tab", background=[("selected", "#27475e"), ("active", LINE)]
        )
        bar = tk.Frame(self, bg=BG)
        bar.pack(fill="x", padx=10, pady=7)

        def label(parent, text, color, key="body", side="left"):
            item = tk.Label(
                parent, bg=BG, text=text, font=self.fonts[key], fg=color, anchor="w"
            )
            item.pack(side=side, padx=5)
            return item

        label(bar, "Ability Hand Observe", TEXT, "heading")
        self.script_name = Path(script).name
        self.script_label = label(bar, "", TEAL)
        self.state_label = label(bar, "Waiting for script", MUTED)
        self.health_label = label(bar, "BLE —", MUTED, side="right")
        self.totals = label(bar, "TX 0     RX 0", TEXT, "mono", "right")
        footer = tk.Frame(self, bg=BG)
        footer.pack(side="bottom", fill="x", padx=10, pady=4)
        self.sent_label = label(footer, "Sent  —", TEXT, "mono")
        self.sent_label.pack_configure(fill="x", expand=True)
        self.zero_label = label(footer, "FSR zero pending", MUTED, "small", "right")
        self.stall_label = label(footer, "", WARN, "small", "right")

        main = tk.Frame(self, bg=BG)
        main.pack(fill="both", expand=True, padx=6)
        self.top = top = tk.Frame(main, bg=BG)
        self.sensors = tk.Frame(top, bg=PANEL)
        self.status = tk.Canvas(self.sensors, highlightthickness=0, bg="#192b40")
        self.status.pack(side="bottom", fill="x")
        self.bit_state = self.fonts["body"].copy()
        self.bit_state.configure(weight="bold")
        self.force = ForceView(self.sensors, self.fonts, model)
        self.force.pack(fill="both", expand=True)
        self.mean = None
        self.zero_samples = []
        self.display_gain = 8
        self.bind("<KeyPress-g>", self.toggle_gain)
        self.bind("<KeyPress-G>", self.toggle_gain)
        self.bind("<KeyPress-z>", self.zero_display)
        self.bind("<KeyPress-Z>", self.zero_display)
        self.pre_source = None
        self.pre_done = False
        self.motors = tk.Canvas(top, highlightthickness=0, bg=PANEL)
        self.pose = PoseView(top, self.fonts, model=model)
        self.pose.enable_button.master.pack_forget()
        self.pose.arrows.set(True)
        self.pose.zoom = 1.03
        self.pose.normalized_arrows = True
        for event in self.pose.canvas.bind():
            if event != "<Configure>":
                self.pose.canvas.unbind(event)
        self.pose.info.pack_forget()
        self.pose.caption.pack_forget()
        self.pose.enabled.set(True)
        self.pose.toggle()
        self.chart = PlotCanvas(main, highlightthickness=0, bg=PANEL)
        self.main = main
        self.font_size = None
        main.bind("<Configure>", self.resize)
        self.scope = Scope()
        self.decoder = Decoder()
        self.speed = Speed()
        self.tx = self.rx = 0
        self.last = self.health = None
        self.seen = {}
        self.times = deque()
        self.values = {}
        self.frame_times = deque()
        self.writes = deque()
        self.payloads = {}
        self.changed_at = 0
        self.motor_font = self.fonts["mono"].copy()
        self.status_layout = self.motor_layout = None
        self.sent = ""
        self.protocol("WM_DELETE_WINDOW", self.quit)
        # Resolve layout before measuring the first plot. Otherwise Tk paints
        # a 1x1 sensor panel and immediately rebuilds all resources at full size.
        self.update_idletasks()
        self.reader.start()
        self.after(25, self.tick)

    def destroy(self):
        self.stats.update(displayed_tx=self.tx, displayed_rx=self.rx)
        self.stop_reader.set()
        self.reader.join(timeout=0.25)
        self.health_file.close()
        if self.timing:
            self.timing.close()
        if self.pre_source:
            self.pre_source.close()
        (self.folder / "gui_stats.json").write_text(json.dumps(self.stats, indent=2))
        super().destroy()

    def resize(self, event):
        # The wrist is upright. Reserve the extra horizontal space for tactile data.
        height = max(166, round(event.height * 0.272))
        width = min(round(0.15 * event.width), round(0.69 * height))
        sensor_width = round((event.width - width) * 0.64)
        self.top.place(x=0, y=0, relwidth=1, height=height)
        self.sensors.place(x=0, y=0, width=sensor_width - 4, relheight=1)
        self.motors.place(
            x=sensor_width,
            y=0,
            width=event.width - sensor_width - width - 4,
            relheight=1,
        )
        self.pose.place(x=event.width - width, y=0, width=width, relheight=1)
        self.chart.place(x=0, y=height + 4, relwidth=1, relheight=1, height=-height - 4)
        self.status.configure(height=max(17, round(height * 0.088)))
        size = max(10, min(26, int(min(event.width / 126, event.height / 68))))
        if self.font_size != size:
            self.font_size = size
            for key, f in self.fonts.items():
                f.configure(size=-int(size * 1.28 if key == "heading" else size))
            self.force.invalidate()
        self.bit_state.configure(size=-max(9, round(size * .78)))
        title = self.script_name
        if self.fonts["body"].measure(title) > event.width * 0.18:
            title = title[: max(5, int(event.width * 0.21 / size) - 2)] + "…"
        self.script_label.config(text=title)

    def read(self):
        if not self.pre_done:
            path = self.folder / "baseline" / "traffic.bin"
            if not self.pre_source and path.exists():
                self.pre_source = path.open("rb")
            session = (self.folder / "session.json").exists()
            done = (self.folder / "baseline.json").exists()
            if self.pre_source:
                self.drain(self.decoder.feed(self.pre_source), True)
            if done or session:
                if done:
                    self.mean = json.loads((self.folder / "baseline.json").read_text())[
                        "adc_mean"
                    ]
                    self.show_scale()
                if self.pre_source:
                    self.pre_source.close()
                self.pre_done = True
                self.wait_start = time.monotonic()
                self.times.clear()
                self.seen.clear()
                self.values.clear()
                self.speed = Speed()
        # Bound Tk work even on a burst or after a window manager pause.
        self.stats["max_queue"] = max(self.stats["max_queue"], self.rows.qsize())
        self.drain(self.pending_rows(), False)
        self.refresh_health()
        now = time.monotonic()
        while self.writes and self.writes[0] < now - 1:
            self.writes.popleft()
        if now - self.last_prune >= 1:
            self.scope.prune(now - WINDOW - 0.25)
            self.last_prune = now

    def pending_rows(self):
        deadline = time.monotonic() + 0.005
        while time.monotonic() < deadline:
            try:
                yield self.rows.get_nowait()
            except queue.Empty:
                return

    def toggle_gain(self, event=None):
        self.display_gain = 1 if self.display_gain == 8 else 8
        if self.mean is not None:
            self.show_scale()

    def show_scale(self):
        self.zero_label.config(text=f"FSR ×{self.display_gain} · G scale · Z zero")

    def zero_display(self, event=None):
        """Reset only this view. Never send a poll or edit the recorded ADC."""
        self.mean = None
        self.zero_samples.clear()
        self.zero_label.config(text="FSR zero pending")

    def sample_zero(self, adc, t):
        if self.mean is not None or adc is None or not any(adc):
            return
        self.zero_samples.append((t, adc))
        if t - self.zero_samples[0][0] < 0.4:
            return
        samples = np.asarray([x for _, x in self.zero_samples])
        self.mean = [float(np.mean(x[x > 0])) if np.any(x > 0) else None
                     for x in samples.T]
        self.zero_samples.clear()
        self.show_scale()
        self.stats.setdefault("display_zeros", []).append(
            {"monotonic_ns": int(t * 1e9), "adc_mean": self.mean}
        )

    def drain(self, rows, baseline):
        for kind, stream, ns, end, wire, raw, data in rows:
            t = ns / 1e9
            if kind == "tx":
                if baseline:
                    continue
                self.tx += 1
                if data[0] == "exit":
                    self.exit_time = t
                self.writes.append(t)
                # Threaded controllers commonly write the same setpoint 500
                # times per second. Totals and the on-disk log still count each.
                if raw == self.last_command:
                    continue
                self.last_command = raw
                name, unit, _counts, values = data
                self.sent = (
                    f"Sent  0x{raw[1]:02X}   {name}   "
                    + "  ".join(f"{v:.3g}" for v in values)
                    + " "
                    + unit
                )
                if name == "poll":
                    continue
                refs = np.full((3, 4, 6), np.nan, dtype=np.float32)
                if name in ("position", "velocity", "current"):
                    refs[2, ("position", "velocity", "current").index(name)] = values
                    if name == "current":
                        refs[2, 2] *= 1000
                        refs[2, 3] = np.array(values) * 1.49
                if not self.scope.refs or not np.array_equal(
                    refs, self.scope.refs[-1], equal_nan=True
                ):
                    self.scope.refs.append(refs)
                    self.scope.sent.append(t)
            elif data:
                self.last = data
                if not baseline:
                    self.rx += 1
                    self.sample_zero(data.get("fsr_adc"), t)
                    mode = data["reply_mode"]
                    if self.payloads.get(mode) != raw[1:-1]:
                        self.changed_at = t
                        self.payloads[mode] = raw[1:-1]
                self.times.append(t)
                while self.times[0] < t - 1:
                    self.times.popleft()
                for key, value in data.items():
                    if value is not None:
                        self.values[key] = value
                        self.seen[key] = t
                estimate = self.speed.update(ns, data)
                # Suppress Scope's single-interval derivative on batched serial reads.
                self.scope.last_shaft = t
                self.scope.add(
                    dict(
                        data,
                        monotonic_ns=ns,
                        shaft_velocity_deg_s=data["shaft_velocity_deg_s"] or estimate,
                    ),
                    0,
                )

    def refresh_health(self):
        while True:
            pos = self.health_file.tell()
            line = self.health_file.readline()
            if not line.endswith("\n"):
                self.health_file.seek(pos)
                break
            self.health = json.loads(line)

    def draw_status(self, mask):
        c = self.status
        w, h = c.winfo_width(), c.winfo_height()
        if min(w, h) < 5:
            return
        left, cell = self.force.finger_layout
        key = w, h, mask, self.font_size, left, cell
        if key == self.status_layout:
            return
        self.status_layout = key
        c.delete("all")
        for bit, _, value, _ in status_fields(mask):
            start = left + min(bit, 4) * cell + (cell / 2 if bit == 5 else 0)
            width = cell if bit < 4 else cell / 2
            if bit:
                c.create_line(start, 2, start, h - 2, fill="#31465d")
            digit = "—" if value is None else str(value)
            prefix = ("", "", "", "", "F ", "R ")[bit]
            if value:
                c.create_rectangle(start + 1, 0, start + width - 1, h,
                                   fill="#532d23", outline="")
            c.create_text(start + width / 2, h / 2, text=prefix + digit,
                          font=self.bit_state, fill=MUTED if value is None else WARN if value else TEAL)

    def table(self, now):
        c = self.motors
        w, h = c.winfo_width(), c.winfo_height()
        if w < 100 or h < 80:
            return
        health = self.health or {}
        if (
            not health.get("available")
            or now - health.get("timestamp_monotonic_ns", 0) * 1e-9 > 15
        ):
            health = {}
        temps = health.get("temperatures_c") or [None] * 6
        bat = health.get("battery_percent")
        volt = health.get("battery_voltage_v")
        self.health_label.config(
            text=("BLE —" if bat is None else f"Battery {bat:g}%")
            + ("" if volt is None else f"   {volt:.2f} V")
        )
        mask = (
            self.values.get("status_byte")
            if now - self.seen.get("status_byte", -1) < 0.5
            else None
        )
        if mask is not None:
            mask &= 0x3F
        self.draw_status(mask)

        def value(key):
            return (
                self.values[key] if now - self.seen.get(key, -1) < 0.5 else [None] * 6
            )

        estimate = (
            self.speed.estimate
            if now - self.seen.get("position_deg", -1) < 0.5
            else None
        )
        cols = [
            value("position_deg"),
            value("current_a"),
            estimate or value("shaft_velocity_deg_s"),
            value("rotor_velocity_rad_s"),
            value("motor_torque_estimate_nm"),
            temps,
        ]
        # Reserve a measured number of monospace characters per column.
        # Compact headers leave room even for signed four-digit speeds.
        key = (w, h, self.font_size)
        if key != self.motor_layout:
            self.motor_layout = key
            c.delete("all")
            self.motor_slots = slots = [7, 7, 5, 7, 7, 6, 3]
            row = h / 7
            for px in range(min(round(self.font_size * 0.85), int(row * 0.52)), 6, -1):
                self.motor_font.configure(size=-px)
                digit = self.motor_font.measure("0")
                if digit * (sum(slots) + 6) + 12 <= w:
                    break
            gap = (w - 12 - sum(slots) * digit) / 6
            edges = np.cumsum(np.array(slots) * digit + gap) + 6 - gap
            headers = [
                "Joint",
                "Angle °",
                "mA",
                "Est °/s" if estimate is not None else "°/s",
                "rad/s",
                "mN·m",
                "°C",
            ]
            self.cells, self.limit_bars = [], []
            for i in range(7):
                y = (i + 0.5) * row
                if i:
                    c.create_rectangle(
                        0,
                        y - row * 0.47,
                        w,
                        y + row * 0.47,
                        fill="#192b40" if i % 2 else PANEL,
                        outline="",
                    )
                    self.limit_bars.append(
                        c.create_rectangle(
                            0, y - row * 0.42, 3, y + row * 0.42, fill=WARN, outline=""
                        )
                    )
                cells = []
                for j, x in enumerate(edges):
                    item = c.create_text(
                        6 if not j else x,
                        y,
                        text=headers[j] if not i else NAMES[i - 1] if not j else "",
                        fill=MUTED if not i else COLORS[i - 1] if not j else TEXT,
                        font=self.motor_font,
                        anchor="w" if not j else "e",
                    )
                    if not i and j == 3:
                        self.speed_heading = item
                    if i and j:
                        cells.append(item)
                if i:
                    self.cells.append(cells)
            self.motor_cache = {}
        speed_label = "Est °/s" if estimate is not None else "°/s"
        if self.motor_cache.get(self.speed_heading) != speed_label:
            c.itemconfigure(self.speed_heading, text=speed_label)
            self.motor_cache[self.speed_heading] = speed_label
        for i, cells in enumerate(self.cells):
            bar = self.limit_bars[i]
            active = bool(mask and mask & (1 << i))
            if self.motor_cache.get(bar) != active:
                c.itemconfigure(bar, state="normal" if active else "hidden")
                self.motor_cache[bar] = active
            for item, col, factor, places, width in zip(
                cells,
                cols,
                (1, 1000, 1, 1, 1000, 1),
                (2, 0, 1, 1, 3, 0),
                self.motor_slots[1:],
            ):
                v = col[i]
                text = "—" if v is None else f"{v * factor:.{places}f}"
                if len(text) > width:
                    text = f"{v * factor:.0f}"
                if self.motor_cache.get(item) != text:
                    c.itemconfigure(item, text=text)
                    self.motor_cache[item] = text

    def tick(self):
        started = time.monotonic()
        try:
            if self.frame_times:
                gap = 1000 * (started - self.frame_times[-1])
                self.stats["max_gap_ms"] = max(self.stats["max_gap_ms"], gap)
                if self.rx:
                    self.stats["live_gap_ms"] = max(self.stats["live_gap_ms"], gap)
            self.draw_frame(started)
            # Tk paints canvases on idle. Include presentation in the budget
            # instead of continually queuing redraws ahead of the paint.
            self.update_idletasks()
            if self.timing:
                self.timing.write(
                    f"{time.monotonic_ns()},{time.process_time_ns()},"
                    f"{self.tx},{self.rx},{int(self.winfo_viewable())}\n"
                )
            self.stats["frames"] += 1
        except Exception:  # noqa: BLE001 - isolate each Tk frame and log the traceback
            self.stats["errors"] += 1
            if self.stats["errors"] <= 5:
                with (self.folder / "gui_errors.log").open("a") as log:
                    traceback.print_exc(file=log)
            self.state_label.config(text="Display error · retrying", fg=WARN)
        finally:
            if self.finishing:
                self.after(340, self.quit)
            elif (self.folder / "finished").exists():
                # Give the decoder a final pass over the controller's last writes.
                self.finishing = True
                self.after(60, self.tick)
            else:
                # Never spin on overdue redraws. Leave time for event handling
                # and X11 presentation even if a large frame misses its budget.
                work = time.monotonic() - started
                delay = max(1 / self.fps - work, min(.010, work * .35), .004)
                if not self.winfo_viewable():
                    delay = max(delay, .08)
                if delay > .05:
                    self.after(25, self.between_frames, time.monotonic() + delay)
                else:
                    self.after(round(delay * 1000), self.tick)

    def between_frames(self, due):
        # Low FPS and minimized windows should not fall behind the serial log.
        try:
            self.read()
        finally:
            left = due - time.monotonic()
            if left > .05 and not (self.folder / "finished").exists():
                self.after(25, self.between_frames, due)
            else:
                self.after(max(1, min(50, round(left * 1000))), self.tick)

    def draw_frame(self, started):
        self.frame_times.append(started)
        while self.frame_times[0] < started - 1:
            self.frame_times.popleft()
        fps = (len(self.frame_times) - 1) / max(0.001, started - self.frame_times[0])
        self.read()
        now = time.monotonic()
        if not self.winfo_viewable():
            return
        age = now - self.times[-1] if self.times else float("inf")
        fresh = age < 0.12
        repeating = fresh and self.pre_done and self.times[-1] - self.changed_at > 0.30
        if self.pre_done and self.exit_time is not None and not self.writes:
            self.exit_time = None
        if self.pre_done and self.wait_start and not self.times:
            self.state_label.config(
                text=f"Starting script · {now-self.wait_start:.1f} s · GUI {fps:.0f} fps", fg=WARN)
        elif self.exit_time is not None and self.times and self.times[-1] < self.exit_time + .03 and age > .03:
            self.state_label.config(
                text=f"API exit · waiting {1000*age:.0f} ms · GUI {fps:.0f} fps", fg=WARN)
        elif self.times:
            rate = (len(self.times) - 1) / max(0.001, self.times[-1] - self.times[0])
            tx_rate = (
                (len(self.writes) - 1) / max(0.001, self.writes[-1] - self.writes[0])
                if len(self.writes) > 1
                else 0
            )
            state = "Repeating" if repeating else "REC"

            self.state_label.config(
                text=f"● {state}   TX {tx_rate:.0f} Hz   RX {rate:.0f} Hz   GUI {fps:.0f} fps"
                if fresh
                else f"No RX · {age:.2f} s · GUI {fps:.0f} fps",
                fg=TEAL if fresh and not repeating else WARN,
            )

        adc = (
            self.values.get("fsr_adc")
            if now - self.seen.get("fsr_adc", -1) < 0.5
            else None
        )
        signed = physical_values(signed_levels(adc, self.mean, self.display_gain))
        levels = None if signed is None else [None if x is None else max(0, x) for x in signed]
        if "position_deg" in self.values:
            self.pose.update_pose(self.values["position_deg"], bool(fresh), levels)
        if not self.pre_done:
            self.state_label.config(text="● Baseline   1 s", fg=WARN)
        if not self.reader.is_alive():
            self.state_label.config(
                text="Display decoder stopped · see gui_errors.log", fg=WARN
            )
        self.force.draw_heat(levels, physical_values(adc), signed)
        self.totals.config(text=f"TX {self.tx:,}    RX {self.rx:,}")
        self.sent_label.config(text=self.sent or "Waiting for commands")
        self.table(now)
        limited = self.values.get("status_byte", 0) & 63
        suspected = 0 if repeating else possible_stalls(self.scope, now, limited)
        if suspected != self.last_mask:
            self.stats["stalls"].append(
                {"monotonic_ns": time.monotonic_ns(), "mask": suspected}
            )
            mask = suspected or self.last_mask
            digits = ", ".join(name for j, name in enumerate(NAMES) if mask & (1 << j))
            self.stall_label.config(
                text=("Possible stall · " if suspected else "Last suspected · ") + digits + "    ",
                fg="#ff958c" if suspected else MUTED,
            )
            self.last_mask = suspected
        # Skip identical idle frames, but let stale traces scroll out of view.
        key = (self.chart.winfo_width(), self.chart.winfo_height(), self.font_size)
        if self.scope.times and now - self.scope.times[-1] <= WINDOW + .1:
            key = None
        if key is not None and key == self.plot_key:
            return
        self.chart.begin_frame()
        self.scope.draw(
            self.chart,
            self.fonts["small"],
            now,
            edge_labels=True,
            suspected=suspected,
            clear=False,
        )
        self.chart.end_frame()
        self.plot_key = key
        self.chart.itemconfigure("ref2", width=2, dash=(5, 4))
        self.chart.tag_raise("ref2")
        ready = self.folder / "ready"
        if (
            not ready.exists()
            and self.winfo_viewable()
            and self.chart.winfo_width() > 100
        ):
            self.update_idletasks()
            temp = ready.with_suffix(".tmp")
            temp.write_text(str(time.monotonic_ns()))
            temp.replace(ready)


if __name__ == "__main__":
    window = Window(Path(sys.argv[1]), *sys.argv[2:])
    try:
        window.mainloop()
    finally:
        window.pose.close()
        window.destroy()
