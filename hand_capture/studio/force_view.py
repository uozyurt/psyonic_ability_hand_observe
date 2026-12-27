"""Passive fingertip diagrams with sensor readings in physical order."""

import json
import math
from pathlib import Path
import tkinter as tk
from tkinter import ttk

from .tk_photo import photo_image
from .fingertip_surface import FingertipSurface
from .sensor_map import SHORT_NAMES, SITE_COLORS

BG = "#121e30"
TEXT = "#e6eef9"
FINGERS = ["Index", "Middle", "Ring", "Pinky", "Thumb"]


def adc_color(level):
    """Use the same baseline-corrected fraction as the passive arrows."""
    fraction = max(0.0, min(1.0, level or 0.0))
    return "#%02x%02x%02x" % tuple(
        round(a + fraction * (b - a)) for a, b in zip((168, 176, 186), (255, 57, 57))
    )


def touch_border(level):
    """Steep near zero, with diminishing returns as pressure rises."""
    x = max(0., min(1., level or 0.))
    if x == 0:
        return ""
    strength = math.sqrt(x)
    return "#%02x%02x%02x" % tuple(
        round(a + strength * (b - a)) for a, b in zip((65, 41, 54), (255, 49, 56))
    )


def percent_text(level):
    if level is None:
        return "—"
    # Keep small changes legible without displaying negative zero.
    pct = round(level * 100, 1)
    return f"{pct:.1f}%" if 0 < abs(pct) < 10 else f"{int(round(pct))}%"


