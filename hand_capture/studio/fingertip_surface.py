"""A shaded fingertip surface with six continuous, URDF-anchored heat fields."""

import numpy as np
from PIL import Image, ImageChops, ImageFilter


_LEVEL_LUT = [
    bytes(round(gray * level / 127) for gray in range(256)) for level in range(128)
]
_POSITIVE_MASK = bytes([0] + [255] * 255)


class FingertipSurface:
    def __init__(self, source, zones, size, detailed):
        self.size = size
        width = min(size[0], 144)
        height = max(2, round(width * size[1] / size[0]))
        if isinstance(source, Image.Image):
            mesh = source.convert("RGBA").resize(
                (width, height), Image.Resampling.LANCZOS
            )
        else:
            with Image.open(source) as image:
                mesh = image.convert("RGBA").resize(
                    (width, height), Image.Resampling.LANCZOS
                )
        y, x = np.mgrid[:height, :width]
        x = (x + 0.5) / width
        y = (y + 0.5) / height
        alpha = mesh.getchannel("A")
        self.alpha = alpha.filter(ImageFilter.MaxFilter(3)).filter(
            ImageFilter.GaussianBlur(0.5)
        )
        if detailed:
            light = np.asarray(mesh.convert("L"), dtype=float)
        else:
            # Soft side lighting keeps the actual silhouette legible at small sizes.
            light = 98 + 77 * np.exp(-(((x - 0.39) / 0.35) ** 2)) + 15 * (1 - y)
        self.positive = Image.new("RGB", mesh.size, (247, 65, 55))
        self.negative = Image.new("RGB", mesh.size, (54, 154, 245))
        self.zero = Image.new("L", mesh.size)
        self.fields = []
        distances = []
        for zone in zones:
            if not zone.get("visible", True):
                self.fields.append(None)
                continue
            cx, cy = zone["center"]
            rx, ry = zone["radius"]
            distance = ((x - cx) / rx) ** 2 + ((y - cy) / ry) ** 2
            distances.append(distance)
            field = np.exp(-0.85 * distance)
            self.fields.append(Image.fromarray(np.rint(255 * field).astype("uint8")))
        # A fine boundary between nearest sites keeps adjacent unloaded regions
        # distinguishable even when the entire finger has the same force.
        if len(distances) > 1:
            first, second = np.partition(np.stack(distances), 1, axis=0)[:2]
            light = light - 28 * np.exp(-(((second - first) / 0.14) ** 2))
        base = np.stack((light * 0.86, light * 0.97, light * 1.06), axis=-1)
        self.base = Image.fromarray(base.clip(0, 255).astype("uint8"))
        self.key = None

    def paint(self, values, scale):
        key = tuple(
            None
            if v is None
            else round(127 * max(-1.0, min(1.0, v / max(0.001, scale))))
            for v in values
        )
        if key == self.key:
            return None
        self.key = key
        positive = negative = self.zero
        for field, level in zip(self.fields, key):
            if field is not None and level:
                scaled = field.point(_LEVEL_LUT[abs(level)])
                if level > 0:
                    positive = ImageChops.lighter(positive, scaled)
                else:
                    negative = ImageChops.lighter(negative, scaled)
        if negative is self.zero:
            image = Image.composite(self.positive, self.base, positive)
        elif positive is self.zero:
            image = Image.composite(self.negative, self.base, negative)
        else:
            # Pick the stronger signed contribution at overlapping sites.
            stronger_negative = ImageChops.subtract(negative, positive).point(
                _POSITIVE_MASK
            )
            color = Image.composite(self.negative, self.positive, stronger_negative)
            image = Image.composite(
                color, self.base, ImageChops.lighter(positive, negative)
            )
        image.putalpha(self.alpha)
        return image.resize(self.size, Image.Resampling.BILINEAR)
