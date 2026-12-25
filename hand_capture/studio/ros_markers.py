"""Geometry for the optional PSYONIC ROS 2 reference view (raw UART order)."""

from functools import lru_cache

import numpy as np
from .render_urdf import transform
from .urdf_model import load_model

RAW_TO_FRAME = (4, 2, 5, 1, 0, 3)


@lru_cache(maxsize=4)
def frames(model):
    joints = load_model(model).by_name
    return [
        (joint.find("parent").get("link"), transform(joint.find("origin")))
        for joint in (joints[f"fsr{i}"] for i in range(30))
    ]


def arrow_mesh(model, fk, force_raw, *, normalized=False):
    """Build outward arrows, reversing negative arrowheads at the sensor surface."""
    faces, colors = [], []
    sites = frames(model)
    theta = np.arange(6) * (2 * np.pi / 6)
    radial = np.column_stack((np.cos(theta), np.sin(theta), np.zeros(6)))
    for i, force in enumerate(force_raw):
        if force is None or force == 0:
            continue
        finger, raw = divmod(i, 6)
        parent, site = sites[6 * finger + RAW_TO_FRAME[raw]]
        frame = fk[parent] @ site
        inverse = force < 0
        if normalized:
            # Passive recorder input is a fraction of the available ADC range.
            # Avoid a fixed minimum length that would amplify baseline noise.
            fraction = min(1.0, abs(force))
            length = 0.05 * fraction
            strength = 5.0 * fraction
            if length < 0.0005:
                continue
        else:
            strength = min(5.0, abs(force))
            length = 0.005 + 0.02 * strength
        head = min(0.004, 0.45 * length)
        if inverse:
            # Keep the whole marker outside the mesh, but put its arrowhead at
            # the FSR face to show force opposite to the outward normal.
            start = radial * 0.0009 + [0.0, 0.0, length]
            neck = np.array([0.0, 0.0, head])
            rim = neck + radial * 0.00165
            tip = np.array([0.0, 0.0, 0.0])
        else:
            start = radial * 0.0009
            neck = np.array([0.0, 0.0, length - head])
            rim = neck + radial * 0.00165
            tip = np.array([0.0, 0.0, length])
        shoulder = radial * 0.0009 + neck
        color = (
            (54, 154, 245)
            if inverse
            else (round(70 + 185 * strength / 5), round(210 - 155 * strength / 5), 85)
        )
        for j in range(6):
            k = (j + 1) % 6
            local = np.array(
                [
                    [start[j], start[k], shoulder[k]],
                    [start[j], shoulder[k], shoulder[j]],
                    [rim[j], rim[k], tip],
                ]
            )
            faces.extend(local @ frame[:3, :3].T + frame[:3, 3])
            colors.extend([color] * 3)
    return np.array(faces).reshape(-1, 3, 3), colors
