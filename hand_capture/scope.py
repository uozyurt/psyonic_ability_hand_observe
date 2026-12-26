"""Six joint columns, with separate measurement and command timelines."""

from bisect import bisect_left, bisect_right
from collections import deque
from functools import lru_cache

import numpy as np

COLORS = ("#64e3c7", "#89bfff", "#ffcf76", "#c9a4fa", "#ff9ecb", "#b8dd77")
RED, GOAL, STEP, CMD = "#ff454f", "#c5a2ff", "#ffbc67", "#e2edf9"
MODES = ("Position", "Velocity", "Current", "Torque")
LABELS = ("Angle °", "Speed °/s", "Current mA", "Motor torque mN·m (est.)")
FLOORS = np.array([2.0, 25.0, 40.0, 0.0596])[:, None]
WINDOW = 5.0


def spikes(data, times, floors=FLOORS):
    # An isolated peak must return close to the previous level on the next sample.
    result = np.zeros_like(data, dtype=bool)
    if len(data) >= 3:
        a, b, c = data[:-2], data[1:-1], data[2:]
        prominence = np.minimum(abs(b - a), abs(b - c))
        result[1:-1] = (
            ((b - a) * (b - c) > 0)
            & (prominence >= floors)
            & (abs(c - a) <= 0.5 * prominence)
            & ((times[2:] - times[:-2])[:, None, None] < 0.12)
        )
    return result


def segments(times, values, end):
    changes = np.flatnonzero(values[1:] != values[:-1]) + 1
    for i, k in zip(np.r_[0, changes], np.r_[changes, len(times)]):
        if np.isfinite(values[i]):
            yield times[i], times[k] if k < len(times) else end, values[i]


def y_range(values, refs, index):
    # Include visible targets and leave space around flat signals.
    visible = np.concatenate((np.ravel(values), np.ravel(refs)))
    visible = visible[np.isfinite(visible)]
    low, high = (visible.min(), visible.max()) if visible.size else (0.0, 0.0)
    low, high = min(low, 0.0), max(high, 0.0)
    step = (0.5, 1.0, 1.0, 0.001)[index]
    pad = max(step, (high - low) * 0.06)
    return np.floor((low - pad) / step) * step, np.ceil((high + pad) / step) * step


