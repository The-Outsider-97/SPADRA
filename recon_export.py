"""Files made from a recovered candidate, so the result can leave SPADRA as an editable document instead of only living in an open Modeller model.

* :func:`sgeo_bytes` — an ``.sgeo`` package. It is a normal Modeller file: the authoritative parametric model (parameters ``BaseHeight``, ``Hole<k>Radius`` …, the profile, the
  extrusion and the hole modifiers, or the features of a tree) is stored with the derived mesh, so opening it in Modeller gives the same editable part, not a frozen mesh.
* :func:`sdrw_bytes` — an ``.sdrw`` plan drawing of the part: outline, holes (a through hole solid, a blind hole dashed), centre marks, diameter dimensions and a note that says what
  the drawing is and how far it was checked.

Both are built from the same candidate the person saw, rebuilt on a scratch model (nothing of theirs is touched), and both carry the state (candidate / validated / accepted) and the
evidence in their metadata. Neither claims more than the state says: a candidate is a hypothesis, and the file says so.
"""
from __future__ import annotations

import math
import os
import tempfile
from typing import Any

from .modeller import recon_apply as RA
from .modeller import sgeo_io as IO

STATES = RA.STATES


def _nodes(root: dict):
    """The features of a tree in the order they are built, each with its depth."""
    stack = [(root, 0)]
    while stack:
        n, d = stack.pop(0)
        yield n, d
        stack = [(c, d + 1) for c in n["children"] if c["enabled"]] + stack


def _meta(candidate: dict, state: str | None, evidence: dict | None) -> dict[str, Any]:
    if candidate.get("kind") == "feature_tree":
        root = RA.check_candidate(candidate, candidate.get("unit"))["root"]
        return {"state": state or candidate.get("state", "candidate"), "kind": "feature_tree", "unit": candidate.get("unit"),
                "features": [{"id": n["id"], "role": n["role"], "op": n["op"], "depth": d, "dims": n["dims"], "source_faces": n["source_faces"]} for n, d in _nodes(root)], "evidence": evidence or {}}
    return {"state": state or candidate.get("state", "candidate"), "kind": candidate.get("kind"), "unit": candidate.get("unit"),
            "holes": [{"id": h["id"], "kind": h["kind"], "radius": h["radius"], "depth": h["depth"], "from": h["from"]} for h in candidate.get("holes", [])],
            "bosses": [{"id": b["id"], "radius": b["radius"], "height": b["height"], "from": b["from"]} for b in candidate.get("bosses", [])],
            "evidence": evidence or {}}


def _read(path: str) -> bytes:
    with open(path, "rb") as fh:
        return fh.read()


def sgeo_bytes(candidate: dict, unit: str, *, name: str = "Recovered part", state: str | None = None, evidence: dict | None = None) -> bytes:
    """The candidate as an editable ``.sgeo``. Raises ``ModellerError`` if the candidate cannot be built or is not a valid solid."""
    S, _ = RA.build(candidate, unit)
    S.model.d["name"] = name
    S.meta["reconstruction"] = _meta(candidate, state, evidence)
    doc = IO.build_document(S, info={"reconstruction": S.meta["reconstruction"]})
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "part.sgeo")
        doc.save(path, overwrite=True, force=True)
        return _read(path)


