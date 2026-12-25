"""URDF mesh loading and FK for six measured actuators and passive mimic joints."""

from functools import lru_cache
import math
import xml.etree.ElementTree as ET
import numpy as np
from .render_urdf import ROOT, transform, triangles


@lru_cache(maxsize=4)
def load_model(name):
    return URDFModel(name)


class URDFModel:
    def __init__(self, name):
        self.name = name
        self.root = ET.parse(ROOT / "URDF" / f"ability_hand_{name}.urdf").getroot()
        self.joints = list(self.root.findall("joint"))
        self.by_name = {j.get("name"): j for j in self.joints}
        self.meshes = []
        for link in self.root.findall("link"):
            for visual in link.findall("visual"):
                mesh = visual.find("geometry/mesh")
                if mesh is None:
                    continue
                pts = triangles(ROOT / "URDF" / mesh.get("filename"))
                t = transform(visual.find("origin"))
                self.meshes.append((link.get("name"), pts @ t[:3, :3].T + t[:3, 3]))

    def angles(self, positions):
        given = dict(
            zip(
                [
                    "index_q1",
                    "middle_q1",
                    "ring_q1",
                    "pinky_q1",
                    "thumb_q2",
                    "thumb_q1",
                ],
                np.deg2rad(positions),
            )
        )
        values = {}

        def resolve(name):
            if name in values:
                return values[name]
            j = self.by_name[name]
            m = j.find("mimic")
            v = (
                (
                    resolve(m.get("joint")) * float(m.get("multiplier", "1"))
                    + float(m.get("offset", "0"))
                )
                if m is not None
                else given.get(name, 0.0)
            )
            limit = j.find("limit")
            if limit is not None:
                v = max(
                    float(limit.get("lower", "-inf")),
                    min(float(limit.get("upper", "inf")), v),
                )
            values[name] = v
            return v

        for name in self.by_name:
            resolve(name)
        return values

    def fk(self, positions):
        angles = self.angles(positions)
        matrices = {"base": np.eye(4)}
        pending = self.joints[:]
        while pending:
            rest = []
            for j in pending:
                parent = j.find("parent").get("link")
                child = j.find("child").get("link")
                if parent not in matrices:
                    rest.append(j)
                    continue
                t = transform(j.find("origin"))
                angle = angles[j.get("name")]
                if j.get("type") in ("revolute", "continuous"):
                    axis = j.find("axis")
                    v = (
                        np.array(list(map(float, axis.get("xyz", "1 0 0").split())))
                        if axis is not None
                        else np.array([1.0, 0.0, 0.0])
                    )
                    v /= np.linalg.norm(v)
                    cross = np.array(
                        [[0, -v[2], v[1]], [v[2], 0, -v[0]], [-v[1], v[0], 0.0]]
                    )
                    motion = np.eye(4)
                    motion[:3, :3] = (
                        np.eye(3) * math.cos(angle)
                        + (1 - math.cos(angle)) * np.outer(v, v)
                        + math.sin(angle) * cross
                    )
                    t = t @ motion
                matrices[child] = matrices[parent] @ t
            if len(rest) == len(pending):
                raise ValueError("URDF tree cannot be resolved")
            pending = rest
        return matrices

    def posed_mesh(self, positions):
        matrices = self.fk(positions)
        return np.concatenate(
            [
                points @ matrices[link][:3, :3].T + matrices[link][:3, 3]
                for link, points in self.meshes
            ]
        )

    def fingertip(self, finger):
        joints = [self.by_name[f"fsr{finger * 6 + i}"] for i in range(6)]
        parent = joints[0].find("parent").get("link")
        mesh = np.concatenate(
            [points for link, points in self.meshes if link == parent]
        )
        return mesh, [transform(j.find("origin")) for j in joints]
