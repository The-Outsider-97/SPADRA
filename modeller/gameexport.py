"""Export a Modeller model as a game-ready GLB (binary glTF 2.0).

"Send to SPADRA" flattens a model into world-space building elements, which is right for architecture and wrong for a character: a game engine or a rigging tool
needs the parts to stay parts. This writer keeps what they need:

* every object is a node with its own name, its place in the hierarchy and its own origin, so a part turns about the joint it was modelled around;
* every visible body is exported in its object's local space, grouped into one mesh per object with one primitive per material;
* materials keep their colour, opacity and glow; normals are smooth except across edges sharper than ``crease`` degrees;
* lengths become metres and Z-up becomes glTF's Y-up (a model facing -Y faces +Z, glTF's "front").

No third-party packages are needed. Bones and skin weights are not written: the file is meant to be rigged.
"""
from __future__ import annotations

import json
import math
import struct
from array import array
from typing import Any, Sequence

from src.utils.spatial_formats.common import units as U

from . import geom as G
from .errors import ModellerError
from .session import Session

DEFAULT_COLOUR = "#B8B8B8"
CREASE_DEGREES = 50.0


def _axes(p: Sequence[float], k: float = 1.0) -> tuple[float, float, float]:
    """Modeller's Z-up to glTF's Y-up: a proper rotation, so face winding is unchanged."""
    return (p[0] * k, p[2] * k, -p[1] * k)


def _linear(channel: int) -> float:
    c = channel / 255.0
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def _rgb(colour: str) -> list[float]:
    return [round(_linear(int(colour[i:i + 2], 16)), 6) for i in (1, 3, 5)]


def _quaternion(rot_deg: Sequence[float]) -> list[float]:
    """The object's rotation (about x, then y, then z, in Modeller axes) as a glTF quaternion [x, y, z, w] in glTF axes."""
    def axis(i: int, deg: float):
        h = math.radians(deg) / 2
        q = [0.0, 0.0, 0.0, math.cos(h)]
        q[i] = math.sin(h)
        return q

    def times(a, b):
        ax, ay, az, aw = a
        bx, by, bz, bw = b
        return [aw * bx + ax * bw + ay * bz - az * by, aw * by - ax * bz + ay * bw + az * bx, aw * bz + ax * by - ay * bx + az * bw, aw * bw - ax * bx - ay * by - az * bz]
    q = times(axis(2, rot_deg[2]), times(axis(1, rot_deg[1]), axis(0, rot_deg[0])))
    x, y, z = _axes(q[:3])
    return [x, y, z, q[3]]


def _surface(mesh: G.PolyMesh, crease: float, k: float, pos: array, nrm: array, idx: array) -> None:
    """Append one body's triangles. A vertex is split wherever the faces around it meet at more than the crease angle, so hard edges stay hard."""
    normals = {f: mesh.face_normal(f) for f in mesh.f}
    weight = {f: mesh.face_area(f) for f in mesh.f}
    around: dict[str, list[str]] = {}
    for f in mesh.f:
        for loop in mesh.loops(f):
            for v in loop:
                around.setdefault(v, []).append(f)
    limit = math.cos(math.radians(crease))
    made: dict[tuple, int] = {}
    for f in mesh.f:
        for tri in G.triangulate_face(mesh, f):
            for v in tri:
                near = tuple(g for g in around[v] if g == f or G.dot(normals[g], normals[f]) >= limit)
                key = (v, frozenset(near))
                i = made.get(key)
                if i is None:
                    n = [sum(normals[g][c] * weight[g] for g in near) for c in range(3)]
                    size = math.sqrt(sum(c * c for c in n))
                    if size < 1e-300:
                        n, size = list(normals[f]), math.sqrt(sum(c * c for c in normals[f])) or 1.0
                    i = len(pos) // 3
                    pos.extend(_axes(mesh.v[v], k))
                    nrm.extend(_axes([c / size for c in n]))
                    made[key] = i
                idx.append(i)