class Scope:
    def __init__(self):
        self.times, self.data, self.masks = [], [], []
        self.events = deque()
        self.sent, self.refs = [], []
        self.cursor = None
        self.previous_q = None
        self.last_shaft = -np.inf
        self.stall_mask = 0
        self.dot_font = None
        self.dot_font_key = None

    def add(self, frame, mask):
        t = frame["monotonic_ns"] / 1e9
        if self.times and t <= self.times[-1]:
            return
        q = np.asarray(frame["position_deg"])
        amps = frame.get("current_a")
        current = np.asarray(amps) if amps is not None else np.full(6, np.nan)
        v = frame.get("shaft_velocity_deg_s")
        if v is not None:
            self.last_shaft = t
        elif t - self.last_shaft > 0.05 and self.times and t - self.times[-1] < 0.25:
            v = (q - self.previous_q) / (t - self.times[-1])
        else:
            v = np.full(6, np.nan)
        self.previous_q = q
        self.data.append(
            np.array([q, v, current * 1000, current * 1.49], dtype=np.float32)
        )
        self.times.append(t)
        self.masks.append(mask)

    def prune(self, cutoff):
        """Bound live memory, retaining the command in force at the left edge."""
        n = bisect_left(self.times, cutoff)
        if n:
            del self.times[:n]
            del self.data[:n]
            del self.masks[:n]
        m = bisect_right(self.sent, cutoff) - 1
        if m > 0:
            del self.sent[:m]
            del self.refs[:m]

    def drain(self):
        while self.events:
            t, event = self.events.popleft()
            refs = np.full((3, 4, 6), np.nan, dtype=np.float32)
            if event is not None:
                target, goal, step, mode, command = event
                refs[0, MODES.index(target)] = goal
                if target in ("Position", "Torque"):
                    refs[1, MODES.index(target)] = step
                refs[2, MODES.index(mode)] = command
            if not self.refs or not np.array_equal(refs, self.refs[-1], equal_nan=True):
                self.refs.append(refs)
                self.sent.append(t)

    def draw(
        self, canvas, font, now=None, *, edge_labels=False, suspected=0, clear=True
    ):
        self.drain()
        w, h = canvas.winfo_width(), canvas.winfo_height()
        if min(w, h) < 80:
            return
        if clear:
            canvas.delete("all")
        line = font.metrics("linespace") + 2
        # Keep the smaller Tk font alive between redraws and follow UI zoom.
        font_key = (font, line, edge_labels, font.cget("size") if edge_labels else None)
        if self.dot_font_key != font_key:
            self.dot_font = font.copy()
            base = abs(font.cget("size")) if edge_labels else line - 2
            px = (
                max(6, min(9, round(base * 0.30)))
                if edge_labels
                else max(7, round(base * 0.4))
            )
            self.dot_font.configure(size=-px)
            self.dot_font_key = font_key
            self.tick_width = lru_cache(maxsize=1024)(font.measure)
            self.dot_width = lru_cache(maxsize=1024)(self.dot_font.measure)
            self.dot_height = self.dot_font.metrics("linespace")
        sidebar = (
            max(self.tick_width(t) for t in ("Angle", "Speed", "mN·m", "Torq")) + 8
            if edge_labels
            else 0
        )
        col, height = (w - sidebar) / 6, (h - line) / 4
        if now is None:
            now = self.times[-1] if self.times else 0
        end = self.cursor if self.cursor is not None else now
        start = end - WINDOW
        # Include neighbours for classifying dots right at either edge when scrubbing.
        a, b = (
            bisect_left(self.times, start - 0.12),
            bisect_right(self.times, end + 0.12),
        )
        times = np.asarray(self.times[a:b])
        data = np.asarray(self.data[a:b]).reshape(-1, 4, 6)
        masks = np.asarray(self.masks[a:b], dtype=int)
        recent = masks[(times >= end - 0.65) & (times <= end)]
        self.stall_mask = np.bitwise_or.reduce(recent, initial=0)
        for j, name in enumerate(
            ("Index", "Middle", "Ring", "Pinky", "Thumb F", "Thumb R")
        ):
            stalled = self.stall_mask & (1 << j)
            if stalled:
                name += " · STALL" if font.measure(name + " · STALL") < col else " !"
            elif suspected & (1 << j):
                name += (
                    " · STALL?" if self.tick_width(name + " · STALL?") < col else " !?"
                )
                stalled = True
            canvas.create_text(
                sidebar + (j + 0.5) * col,
                line / 2,
                text=name,
                font=font,
                fill=RED if stalled else COLORS[j],
                tags="joint",
            )
        first = max(0, bisect_right(self.sent, start) - 1)
        last = bisect_right(self.sent, end)
        sent = np.maximum(start, self.sent[first:last])
        refs = np.asarray(self.refs[first:last]).reshape(-1, 3, 4, 6)
        for i, title in enumerate(LABELS):
            top = line + i * height
            if edge_labels:
                metric, unit = (
                    ("Angle", "°"),
                    ("Speed", "°/s"),
                    ("Cur-\nrent", "mA"),
                    ("Est.\nTorq.", "mN·m"),
                )[i]
                canvas.create_rectangle(
                    0, top, sidebar, top + height, fill="#192b40", outline=""
                )
                canvas.create_line(0, top, w, top, fill="#31465d")
                shift = metric.count("\n") * line / 2
                canvas.create_text(
                    sidebar / 2,
                    top + height / 2 - line * 0.52,
                    text=metric,
                    font=font,
                    fill="#e6eef9",
                    justify="center",
                )
                canvas.create_text(
                    sidebar / 2,
                    top + height / 2 + line * 0.52 + shift,
                    text=unit,
                    font=font,
                    fill="#a5bad0",
                )
            else:
                canvas.create_rectangle(
                    0, top, w, top + line, fill="#203248", outline=""
                )
                canvas.create_text(
                    5, top + line / 2, text=title, font=font, anchor="w", fill="#e6eef9"
                )
            valid = np.isfinite(data[:, i, 0])
            stamps, values = times[valid], data[valid, i]
            center = top + (height - line) / 2 if edge_labels else top + height / 2
            # Reserve two label strips outside the plot, clear of the current reading.
            strip = self.dot_height + 3 if edge_labels else 0
            if edge_labels:
                span = max(1, (height - line) / 2 - max(strip + 3, line / 2 + 2))
            else:
                span = max(1, height / 2 - line - 4)
            window = slice(bisect_left(stamps, start), bisect_right(stamps, end))
            if window.start == window.stop:
                continue
            peak = spikes(values[:, None, :], stamps, FLOORS[i])[:, 0]
            # A jump at the live edge gets one sample to settle before rescaling.
            # A sustained step joins the trace as soon as it is confirmed.
            if (
                len(stamps) >= 2
                and 0 <= end - stamps[-1] < 0.06
                and stamps[-1] - stamps[-2] < 0.06
            ):
                peak[-1] = ~peak[-2] & (abs(values[-1] - values[-2]) >= FLOORS[i])
            stamps, values, peak = stamps[window], values[window], peak[window]
            gaps = np.flatnonzero(np.diff(stamps) > 0.12) + 1
            visible_masks = masks[valid][window]
            for j, color in enumerate(COLORS):
                low, high = y_range(values[~peak[:, j], j], refs[:, :, i, j], i)
                scale = 2 * span / (high - low)
                mid = center + (high + low) * scale / 2
                ticks = np.linspace(low, high, 5 if span >= 2 * line else 3)
                ticks[np.argmin(abs(ticks))] = 0.0
                labels = [f"{tick:.4g}" if abs(tick) > 1e-9 else "0" for tick in ticks]
                gutter = min(col * 0.46, max(map(self.tick_width, labels)) + 5)
                left, right = sidebar + j * col + gutter, sidebar + (j + 1) * col - 4
                dx = (right - left) / WINDOW
                canvas.create_line(
                    sidebar + j * col,
                    top if edge_labels else top + line,
                    sidebar + j * col,
                    top + height,
                    fill="#23364d",
                )
                for k, (tick, label) in enumerate(zip(ticks, labels)):
                    y_tick = mid - tick * scale
                    canvas.create_line(
                        left,
                        y_tick,
                        right,
                        y_tick,
                        fill="#597089" if label == "0" else "#40546b",
                        dash=(4, 4),
                        tags="guide",
                    )
                    if (
                        k in (0, len(ticks) - 1)
                        and (not edge_labels or span >= line / 2)
                    ) or span >= line:
                        canvas.create_text(
                            left - 3,
                            y_tick,
                            text=label,
                            font=font,
                            anchor="e",
                            fill="#a5bad0",
                            tags=("tick", f"axis{i}_{j}"),
                        )
                canvas.create_line(
                    left,
                    mid,
                    right,
                    mid,
                    fill="#91a8c1",
                    width=1,
                    tags=("guide", "zero"),
                )
                if len(refs):
                    for n, (tint, dash) in enumerate(
                        ((GOAL, (2, 6)), (STEP, (5, 4)), (CMD, (1, 3)))
                    ):
                        levels = refs[:, n, i, j]
                        if not np.isfinite(levels).any():
                            continue
                        if n in (1, 2) and len(sent) > 40:
                            # Batch both ramp references and commands. A 200 Hz
                            # trace otherwise creates thousands of Tk items per redraw.
                            ok = np.isfinite(levels)
                            boundaries = np.flatnonzero(
                                np.diff(np.r_[False, ok, False])
                            )
                            for lo, hi in boundaries.reshape(-1, 2):
                                t = np.r_[
                                    sent[lo:hi], sent[hi] if hi < len(sent) else end
                                ]
                                xx = left + (np.repeat(t, 2)[1:-1] - start) * dx
                                yy = mid - np.repeat(levels[lo:hi], 2) * scale
                                points = np.column_stack((xx, yy)).ravel().tolist()
                                canvas.create_line(
                                    *points,
                                    fill=tint,
                                    width=1 if n == 2 else 2,
                                    dash=dash,
                                    tags=("ref", f"ref{n}"),
                                )
                            continue
                        for t0, t1, val in segments(sent, levels, end):
                            y = mid - val * scale
                            canvas.create_line(
                                left + (t0 - start) * dx,
                                y,
                                left + (t1 - start) * dx,
                                y,
                                fill=tint,
                                width=1 if n == 2 else 2,
                                dash=dash if (t1 - t0) * dx > 6 else (),
                                dashoffset=0,
                                tags=("ref", f"ref{n}"),
                            )
                series = values[:, j]
                x = left + (stamps - start) * dx
                y = mid - series * scale
                if edge_labels:
                    # Tk converts float coordinates to strings. Keeping integer
                    # pixels avoids that cost while preserving every excursion.
                    pixels = np.rint(np.column_stack((x, y))).astype(np.int32)
                stalled = (visible_masks & (1 << j)) != 0
                dots = np.flatnonzero(peak[:, j])
                changes = np.flatnonzero(stalled[1:] != stalled[:-1]) + 1
                cuts = np.unique(np.r_[0, gaps, changes, dots, dots + 1, len(stamps)])
                for lo, hi in zip(cuts, cuts[1:]):
                    if peak[lo, j]:
                        continue
                    tint = RED if stalled[lo] else color
                    if hi - lo == 1:
                        canvas.create_oval(
                            x[lo] - 1,
                            y[lo] - 1,
                            x[lo] + 1,
                            y[lo] + 1,
                            fill=tint,
                            outline="",
                            tags="trace",
                        )
                    else:
                        if edge_labels:
                            part = pixels[lo:hi]
                            if len(part) > 64:
                                # Elide horizontal runs and redundant vertical
                                # pixels. Always preserve local extrema and ends.
                                delta = np.diff(part[:, 1])
                                keep = np.empty(len(part), dtype=bool)
                                keep[0] = keep[-1] = True
                                keep[1:-1] = (delta[:-1] != 0) | (delta[1:] != 0)
                                keep[1:-1] &= (part[2:, 0] != part[:-2, 0]) | (
                                    np.sign(delta[:-1]) != np.sign(delta[1:]))
                                part = part[keep]
                            points = part.ravel().tolist()
                        else:
                            points = (
                                np.column_stack((x[lo:hi], y[lo:hi])).ravel().tolist()
                            )
                        canvas.create_line(*points, fill=tint, width=1 if edge_labels and len(points) > 400 else 2, tags="trace")
                used = []
                for k in sorted(dots, key=lambda k: -abs(series[k])):
                    tint = RED if stalled[k] else color
                    dy = max(center - span, min(y[k], center + span))
                    canvas.create_oval(
                        x[k] - 2,
                        dy - 2,
                        x[k] + 2,
                        dy + 2,
                        fill=tint,
                        outline="",
                        tags="spike",
                    )
                    text = f"{series[k]:.4g}"
                    half = self.dot_width(text) / 2
                    label_h = self.dot_height
                    if 2 * half > right - left or label_h + 4 > 2 * span:
                        continue
                    tx = max(left + half, min(x[k], right - half))
                    offset = label_h / 2 + 3
                    if edge_labels:
                        ty = center + (-1 if dy < center else 1) * (span + offset)
                    else:
                        ty = dy + (offset if dy < center else -offset)
                    if not any(
                        abs(tx - a) < half + c + (label_h * 0.6 if edge_labels else 2)
                        and abs(ty - b) < label_h
                        for a, b, c in used
                    ):
                        canvas.create_text(
                            tx,
                            ty,
                            text=text,
                            fill=tint,
                            font=self.dot_font,
                            tags="spike_value",
                        )
                        used.append((tx, ty, half))
                reading = f"{series[-1]:.4f}" if i == 3 else f"{series[-1]:.1f}"
                x_read = (
                    sidebar + (j + 0.5) * col if edge_labels else (left + right) / 2
                )
                y_read = top + height - line / 2
                fresh = end - stamps[-1] <= 0.25
                canvas.create_text(
                    x_read,
                    y_read,
                    text=reading if fresh else "—",
                    font=font,
                    fill=RED if stalled[-1] else color,
                )
                if (
                    edge_labels
                    and fresh
                    and len(refs)
                    and np.isfinite(refs[-1, 2, i, j])
                ):
                    delta = refs[-1, 2, i, j] - series[-1]
                    digits = 4 if i == 3 else 1
                    if abs(delta) < 0.5 * 10**-digits:
                        delta = 0.0
                    # Independently anchor the error so sign/precision and mode
                    # switches never change the measured value's center.
                    x_delta = x_read + self.tick_width(reading) / 2 + 3
                    suffix = "°" if i == 0 else ""
                    label = f"({delta:+.{digits}f}{suffix})"
                    room = right - x_delta - 2
                    if self.tick_width(label) * 0.65 > room:
                        label = f"({delta:+.2g}{suffix})"
                    size = int(
                        abs(font.cget("size"))
                        * min(0.83, room / max(1, self.tick_width(label)))
                    )
                    if size >= 6:
                        canvas.create_text(
                            x_delta,
                            y_read,
                            text=label,
                            anchor="w",
                            tags="delta",
                            font=("DejaVu Sans", -size),
                            fill=color,
                        )