def _sketches(candidate: dict, unit: str, name: str, state: str | None, evidence: dict | None) -> Any:
    """Every feature's own sketch, true lines and arcs in the coordinates of its sketch plane, side by side with its sizes. The frame of each sketch is kept in the entity metadata, so a
    sketch can be placed back in the part."""
    from src.utils.spatial_formats.sdrw.document import DrawingDocument

    from .modeller import brep as BR
    from .modeller import feature as FT
    root = RA.check_candidate(candidate, unit)["root"]
    meta = _meta(candidate, state, evidence)
    d = DrawingDocument.new(name, unit=unit, metadata={"spadra:reconstruction": meta})
    d.define_linetype("recovered_centre", [12.0, -3.0, 0.0, -3.0], description="Centre mark, or the axis of a revolution")
    for layer, colour in (("SKETCH-BASE", "#1f2933"), ("SKETCH-ADD", "#2f7d4f"), ("SKETCH-CUT", "#2677c9"), ("SKETCH-DIMENSIONS", "#7a3a05"), ("SKETCH-NOTES", "#333333")):
        d.add_layer(layer, stroke=colour)
    d.add_layer("SKETCH-CENTRE", stroke="#6b7785", linetype="recovered_centre")
    x = 0.0
    boxes = []
    for n, depth in _nodes(root):
        outer = FT.ring_of(n["sketch"], n["dims"])[0] if n["op"] == "extrude" else n["sketch"]["outer"]
        ring = BR._ring(outer, n["id"])
        pts = [p for sg in ring for p in ([sg[0], sg[1]] if not sg[2] else [(sg[2]["c"][0] + r * math.cos(t), sg[2]["c"][1] + r * math.sin(t)) for r, t in _arc_samples(sg)])]
        boxes.append((n, depth, ring, min(p[0] for p in pts), max(p[0] for p in pts), min(p[1] for p in pts), max(p[1] for p in pts)))
    size = max(max(b[4] - b[3], b[6] - b[5]) for b in boxes)
    th = size * 0.03
    for n, depth, ring, x0, x1, y0, y1 in boxes:
        ox, oy = x - x0, -y0
        layer = "SKETCH-" + n["role"].upper()
        tag = {"spadra:feature": n["id"], "spadra:frame": n["frame"], "spadra:sketch_origin": [ox, oy], "spadra:op": n["op"]}
        for k, sg in enumerate(ring):
            a, b, arc = sg
            opt = {"layer": layer, "name": f"{n['id']}.side{k}", "metadata": tag}
            if arc is None:
                d.add_line([a[0] + ox, a[1] + oy], [b[0] + ox, b[1] + oy], **opt)
                continue
            t0, t1, _, r = BR._arc_angles(sg)
            c = [arc["c"][0] + ox, arc["c"][1] + oy]
            if a == b:
                d.add_circle(c, r, **opt)
                d.add_dimension_diameter(c, [c[0] + r * math.cos(math.pi / 4), c[1] + r * math.sin(math.pi / 4)], layer="SKETCH-DIMENSIONS", text_height=th, precision=3)
            else:
                d.add_arc(c, r, t0, t1, **opt)
                m = (t0 + t1) / 2
                d.add_dimension_radial(c, [c[0] + r * math.cos(m), c[1] + r * math.sin(m)], layer="SKETCH-DIMENSIONS", text_height=th, precision=3)
        if n["op"] == "revolve":
            d.add_line([ox, y0 + oy - th], [ox, y1 + oy + th], layer="SKETCH-CENTRE", name=n["id"] + ".axis")
        if n["sketch"]["shape"] == "rectangle":
            d.add_dimension_linear([x0 + ox, y0 + oy], [x1 + ox, y0 + oy], [x0 + ox, y0 + oy - 2 * th], layer="SKETCH-DIMENSIONS", text_height=th, precision=3)
            d.add_dimension_linear([x0 + ox, y0 + oy], [x0 + ox, y1 + oy], [x0 + ox - 2 * th, y0 + oy], angle=math.pi / 2, layer="SKETCH-DIMENSIONS", text_height=th, precision=3)
        what = {"base": "base", "add": "added", "cut": "cut away"}[n["role"]]
        how = f"extruded {n['dims']['height']:.3f} {unit}" if n["op"] == "extrude" else f"turned {n['dims']['angle']:.3f} degrees"
        d.add_text([x, -5 * th], f"{n['id']} ({what}), {how}", th, valign="top", layer="SKETCH-NOTES")
        x += (x1 - x0) + max(6 * th, size * 0.25)
    d.add_text([0.0, -9 * th], f"{name}: {meta['state']}. The sketches of {len(boxes)} feature(s) that give this shape, each in its own sketch plane.\nA recovered hypothesis: the same shape is not proof of "
               "how the part was made.", th, valign="top", layer="SKETCH-NOTES")
    return d


def _arc_samples(sg: tuple) -> list[tuple[float, float]]:
    from .modeller import brep as BR
    t0, t1, _, r = BR._arc_angles(sg)
    return [(r, t0 + (t1 - t0) * k / 48) for k in range(49)]


