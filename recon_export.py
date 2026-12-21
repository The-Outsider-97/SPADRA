"""Files made from a recovered candidate, so the result can leave SPADRA as an editable document instead of only living in an open Modeller model.

* :func:`sgeo_bytes` — an ``.sgeo`` package. It is a normal Modeller file: the authoritative parametric model (parameters ``BaseHeight``, ``Hole<k>Radius`` …, the profile, the
  extrusion and the hole modifiers) is stored with the derived mesh, so opening it in Modeller gives the same editable part, not a frozen mesh.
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


def _meta(candidate: dict, state: str | None, evidence: dict | None) -> dict[str, Any]:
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


def sdrw_bytes(candidate: dict, unit: str, *, name: str = "Recovered part", state: str | None = None, evidence: dict | None = None) -> bytes:
    """A plan drawing of the candidate's footprint with its holes, in the candidate's unit. The candidate is checked first (the same rules as when it is built)."""
    from src.utils.spatial_formats.sdrw.document import DrawingDocument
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