class ForceView(ttk.Frame):
    def __init__(self, parent, fonts, model):
        super().__init__(parent)
        self.fonts = fonts
        self.finger_layout = (3, 1)
        self.canvas = tk.Canvas(self, bg=BG, highlightthickness=0)
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Configure>", lambda event: self.invalidate())
        assets = Path(__file__).with_name("assets")
        self.images = [assets / f"{model}_tip{i}.png" for i in range(5)]
        self.zones = [
            json.loads(image.with_suffix(".json").read_text())["zones"]
            for image in self.images
        ]
        self.invalidate()

    def invalidate(self):
        self.cache = None

    def side_layout(self, width, height):
        """Fit five diagram/readout pairs, sharing one site key in narrow panes."""
        key = (width, height, self.fonts["small"].metrics("linespace"))
        if getattr(self, "_side_key", None) == key:
            return self._side_layout
        heading, label, number = (
            self.fonts[k] for k in ("heading", "small", "mono")
        )
        cell = width / 5
        shared = cell < max(145, abs(self.fonts["mono"].cget("size")) * 8)
        pad = max(2, min(8, round(cell * 0.028)))
        # Use metrics of the already loaded base fonts once. Realizing the
        # whole font set at every candidate pixel size can stall Xft on HiDPI.
        base = abs(number.cget("size"))
        site_em = label.measure("Front") / abs(label.cget("size"))
        digit_em = number.measure("4095 -100%") / base
        size = min(base, int((height - 10) / 9))
        for px in range(max(8, size), 7, -1):
            site_px = max(8, round(px * .85))
            key_width = math.ceil(site_em * site_px) + 4 + 2 * pad
            legend = key_width if shared else 0
            cell = (width - legend) / 5
            free = cell - math.ceil(digit_em * px) - 4 - 3 * pad - (0 if shared else key_width)
            if free >= .32 * cell:
                break
        if px != base:
            number = number.copy()
            number.configure(size=-px)
        if site_px != abs(label.cget("size")):
            label = label.copy()
            label.configure(size=-site_px)
        title_px = min(
            abs(self.fonts["heading"].cget("size")), int(cell / 4.4), int(height / 7)
        )
        if title_px != abs(heading.cget("size")):
            heading = heading.copy()
            heading.configure(size=-max(8, title_px))
        header = heading.metrics("linespace") + 8
        body = max(6, height - header - 4)
        iw = max(3, int(min(free, body * 500 / 850)))
        stride = min(body / 6, max(number.metrics("linespace") * 1.4, iw * 1.7 / 5.5))
        self._side_key = key
        self._side_layout = (
            heading,
            label,
            number,
            legend,
            cell,
            pad,
            iw,
            header + body / 2,
            stride,
        )
        return self._side_layout

    def draw_heat(self, levels, readings, signed=None):
        c = self.canvas
        w, h = c.winfo_width(), c.winfo_height()
        if min(w, h) < 5:
            return
        small, mono = self.fonts["small"], self.fonts["mono"]
        line = small.metrics("linespace") + 3
        margin = 3
        content_width = max(5, w - 2 * margin)
        side = h >= 76 and content_width >= 290
        if side:
            heading, small, mono, legend, cell, pad, iw, middle, stride = (
                self.side_layout(content_width, h)
            )
            numbers = True
        else:
            heading = self.fonts["heading"]
            legend = 0
            cell = content_width / 5
            reading_width = mono.measure("4095")
            numbers = h >= line * 10 and cell >= reading_width + 16
            readings_h = 6 * line + 14 if numbers else 0
            iw = max(
                3, int(min(cell * 0.78, max(4, h - line * 2 - readings_h) * 500 / 850))
            )
        self.finger_layout = (margin + legend, cell)
        pct_width = mono.measure(" -100%") if side else 0
        ih = max(4, round(iw * 850 / 500))
        signature = (w, h, line, iw, side)
        if signature != self.cache:
            c.delete("all")
            self.value_items = []
            self.surfaces = []
            self.photos = [None] * 5
            self.arrows = []
            self.arrow_shadows = []
            if side and legend:
                for site, name in enumerate(SHORT_NAMES):
                    cy = middle + (site - 2.5) * stride
                    c.create_text(
                        margin + pad,
                        cy,
                        text=name,
                        anchor="w",
                        fill=SITE_COLORS[site],
                        font=small,
                    )
            for f, name in enumerate(FINGERS):
                left = margin + legend + f * cell
                right = left + cell
                if side:
                    x, y = left + pad, middle - ih / 2
                else:
                    x = left + (cell - iw) / 2
                    y = line + 8 + max(0, (h - line - 12 - readings_h - ih) / 2)
                if f:
                    c.create_line(left, 10, left, h - 10, fill="#304157")
                c.create_text(
                    left + cell / 2,
                    4 if side else 8,
                    text=name,
                    anchor="n",
                    font=heading,
                    fill=TEXT,
                    tags=(f"name{f}",),
                )
                zones = self.zones[f]
                surface = FingertipSurface(self.images[f], zones, (iw, ih), False)
                self.surfaces.append((surface, c.create_image(x, y, anchor="nw")))
                for site, zone in enumerate(zones):
                    cx, cy = zone["center"]
                    ax, ay = x + cx * iw, y + cy * ih
                    # A head-on outward arrow appears as a dot inside a ring.
                    nx, ny = zone["normal_xy"]
                    head_on = math.hypot(nx, ny) < 0.08
                    shadow = (
                        c.create_oval(ax, ay, ax, ay, width=5, outline="#17283b")
                        if head_on
                        else c.create_line(
                            ax,
                            ay,
                            ax,
                            ay,
                            arrow=tk.LAST,
                            width=max(5, iw * 0.019 + 3),
                            arrowshape=(5, 7, 2),
                            fill="#17283b",
                        )
                    )
                    glyph = (
                        c.create_oval(ax, ay, ax, ay, width=2, outline="#f4f8fc")
                        if head_on
                        else c.create_line(
                            ax,
                            ay,
                            ax,
                            ay,
                            arrow=tk.LAST,
                            width=max(2, iw * 0.019),
                            fill="#f4f8fc",
                        )
                    )
                    origin = c.create_oval(
                        ax - 2,
                        ay - 2,
                        ax + 2,
                        ay + 2,
                        outline="#293b49",
                        fill="#f4f8fc",
                    )
                    self.arrows.append((glyph, origin, ax, ay, nx, ny, head_on))
                    self.arrow_shadows.append(shadow)
                    if numbers:
                        if side:
                            cy = middle + (site - 2.5) * stride
                            sx = None if legend else x + iw + pad
                            if legend and site % 2 == 0:
                                c.create_rectangle(
                                    x + iw,
                                    cy - stride / 2,
                                    right - 1,
                                    cy + stride / 2,
                                    fill="#192b40",
                                    outline="",
                                )
                        else:
                            cy = h - readings_h + 7 + (site + 0.5) * line
                            sx = (
                                left + 8
                                if small.measure(SHORT_NAMES[site]) + reading_width + 20
                                < cell
                                else None
                            )
                        percent = border = None
                        if side:
                            border = c.create_rectangle(
                                x + iw + 1, cy - stride * .46, right - 2, cy + stride * .46,
                                outline="", width=max(1, round(stride / 22)),
                            )
                            percent = c.create_text(right - pad, cy, anchor="e", fill=TEXT, font=mono)
                        if sx is not None:
                            c.create_text(
                                sx,
                                cy,
                                text=SHORT_NAMES[site],
                                anchor="w",
                                fill=SITE_COLORS[site],
                                font=small,
                            )
                        item = c.create_text(
                            right - (pad if side else 8) - pct_width,
                            cy,
                            anchor="e",
                            fill=TEXT,
                            font=mono,
                        )
                        self.value_items.append((6 * f + site, item, percent, border))
            self.arrow_levels = [-2] * len(self.arrows)
            self.cache = signature
        values = levels or [None] * 30
        for f, (surface, item) in enumerate(self.surfaces):
            finger_values = values[f * 6 : f * 6 + 6]
            zones = self.zones[f]
            if zones and any("visible" in zone for zone in zones):
                finger_values = [
                    value if zone.get("visible", True) else None
                    for value, zone in zip(finger_values, zones)
                ]
            image = surface.paint(finger_values, 1.0)
            if image is not None:
                self.photos[f] = photo_image(image, self.canvas)
                c.itemconfigure(item, image=self.photos[f])
        for i, (glyph, origin, ax, ay, nx, ny, head_on) in enumerate(self.arrows):
            value = values[i]
            finger, site = divmod(i, 6)
            zone = self.zones[finger][site]
            if not zone.get("visible", True):
                value = None
            level = 0 if value is None else round(100 * max(-1.0, min(1.0, value)))
            inverse = level < 0
            state_key = (
                None
                if value is None
                else (
                    level,
                    head_on,
                    bool(zone.get("visible", True)),
                    round(nx, 4),
                    round(ny, 4),
                )
            )
            if state_key == self.arrow_levels[i]:
                continue
            self.arrow_levels[i] = state_key
            c.itemconfigure(origin, state="hidden" if value is None else "normal")
            c.itemconfigure(glyph, state="normal" if level else "hidden")
            c.itemconfigure(
                self.arrow_shadows[i], state="normal" if level else "hidden"
            )
            if not level:
                c.itemconfigure(origin, fill="#96a7bb", outline="#26384a")
                continue
            magnitude = abs(level)
            color = "#48b8ff" if inverse else "#fff1bd"
            if head_on:
                c.itemconfigure(glyph, fill=color if inverse else "", outline=color)
            else:
                c.itemconfigure(glyph, fill=color)
            c.itemconfigure(
                origin,
                state="hidden" if not level or (inverse and head_on) else "normal",
                fill=color,
                outline="#143454" if inverse else "#293b49",
            )
            length = iw * 0.29 * magnitude / 100
            if length < 1:
                c.itemconfigure(glyph, state="hidden")
                c.itemconfigure(self.arrow_shadows[i], state="hidden")
                c.itemconfigure(origin, fill="#96a7bb", outline="#26384a")
                continue
            direction = -1.0 if inverse else 1.0
            if head_on:
                radius = max(3, length * 0.53)
                c.coords(glyph, ax - radius, ay - radius, ax + radius, ay + radius)
                c.coords(
                    self.arrow_shadows[i],
                    ax - radius,
                    ay - radius,
                    ax + radius,
                    ay + radius,
                )
            else:
                endpoint = (ax + direction * nx * length, ay + direction * ny * length)
                c.coords(glyph, ax, ay, *endpoint)
                c.coords(self.arrow_shadows[i], ax, ay, *endpoint)
                head = max(6, min(length * 0.48, iw * 0.11))
                head = min(head, length * 0.55)
                c.itemconfigure(glyph, arrowshape=(head, head * 1.35, head * 0.48))
                c.itemconfigure(
                    self.arrow_shadows[i],
                    arrowshape=(head + 2, (head + 2) * 1.35, head * 0.48 + 1),
                )
        for index, item, percent, border in self.value_items:
            if percent is not None:
                level = signed[index] if signed is not None else None
                color = "#79bdff" if level is not None and level < 0 else TEXT
                c.itemconfigure(percent, text=percent_text(level), fill=color)
                c.itemconfigure(border, outline=touch_border(level))
            value = readings[index] if readings is not None else None
            c.itemconfigure(
                item,
                text="—" if value is None else str(int(value)),
                fill=adc_color(values[index]),
            )
