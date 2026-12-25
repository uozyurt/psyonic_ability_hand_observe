"""Read binary STL meshes and URDF transforms for the live view."""

import math
import struct
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]


def transform(element):
    t = np.eye(4)
    if element is None:
        return t
    xyz = list(map(float, element.get("xyz", "0 0 0").split()))
    # The upstream thumb site-29 origin spells rpy as rrpy in these URDFs.
    r, p, y = map(float, element.get("rpy", element.get("rrpy", "0 0 0")).split())
    cr, sr = math.cos(r), math.sin(r)
    cp, sp = math.cos(p), math.sin(p)
    cy, sy = math.cos(y), math.sin(y)
    t[:3, :3] = [
        [cy * cp, cy * sp * sr - sy * cr, cy * sp * cr + sy * sr],
        [sy * cp, sy * sp * sr + cy * cr, sy * sp * cr - cy * sr],
        [-sp, cp * sr, cp * cr],
    ]
    t[:3, 3] = xyz
    return t


def triangles(path):
    data = path.read_bytes()
    n = struct.unpack_from("<I", data, 80)[0]
    if len(data) != 84 + 50 * n:
        raise ValueError(f"Expected binary STL: {path}")
    return np.frombuffer(
        data,
        dtype=np.dtype(
            [("normal", "<f4", 3), ("vertices", "<f4", (3, 3)), ("attr", "<u2")]
        ),
        offset=84,
        count=n,
    )["vertices"].astype(float)