class _Buffer:
    def __init__(self) -> None:
        self.data = bytearray()
        self.views: list[dict] = []
        self.accessors: list[dict] = []

    def add(self, values: array, component: int, kind: str, target: int, *, bounds: bool = False) -> int:
        while len(self.data) % 4:
            self.data.append(0)
        import sys
        raw = array(values.typecode, values)
        if sys.byteorder == "big":
            raw.byteswap()
        blob = raw.tobytes()
        self.views.append({"buffer": 0, "byteOffset": len(self.data), "byteLength": len(blob), "target": target})
        self.data += blob
        width = 3 if kind == "VEC3" else 1
        acc: dict[str, Any] = {"bufferView": len(self.views) - 1, "componentType": component, "count": len(values) // width, "type": kind}
        if bounds:
            acc["min"] = [min(values[i::3]) for i in range(3)]
            acc["max"] = [max(values[i::3]) for i in range(3)]
        self.accessors.append(acc)
        return len(self.accessors) - 1


def export_glb(S: Session, *, crease: float = CREASE_DEGREES) -> tuple[bytes, dict[str, Any]]:
    """The GLB bytes for the session's committed model, and a summary of what is in them. Hidden objects and bodies are left out."""
    with S.lock:
        d = S.model.d
        k = U.METERS_PER_UNIT[d["unit"]]
        objects = d["objects"]
        children: dict[Any, list[str]] = {}
        for oid, o in objects.items():
            if o["visible"]:
                children.setdefault(o["parent"], []).append(oid)
        buf = _Buffer()
        materials: list[dict] = []
        material_index: dict[Any, int] = {}
        meshes: list[dict] = []
        nodes: list[dict] = []
        taken: set[str] = set()
        warnings: list[str] = []
        triangles = 0

        def material(name: str | None) -> int:
            if name not in material_index:
                spec = (d.get("materials") or {}).get(name) or {}
                opacity = float(spec.get("opacity", 1.0))
                out: dict[str, Any] = {"name": name or "Default", "pbrMetallicRoughness": {"baseColorFactor": _rgb(spec.get("colour") or DEFAULT_COLOUR) + [opacity],
                                       "metallicFactor": 0.0, "roughnessFactor": 0.8}}
                if opacity < 1.0:
                    out["alphaMode"] = "BLEND"
                if spec.get("emissive"):
                    out["emissiveFactor"] = _rgb(spec["emissive"])
                material_index[name] = len(materials)
                materials.append(out)
            return material_index[name]

        def unique(name: str) -> str:
            base = name.strip() or "Object"
            out, n = base, 2
            while out in taken:
                out = "%s_%d" % (base, n)
                n += 1
            taken.add(out)
            return out

        def node(oid: str) -> int:
            nonlocal triangles
            o = objects[oid]
            t = o["transform"]
            out: dict[str, Any] = {"name": unique(o["name"])}
            if any(t["pos"]):
                out["translation"] = list(_axes(t["pos"], k))
            if any(t["rot"]):
                out["rotation"] = _quaternion(t["rot"])
            if list(t["scale"]) != [1.0, 1.0, 1.0]:
                out["scale"] = [t["scale"][0], t["scale"][2], t["scale"][1]]
            groups: dict[Any, tuple[array, array, array]] = {}
            for bid in o["bodies"]:
                b = d["bodies"][bid]
                res = S.state.bodies.get(bid)
                if not b.get("visible", True):
                    continue
                if res is None or not res.mesh.f:
                    warnings.append("%s has no geometry and was left out" % b["name"])
                    continue
                cls = (S.state.reports.get(bid) or {}).get("class")
                if cls and cls != "closed_solid":
                    warnings.append("%s is %s: it was exported as it is, check it in your game engine" % (b["name"], cls.replace("_", " ")))
                g = groups.setdefault(b.get("material") or o.get("material"), (array("f"), array("f"), array("I")))
                _surface(res.mesh, crease, k, *g)
            prims = []
            for name, (pos, nrm, idx) in groups.items():
                if not idx:
                    continue
                triangles += len(idx) // 3
                prims.append({"attributes": {"POSITION": buf.add(pos, 5126, "VEC3", 34962, bounds=True), "NORMAL": buf.add(nrm, 5126, "VEC3", 34962)},
                              "indices": buf.add(idx, 5125, "SCALAR", 34963), "material": material(name), "mode": 4})
            if prims:
                meshes.append({"name": out["name"], "primitives": prims})
                out["mesh"] = len(meshes) - 1
            index = len(nodes)
            nodes.append(out)
            kids = [node(c) for c in children.get(oid, [])]
            if kids:
                out["children"] = kids
            return index

        roots = [node(oid) for oid in children.get(None, [])]
        if not meshes:
            raise ModellerError("there is nothing to export: the model has no visible geometry")
        while len(buf.data) % 4:
            buf.data.append(0)
        doc = {"asset": {"version": "2.0", "generator": "SPADRA Modeller"}, "scene": 0, "scenes": [{"name": d["name"], "nodes": roots}], "nodes": nodes,
               "meshes": meshes, "materials": materials, "accessors": buf.accessors, "bufferViews": buf.views, "buffers": [{"byteLength": len(buf.data)}]}
        text = json.dumps(doc, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")
        text += b" " * (-len(text) % 4)
        total = 12 + 8 + len(text) + 8 + len(buf.data)
        data = b"".join((struct.pack("<4sII", b"glTF", 2, total), struct.pack("<I4s", len(text), b"JSON"), text, struct.pack("<I4s", len(buf.data), b"BIN\0"), bytes(buf.data)))
        return data, {"objects": len(nodes), "meshes": len(meshes), "materials": len(materials), "triangles": triangles, "bytes": len(data), "warnings": warnings}