def sdrw_bytes(candidate: dict, unit: str, *, name: str = "Recovered part", state: str | None = None, evidence: dict | None = None) -> bytes:
    """A drawing of the candidate in its own unit: the plan of a plate with its holes, or the sketch of every feature of a tree. The candidate is checked first (the same rules as when it is
    built)."""
    from src.utils.spatial_formats.sdrw.document import DrawingDocument
    if candidate.get("kind") == "feature_tree":
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "part.sdrw")
            _sketches(candidate, unit, name, state, evidence).save(path, overwrite=True, force=True)
            return _read(path)
    RA.check_candidate(candidate, unit)
    outline = [[float(p[0]), float(p[1])] for p in candidate["base"]["outline"]]
    holes = candidate.get("holes", [])
    meta = _meta(candidate, state, evidence)
    d = DrawingDocument.new(name, unit=unit, metadata={"spadra:reconstruction": meta})
    d.define_linetype("recovered_blind", [6.0, -3.0], description="Blind hole: it does not go through the part")
    d.define_linetype("recovered_centre", [12.0, -3.0, 0.0, -3.0], description="Centre mark")
    d.add_layer("RECOVERED-OUTLINE", stroke="#1f2933")
    d.add_layer("RECOVERED-HOLES", stroke="#2677c9")
    d.add_layer("RECOVERED-BLIND", stroke="#2677c9", linetype="recovered_blind")
    d.add_layer("RECOVERED-BOSSES", stroke="#2f7d4f")
    d.add_layer("RECOVERED-CENTRE", stroke="#6b7785", linetype="recovered_centre")
    d.add_layer("RECOVERED-DIMENSIONS", stroke="#7a3a05")
    d.add_layer("RECOVERED-NOTES", stroke="#333333")
    d.add_polygon(outline, layer="RECOVERED-OUTLINE")
    xs = [p[0] for p in outline]
    ys = [p[1] for p in outline]
    size = max(max(xs) - min(xs), max(ys) - min(ys))
    mark = max(size * 0.015, 1e-9)
    for h in holes:
        c = [float(h["center"][0]), float(h["center"][1])]
        r = float(h["radius"])
        d.add_circle(c, r, layer="RECOVERED-BLIND" if h["kind"] == "blind" else "RECOVERED-HOLES", name=h["id"])
        arm = r + mark
        d.add_line([c[0] - arm, c[1]], [c[0] + arm, c[1]], layer="RECOVERED-CENTRE")
        d.add_line([c[0], c[1] - arm], [c[0], c[1] + arm], layer="RECOVERED-CENTRE")
        d.add_dimension_diameter(c, [c[0] + r * math.cos(math.radians(45)), c[1] + r * math.sin(math.radians(45))], layer="RECOVERED-DIMENSIONS",
                                 text_height=max(size * 0.03, 1e-9), precision=3)
    bosses = candidate.get("bosses", [])
    for b in bosses:                                                                       # a boss stands on a cap: its circle is drawn in its own layer
        c = [float(b["center"][0]), float(b["center"][1])]
        r = float(b["radius"])
        d.add_circle(c, r, layer="RECOVERED-BOSSES", name=b["id"])
        arm = r + mark
        d.add_line([c[0] - arm, c[1]], [c[0] + arm, c[1]], layer="RECOVERED-CENTRE")
        d.add_line([c[0], c[1] - arm], [c[0], c[1] + arm], layer="RECOVERED-CENTRE")
        d.add_dimension_diameter(c, [c[0] + r * math.cos(math.radians(45)), c[1] + r * math.sin(math.radians(45))], layer="RECOVERED-DIMENSIONS", text_height=max(size * 0.03, 1e-9), precision=3)
    height = float(candidate["base"]["height"])
    lines = [f"{name}: {meta['state']}", f"Extruded {height:.3f} {unit} from this outline; {len(holes)} hole(s), {len(bosses)} boss(es).",
             "A recovered hypothesis: the same shape is not proof of how the part was made."]
    for h in holes:
        lines.append(f"{h['id']}: diameter {2 * float(h['radius']):.3f} {unit}, " + ("through" if h["kind"] == "through" else f"blind, {float(h['depth']):.3f} {unit} deep from the {h['from']}"))
    for b in bosses:
        lines.append(f"{b['id']}: diameter {2 * float(b['radius']):.3f} {unit}, stands {float(b['height']):.3f} {unit} above the {b['from']} face")
    d.add_text([min(xs), min(ys) - size * 0.12], "\n".join(lines), max(size * 0.025, 1e-9), valign="top", layer="RECOVERED-NOTES")
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "part.sdrw")
        d.save(path, overwrite=True, force=True)
        return _read(path)
