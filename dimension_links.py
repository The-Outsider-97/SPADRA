"""Associative dimensions: a dimension on a floor plan is tied to the model it measures, and the tie works both ways.

**Model drives dimension.** A dimension point placed on a wall face, a wall's centre line or end corner, a column's centre, a grid line or a reference line remembers
*which element, how far along it and which face* (``spadra:anchors``), not just where that was. Whenever a command changes the model - a layer added to the wall, the
wall made thicker, stretched, moved, a level or a formula that moves it - the dimension is brought up to date inside that same command, so the number it shows is
the number the plan shows and one Undo puts the model and its dimensions back together.

* A point that is not on anything stays exactly where the person put it (an *independent* point). Nothing is linked by guesswork: a point is linked only when it lies on
  a face, centre line, corner or centre to within :data:`TOLERANCE_MM`, and the person can cycle through the competing candidates (:func:`candidates`) or pick the
  independent point instead.
* A person who drags a dimension's grip away from the geometry has changed the point: the link is let go (and made again only if it lands on something).
* If the element is deleted the reference is **lost**: the dimension keeps its last position, says so (a warning in its text and ``state: "invalid"``) and is never
  re-attached by itself. Choosing a new reference (``reassociate``) is the only way back. An element that is merely *hidden by the plan's view range* is not lost.
* The dimension line keeps its distance: a single dimension's line moves by the average of what its two points moved; a chain's lines stay where they were put.

**Dimension drives model.** Giving an editable dimension a new value changes the model through the owning element's own edit (a wall is translated or has its end
stretched or its thickness changed, a column or grid moves), never by touching generated meshes. :func:`plan_value` computes what would move *without changing
anything*; :func:`drive` applies it, all inside one command, and refuses (the command rolls back) when the result is not exactly the value asked for.

Three mechanisms are kept apart, as in Revit:

=================  =======================================================================================================================
reference anchor   ``dim["anchor"]``: which side (0 = first reference, 1 = second) stays where it is when the value is edited. Not a constraint.
dimension lock     ``dim["locked"]`` with ``dim["value"]``: a persistent distance constraint, enforced after every model command (:func:`enforce`).
element pin        the element's own ``pinned`` flag: the element is never moved by a dimension (this module only *reads* it).
=================  =======================================================================================================================

Chains are ordinary dimension entities (``linear``, so witness points on different faces share one dimension line) that carry ``chain`` / ``index`` and share their
references; ``overall`` is derived from the first and last reference. EQ is a persistent equal-spacing constraint over consecutive segments of one chain, enforced the
same way as a lock, with the outer references fixed. Locks and EQ are solved by moving the owning elements with their own edits; there is no second solver: when a
set of them cannot be satisfied together the command is refused and rolled back with the dimensions named.
"""
from __future__ import annotations

import math
from typing import Any, Mapping, Sequence

from ..tools.errors import BadRequest, Conflict, NotFound
from ..tools.validation import new_id
from . import elements as E

KEY = "spadra:anchors"
DIM = "spadra:dim"
TOLERANCE_MM = 1.0                           # how close to a face a point must be to count as on it
VERIFY_TOL = 1e-6                            # drawing units: a driven, locked or equalised distance must be met to this
ANGLE_TOL = 1e-3                             # how parallel / square a dimension must be to a wall to move it by that dimension
AXIS_CATEGORIES = ("wall", "grid", "reference_line")
SUPPORTED = ("aligned", "linear")            # the dimension types that associate
WARN_TEXT = "⚠ <>"                      # what a dimension with a lost reference shows
EQ_TEXT = "EQ"
MAX_PASSES = 3


def _unit_mm(project: Any) -> float:
    from .project import MM_PER
    return MM_PER[project.manifest["unit"]]


def _metres(project: Any) -> float:
    """Metres per drawing unit."""
    return _unit_mm(project) / 1000.0


# ----------------------------------------------------------------------------------------------------------------------------------------- frames
def _frames(project: Any, view_id: str) -> dict[str, dict[str, Any]]:
    """Everything in this plan a dimension can attach to, in drawing units: walls, grids and reference lines (an axis, a unit vector along it and its normal, and the
    offsets of the two faces) and columns (a centre)."""
    out: dict[str, dict[str, Any]] = {}
    for item in project.plan_overlay(view_id):
        cat, axis = item.get("category"), item.get("axis")
        if cat in AXIS_CATEGORIES and axis:
            a, b = axis["a"], axis["b"]
            length = math.dist(a, b)
            if length < 1e-9:
                continue
            ux, uy = (b[0] - a[0]) / length, (b[1] - a[1]) / length
            nx, ny = -uy, ux
            polygon = item.get("polygon") or []
            if cat == "wall":
                offsets = [(q[0] - a[0]) * nx + (q[1] - a[1]) * ny for q in polygon] or [axis["thickness"] / 2, -axis["thickness"] / 2]
            else:
                offsets = [0.0]                                    # a grid or a reference line has no faces: its line is the only reference
            out[item["id"]] = {"kind": "axis", "cat": cat, "a": a, "b": b, "u": (ux, uy), "n": (nx, ny), "length": length, "hi": max(offsets), "lo": min(offsets),
                               "thickness": float(axis["thickness"]) if cat == "wall" else 0.0, "polygon": polygon, "name": item.get("name") or cat.title()}
        elif cat == "column" and item.get("polygon"):
            poly = item["polygon"]
            out[item["id"]] = {"kind": "point", "cat": "column", "centre": [sum(q[0] for q in poly) / len(poly), sum(q[1] for q in poly) / len(poly)],
                               "polygon": poly, "name": item.get("name") or "Column"}
    return out


def _eid(anchor: Mapping[str, Any]) -> str | None:
    return anchor.get("element") or anchor.get("wall")


def _anchor_dict(eid: str, f: Mapping[str, Any], point: Sequence[float], t: float | None = None, face: int = 0) -> dict[str, Any]:
    if f["kind"] == "point":
        return {"element": eid, "point": True, "at": [point[0], point[1]]}
    return {("wall" if f["cat"] == "wall" else "element"): eid, "t": t, "face": face, "at": [point[0], point[1]]}


def _candidates(point: Sequence[float], frames: Mapping[str, Mapping[str, Any]], tol: float) -> list[dict[str, Any]]:
    """Every element feature this point lies on (within ``tol``), nearest first. Faces come before the centre line when they are equally near."""
    found: list[tuple[float, int, dict[str, Any]]] = []
    for eid, f in frames.items():
        if f["kind"] == "point":
            gap = math.dist(point, f["centre"])
            if gap <= tol:
                found.append((gap, 0, _anchor_dict(eid, f, point)))
            continue
        dx, dy = point[0] - f["a"][0], point[1] - f["a"][1]
        along = dx * f["u"][0] + dy * f["u"][1]
        off = dx * f["n"][0] + dy * f["n"][1]
        if not -f["thickness"] <= along <= f["length"] + f["thickness"]:         # a mitred corner lies a little beyond the centre line's end
            continue
        faces = ((1, f["hi"]), (-1, f["lo"]), (0, 0.0)) if f["hi"] - f["lo"] > 1e-9 else ((0, 0.0),)
        for rank, (face, wanted) in enumerate(faces, 1):
            gap = abs(off - wanted)
            if gap <= tol:
                found.append((gap, rank, _anchor_dict(eid, f, point, along / f["length"], face)))
    found.sort(key=lambda item: (round(item[0], 9), item[1]))
    return [anchor for _, _, anchor in found]


def _anchor_for(point: Sequence[float], frames: Mapping[str, Mapping[str, Any]], tol: float) -> dict[str, Any] | None:
    """The element feature this point lies on, or None."""
    found = _candidates(point, frames, tol)
    return found[0] if found else None


def _resolve(anchor: Mapping[str, Any], frames: Mapping[str, Mapping[str, Any]], tol: float) -> list[float] | None:
    """Where the anchored point is now, or None when the element is not in this plan (deleted, or hidden by the plan's range)."""
    if anchor.get("free"):
        return [float(anchor["at"][0]), float(anchor["at"][1])]
    f = frames.get(_eid(anchor) or "")
    if f is None:
        return None
    if f["kind"] == "point":
        return [f["centre"][0], f["centre"][1]]
    off = f["hi"] if anchor["face"] > 0 else f["lo"] if anchor["face"] < 0 else 0.0
    t = float(anchor["t"]) * f["length"]
    target = [f["a"][0] + f["u"][0] * t + f["n"][0] * off, f["a"][1] + f["u"][1] * t + f["n"][1] * off]
    # At a joined corner the face ends where the walls meet: take the polygon's own corner when one is close.
    near = [q for q in f["polygon"] if math.dist(q, target) <= 0.75 * f["thickness"]
            and abs((q[0] - f["a"][0]) * f["n"][0] + (q[1] - f["a"][1]) * f["n"][1] - off) <= tol]
    if near:
        return list(min(near, key=lambda q: math.dist(q, target)))
    return target


def _kind(anchor: Mapping[str, Any] | None, frames: Mapping[str, Mapping[str, Any]], tol: float) -> tuple[str, str | None]:
    """What a reference is: ``free`` / ``lost`` / ``hidden`` / ``centre`` (a column's) / ``corner`` (an end of an element, with ``start`` or ``end``) / ``face`` / ``axis``."""
    if not anchor or anchor.get("free"):
        return "free", None
    if anchor.get("lost"):
        return "lost", None
    f = frames.get(_eid(anchor) or "")
    if f is None:
        return "hidden", None
    if f["kind"] == "point":
        return "centre", None
    along = float(anchor["t"]) * f["length"]
    at_end = "start" if abs(along) <= max(tol, 1e-9) else "end" if abs(along - f["length"]) <= max(tol, 1e-9) else None
    point = _resolve(anchor, frames, tol) or anchor["at"]
    if at_end is None and f["cat"] == "wall":
        if any(math.dist(q, point) <= tol for q in f["polygon"]):
            at_end = "start" if along < f["length"] / 2 else "end"          # a mitred corner: the polygon's own corner near that end
    if at_end:
        return "corner", at_end
    return ("axis" if anchor["face"] == 0 else "face"), None


# --------------------------------------------------------------------------------------------------------------------------------- entity access
def _dimensions(doc: Any) -> list[str]:
    return [eid for eid in E.all_ids(doc, kind="dimension") if doc.get(eid)["geometry"].get("dim_type") in SUPPORTED]


def _plans_with_dimensions(project: Any) -> list[tuple[str, Any, list[str]]]:
    out = []
    live = {v["id"]: v for v in project.manifest["views"]}
    for vid, doc in project.drawings.items():
        view = live.get(vid)
        if view is None or view["kind"] != "plan" or not view.get("level_id"):
            continue
        ids = _dimensions(doc)
        if ids:
            out.append((vid, doc, ids))
    return out


def _anchors_of(ent: Mapping[str, Any]) -> list[Any]:
    stored = ent.get("metadata", {}).get(KEY)
    return list(stored) if isinstance(stored, list) and len(stored) == 2 else [None, None]


def _dim_of(ent: Mapping[str, Any]) -> dict[str, Any]:
    """The dimension's own settings, with defaults for a dimension drawn before they existed."""
    stored = ent.get("metadata", {}).get(DIM)
    base = {"mode": "editable", "anchor": None, "locked": False, "value": None, "chain": None, "index": None, "role": None, "eq": None, "eq_show": False, "auto_text": None}
    if isinstance(stored, dict):
        base.update(stored)
    return base


def _save_dim(doc: Any, eid: str, dim: Mapping[str, Any]) -> None:
    doc.attach_semantics(eid, {"dim": dict(dim)}, namespace="spadra")


def _save_anchors(doc: Any, eid: str, anchors: Sequence[Any]) -> None:
    doc.attach_semantics(eid, {"anchors": list(anchors)}, namespace="spadra")


def _direction(g: Mapping[str, Any], p1: Sequence[float], p2: Sequence[float]) -> tuple[float, float]:
    """The unit vector the dimension measures along, pointing from the first reference to the second."""
    if g.get("dim_type") == "linear":
        th = float(g.get("angle", 0.0))
        d = (0.0 if abs(math.cos(th)) < 1e-12 else math.cos(th), 0.0 if abs(math.sin(th)) < 1e-12 else math.sin(th))     # a quarter turn is exactly vertical
        return d if (p2[0] - p1[0]) * d[0] + (p2[1] - p1[1]) * d[1] >= 0 else (-d[0], -d[1])
    length = math.dist(p1, p2)
    return ((p2[0] - p1[0]) / length, (p2[1] - p1[1]) / length) if length > 1e-12 else (1.0, 0.0)


def _measure(g: Mapping[str, Any], p1: Sequence[float], p2: Sequence[float]) -> float:
    d = _direction(g, p1, p2)
    return (p2[0] - p1[0]) * d[0] + (p2[1] - p1[1]) * d[1]


def _points_now(frames: Mapping[str, Mapping[str, Any]], g: Mapping[str, Any], anchors: Sequence[Any], tol: float) -> list[list[float]]:
    """Where the two references are in the model now (a reference that cannot be resolved keeps its stored point)."""
    out = []
    for key, anchor in zip(("p1", "p2"), anchors):
        stored = [float(g[key][0]), float(g[key][1])]
        resolved = _resolve(anchor, frames, tol) if isinstance(anchor, dict) and not anchor.get("lost") else None
        out.append(resolved if resolved is not None else stored)
    return out


def _before(project: Any) -> dict[str, list[list[float]]]:
    return project.__dict__.setdefault("_dim_before", {})


# ---------------------------------------------------------------------------------------------------------------------------- following the model
def sync(project: Any) -> int:
    """Link dimension points that lie on an element (those not linked yet) and move the linked ones with the element. Returns how many dimensions changed.
    Called inside the command that changed the model."""
    return _run(project, move=True)


def bind(project: Any) -> int:
    """Only link: used before a command changes the model, so that dimensions drawn earlier follow the change that command makes. It also remembers where the
    references of every locked or equalised dimension were, so that afterwards :func:`enforce` can tell which side a command moved."""
    before = _before(project)
    before.clear()
    return _run(project, move=False)


def _auto_text(g: Mapping[str, Any], dim: dict[str, Any], lost: bool, equal: bool | None) -> tuple[Mapping[str, Any], bool]:
    """The text override this dimension should carry (a warning, or EQ) without touching an override the person typed. ``equal`` is None when the
    segments of an EQ group have not been compared yet: the EQ text is then left as it is."""
    if equal is None:
        wanted = WARN_TEXT if lost else (EQ_TEXT if dim.get("auto_text") == EQ_TEXT else None)
    else:
        wanted = WARN_TEXT if lost else EQ_TEXT if (dim.get("eq") and dim.get("eq_show") and equal) else None
    current = g.get("text")
    mine = dim.get("auto_text")
    if wanted == current and (wanted is None or mine == wanted):
        return g, False
    if current is not None and mine != current:                         # the person's own text: left alone
        return g, False
    out = dict(g)
    if wanted is None:
        out.pop("text", None)
        dim["auto_text"] = None
    else:
        out["text"] = wanted
        dim["auto_text"] = wanted
    return out, True


def _run(project: Any, move: bool) -> int:
    changed = 0
    tol = TOLERANCE_MM / _unit_mm(project)
    before = _before(project)
    for vid, doc, ids in _plans_with_dimensions(project):
        frames = _frames(project, vid)
        pending: list[dict[str, Any]] = []                                          # every dimension of this drawing that changes: written in ONE revision
        for eid in ids:
            ent = doc.get(eid)
            g = dict(ent["geometry"])
            dim = _dim_of(ent)
            anchors = _anchors_of(ent)
            old_points = [list(g["p1"]), list(g["p2"])]
            if not move and (dim["locked"] or dim["eq"]):
                before[eid] = [list(old_points[0]), list(old_points[1])]
            new_anchors, new_points = [], []
            for point, anchor in zip(old_points, anchors):
                if isinstance(anchor, dict) and math.dist(anchor.get("at", [math.inf, math.inf]), point) <= 1e-6:
                    if anchor.get("free"):
                        new_anchors.append(anchor)
                        new_points.append(point)
                        continue
                    resolved = _resolve(anchor, frames, tol) if move else point            # still the point the link made: it follows its element
                    if resolved is not None and math.dist(resolved, point) <= 1e-9:                # nothing moved: leave the stored values as they are (no write)
                        new_anchors.append(anchor)
                        new_points.append(point)
                    elif resolved is not None:
                        new_anchors.append({**anchor, "at": resolved})
                        new_points.append(resolved)
                    elif move and not E.alive(project, _eid(anchor) or ""):                   # the element is gone: the reference is lost and says so
                        new_anchors.append({**anchor, "lost": True})
                        new_points.append(point)
                    else:                                                                       # not in this plan (hidden by its range): untouched, not lost
                        new_anchors.append(anchor)
                        new_points.append(point)
                else:                                                                       # new, or moved by a person: look for an element again
                    new_anchors.append(_anchor_for(point, frames, tol) if frames else None)
                    new_points.append(point)
            lost = any(isinstance(a, dict) and a.get("lost") for a in new_anchors)
            moved = [math.dist(o, n) > 1e-9 for o, n in zip(old_points, new_points)]
            g2 = dict(g)
            if any(moved):
                g2["p1"], g2["p2"] = [float(x) for x in new_points[0]], [float(x) for x in new_points[1]]
                if dim["chain"] is None:
                    shift = [sum(n[i] - o[i] for o, n in zip(old_points, new_points)) / 2 for i in (0, 1)]
                    g2["dimline_point"] = [g["dimline_point"][0] + shift[0], g["dimline_point"][1] + shift[1]]
            dim2 = dict(dim)
            g2, text_changed = _auto_text(g2, dim2, lost, None) if move else (g2, False)       # EQ is decided across the whole group in _finish_chains
            if not any(moved) and new_anchors == anchors and not text_changed:
                continue
            project.touch(f"drawing:{vid}")
            md = dict(ent.get("metadata") or {})                                    # one write for everything that changed: each write re-validates the drawing
            if new_anchors != anchors:
                md[KEY] = list(new_anchors)
            if dim2 != dim:
                md[DIM] = dict(dim2)
            pending.append({"op": "update", "id": eid, "value": {"geometry": g2, "metadata": md}})
            changed += 1
        if pending:
            doc.apply(pending)
    if move:
        changed += _finish_chains(project)
    return changed


def reverse_wall(project: Any, oid: str) -> None:
    """The wall's path was reversed without moving it: references to it must keep naming the same physical face and place (the two faces and ends swap names)."""
    for vid, doc, ids in _plans_with_dimensions(project):
        pending = []
        for eid in ids:
            ent = doc.get(eid)
            anchors = _anchors_of(ent)
            turned = [{**a, "t": 1.0 - float(a["t"]), "face": -int(a["face"])} if isinstance(a, dict) and _eid(a) == oid and a.get("t") is not None else a
                      for a in anchors]
            if turned != anchors:
                pending.append({"op": "update", "id": eid, "value": {"geometry": dict(ent["geometry"]), "metadata": {**(ent.get("metadata") or {}), KEY: turned}}})
        if pending:
            project.touch(f"drawing:{vid}")
            doc.apply(pending)


def _chain_members(doc: Any, ids: Sequence[str]) -> dict[str, list[tuple[int, str]]]:
    """chain id -> its segments' (index, entity id) in order; the overall dimension is returned under ``"<id>#overall"``."""
    out: dict[str, list[tuple[int, str]]] = {}
    for eid in ids:
        dim = _dim_of(doc.get(eid))
        if dim["chain"] is None:
            continue
        key = dim["chain"] + ("#overall" if dim["role"] == "overall" else "")
        out.setdefault(key, []).append((int(dim["index"] or 0), eid))
    for members in out.values():
        members.sort()
    return out


def _finish_chains(project: Any) -> int:
    """Keep every chain's overall dimension derived from its first and last reference, and every EQ display honest (EQ is shown only while the values are equal)."""
    changed = 0
    for vid, doc, ids in _plans_with_dimensions(project):
        members = _chain_members(doc, ids)
        for key, overall in [(k, v) for k, v in members.items() if k.endswith("#overall")]:
            segments = members.get(key[:-8])
            if not segments:
                continue
            first, last = doc.get(segments[0][1])["geometry"], doc.get(segments[-1][1])["geometry"]
            oid = overall[0][1]
            g = dict(doc.get(oid)["geometry"])
            want = (list(first["p1"]), list(last["p2"]))
            want_anchors = [_anchors_of(doc.get(segments[0][1]))[0], _anchors_of(doc.get(segments[-1][1]))[1]]
            if g["p1"] != want[0] or g["p2"] != want[1] or _anchors_of(doc.get(oid)) != want_anchors:
                g["p1"], g["p2"] = want
                project.touch(f"drawing:{vid}")
                doc.update(oid, geometry=g)
                _save_anchors(doc, oid, want_anchors)
                changed += 1
        for key, segments in members.items():
            if key.endswith("#overall"):
                continue
            groups: dict[str, list[str]] = {}
            for _, eid in segments:
                gid = _dim_of(doc.get(eid))["eq"]
                if gid:
                    groups.setdefault(gid, []).append(eid)
            for gid, eids in groups.items():
                values = [_measure(doc.get(e)["geometry"], doc.get(e)["geometry"]["p1"], doc.get(e)["geometry"]["p2"]) for e in eids]
                equal = max(values) - min(values) <= VERIFY_TOL
                for eid in eids:
                    ent = doc.get(eid)
                    dim = _dim_of(ent)
                    g, text_changed = _auto_text(ent["geometry"], dim, bool(any(isinstance(a, dict) and a.get("lost") for a in _anchors_of(ent))), equal)
                    if text_changed:
                        project.touch(f"drawing:{vid}")
                        doc.update(eid, geometry=dict(g))
                        _save_dim(doc, eid, dim)
                        changed += 1
    return changed


# ---------------------------------------------------------------------------------------------------------------------------------- describing
def _ref_info(project: Any, frames: Mapping[str, Mapping[str, Any]], anchor: Mapping[str, Any] | None, point: Sequence[float], tol: float) -> dict[str, Any]:
    """What one reference of a dimension is and whether a dimension may move it."""
    kind, end = _kind(anchor, frames, tol)
    info: dict[str, Any] = {"kind": kind, "end": end, "element": None, "name": None, "point": [point[0], point[1]], "movable": False, "why": None}
    if kind == "free":
        info["why"] = "it is an independent point, not tied to any element"
        info["label"] = "Independent point"
        return info
    eid = _eid(anchor or {})
    info["element"] = eid
    if kind == "lost":
        info["why"] = "its element was deleted"
        info["label"] = "Lost reference"
        return info
    f = frames.get(eid or "")
    if f is None:
        info["why"] = "its element is not shown in this plan's view range"
        info["label"] = "Hidden reference"
        return info
    info["name"], info["cat"] = f["name"], f["cat"]
    info["label"] = {"centre": f"{f['name']} centre", "corner": f"{f['name']} {'start' if end == 'start' else 'end'} corner",
                     "face": f"{f['name']} face", "axis": f"{f['name']} centre line"}[kind]
    if E.m(E.meta_of(project, eid), "pinned"):
        info["why"] = f"{f['name']} is pinned"
    else:
        info["movable"] = True
    return info


def describe(project: Any, vid: str, eid: str, frames: Mapping[str, Mapping[str, Any]] | None = None) -> dict[str, Any]:
    """Everything a viewport or the Properties panel needs to show about one dimension: its kind, references, which side stays, what would move, and why not."""
    doc = project.drawing(vid)
    ent = doc.get(eid)
    g, dim, anchors = ent["geometry"], _dim_of(ent), _anchors_of(ent)
    if g.get("dim_type") not in SUPPORTED:
        return {"id": eid, "kind": "unsupported", "message": "only linear and aligned dimensions associate with the model"}
    tol = TOLERANCE_MM / _unit_mm(project)
    frames = _frames(project, vid) if frames is None else frames
    points = _points_now(frames, g, anchors, tol)
    refs = [_ref_info(project, frames, a, p, tol) for a, p in zip(anchors, points)]
    value = _measure(g, points[0], points[1])
    lost = [r for r in refs if r["kind"] == "lost"]
    if lost:
        kind = "invalid"
    elif all(r["kind"] == "free" for r in refs):
        kind = "independent"
    elif dim["locked"]:
        kind = "driving"
    elif dim["mode"] == "reference":
        kind = "reference"
    else:
        kind = "editable"
    out: dict[str, Any] = {"id": eid, "kind": kind, "mode": dim["mode"], "locked": bool(dim["locked"]), "locked_value": dim["value"], "anchor": dim["anchor"], "value": value,
                           "refs": refs, "chain": dim["chain"], "index": dim["index"], "role": dim["role"], "eq": dim["eq"], "eq_show": bool(dim["eq_show"]),
                           "orientation": "aligned" if g["dim_type"] == "aligned" else "horizontal" if abs(math.sin(float(g.get("angle", 0.0)))) < 1e-9
                           else "vertical" if abs(math.cos(float(g.get("angle", 0.0)))) < 1e-9 else "angled"}
    if kind in ("editable", "driving", "reference"):
        try:
            plan = _plan(project, vid, eid, value, None, ignore_lock=True, ignore_mode=True, frames=frames)
        except BadRequest as error:
            plan = {"ok": False, "reason": str(error)}
        out["stationary"], out["movable"], out["blocked"] = plan.get("stationary"), plan.get("movable"), None if plan.get("ok") else plan.get("reason")
    elif kind == "invalid":
        out["blocked"] = "a reference is lost: " + "; ".join(r["label"] for r in lost) + " — pick a new reference for it"
    else:
        out["blocked"] = "this measurement is not tied to any element"
    return out


# ---------------------------------------------------------------------------------------------------------------------------------------- planning
def _unit(v: Sequence[float]) -> tuple[float, float]:
    n = math.hypot(v[0], v[1])
    return (v[0] / n, v[1] / n) if n > 1e-15 else (0.0, 0.0)


def _move_steps(project: Any, frames: Mapping[str, Mapping[str, Any]], ref: Mapping[str, Any], v: Sequence[float], other: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The edits of the owning element that move this reference by ``v`` (drawing units). Raises ``BadRequest`` with the reason when no honest edit does."""
    if not ref["movable"]:
        raise BadRequest(f"{ref.get('label') or 'This reference'} cannot move: {ref['why']}")
    eid, f, kind, f_m = ref["element"], frames[ref["element"]], ref["kind"], _metres(project)
    if abs(v[0]) < 1e-12 and abs(v[1]) < 1e-12:
        return []
    u = _unit(v)
    if kind == "centre":
        return [{"op": "translate", "id": eid, "name": f["name"], "dx": v[0], "dy": v[1]}]
    axis_dot = abs(u[0] * f["u"][0] + u[1] * f["u"][1])
    square = abs(u[0] * f["n"][0] + u[1] * f["n"][1])
    along, across = axis_dot >= 1 - ANGLE_TOL, square >= 1 - ANGLE_TOL
    if f["cat"] != "wall":
        if along:
            raise BadRequest(f"{f['name']} lies along this dimension: moving it that way changes nothing")
        return [{"op": "translate", "id": eid, "name": f["name"], "dx": v[0], "dy": v[1]}]
    if kind == "corner":
        if along:
            meta = E.meta_of(project, eid)
            end = ref["end"]
            now = E.m(meta, end)
            target = [now[0] + v[0] * f_m, now[1] + v[1] * f_m]
            other_end = E.m(meta, "start" if end == "end" else "end")
            if math.dist(target, other_end) < 1e-3:
                raise BadRequest(f"That would collapse {f['name']} to nothing")
            return [{"op": "stretch", "id": eid, "name": f["name"], "end": end, "to": target}]
        if across:
            return [{"op": "translate", "id": eid, "name": f["name"], "dx": v[0], "dy": v[1]}]
        raise BadRequest(f"This dimension is oblique to {f['name']}: it can only move a wall along its length (an end) or square to it")
    if across:
        return [{"op": "translate", "id": eid, "name": f["name"], "dx": v[0], "dy": v[1]}]
    if along:
        raise BadRequest(f"This dimension runs along {f['name']}: it measures a position along it, which only its end can change")
    raise BadRequest(f"This dimension is oblique to {f['name']}: it can only move a wall square to its faces")


def _same_element(project: Any, frames: Mapping[str, Mapping[str, Any]], refs: Sequence[Mapping[str, Any]], anchors: Sequence[Any], stationary: int, movable: int,
                  delta: float, d: tuple[float, float]) -> list[dict[str, Any]]:
    """Both references belong to one wall: that is its thickness (two faces) or its length (its two ends), and nothing else."""
    eid = refs[0]["element"]
    f = frames[eid]
    if f["cat"] != "wall":
        raise BadRequest(f"Both references belong to {f['name']}: it has no thickness or length to change")
    kinds = {r["kind"] for r in refs}
    f_m = _metres(project)
    if kinds <= {"face", "axis"} and {a["face"] for a in anchors} != {0} and abs(d[0] * f["n"][0] + d[1] * f["n"][1]) >= 1 - ANGLE_TOL:
        faces = [a["face"] for a in anchors]
        if faces[0] == faces[1]:
            raise BadRequest(f"Both references are on the same face of {f['name']}")
        thickness_mm = float(E.m(E.meta_of(project, eid), "thickness")) * 1000.0
        keep = faces[stationary]
        keep_offset = f["hi"] if keep > 0 else f["lo"] if keep < 0 else 0.0
        # The side that moves is the one whose face is further out in the direction of growth: the stationary face stays, so the other face goes out by ``delta``.
        return [{"op": "thickness", "id": eid, "name": f["name"], "to_mm": thickness_mm + delta * _unit_mm(project), "keep_face": keep, "keep_offset": keep_offset}]
    if kinds == {"corner"} and {r["end"] for r in refs} == {"start", "end"} and abs(d[0] * f["u"][0] + d[1] * f["u"][1]) >= 1 - ANGLE_TOL:
        end = refs[movable]["end"]
        meta = E.meta_of(project, eid)
        sign = 1.0 if (movable == 1) == (E.m(meta, "end")[0] * 0 + 1 > 0) else 1.0
        u = d if movable == 1 else (-d[0], -d[1])
        now = E.m(meta, end)
        target = [now[0] + u[0] * delta * f_m, now[1] + u[1] * delta * f_m]
        other = E.m(meta, "start" if end == "end" else "end")
        if math.dist(target, other) < 1e-3:
            raise BadRequest(f"That would collapse {f['name']} to nothing")
        return [{"op": "stretch", "id": eid, "name": f["name"], "end": end, "to": target}]
    raise BadRequest(f"Both references belong to {f['name']}: only its thickness (face to face) or its length (end to end) can be driven")


def _sides(refs: Sequence[Mapping[str, Any]], dim: Mapping[str, Any], requested: int | None) -> tuple[int, int, str]:
    """Which reference stays and which moves: ``(stationary, movable, policy)``. Raises ``BadRequest`` with both reasons when neither can move."""
    chosen = requested if requested in (0, 1) else dim.get("anchor")
    if chosen in (0, 1):
        other = 1 - chosen
        if not refs[other]["movable"]:
            raise BadRequest(f"The {'first' if chosen == 0 else 'second'} reference is kept still, but the other cannot move: {refs[other]['label']} — {refs[other]['why']}")
        return chosen, other, "chosen" if requested in (0, 1) else "stored"
    ok = [i for i in (0, 1) if refs[i]["movable"]]
    if not ok:
        raise BadRequest("Neither reference can move: " + "; ".join(f"{r['label']} — {r['why']}" for r in refs))
    if len(ok) == 1:
        return 1 - ok[0], ok[0], "only"
    return 0, 1, "default"                                       # both can move and nothing says otherwise: the first reference stays, the second moves


def _plan(project: Any, vid: str, eid: str, value: float, side: int | None, *, ignore_lock: bool = False, ignore_mode: bool = False,
          frames: Mapping[str, Mapping[str, Any]] | None = None) -> dict[str, Any]:
    """What would have to move to make this dimension read ``value`` (drawing units), without changing anything. ``ok`` is False, with the ``reason`` as a
    sentence, when no honest edit does; the result names the stationary and movable references and each step."""
    doc = project.drawing(vid)
    ent = doc.get(eid)
    g, dim, anchors = ent["geometry"], _dim_of(ent), _anchors_of(ent)
    if g.get("dim_type") not in SUPPORTED:
        raise BadRequest("Only linear and aligned dimensions can drive the model")
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise BadRequest("The value must be a number")
    if value <= 0:
        raise BadRequest("A dimension measures a distance greater than zero")
    if value * _unit_mm(project) > 1e8:
        raise BadRequest("That distance is far beyond any building: check the number and the unit")
    tol = TOLERANCE_MM / _unit_mm(project)
    frames = _frames(project, vid) if frames is None else frames
    points = _points_now(frames, g, anchors, tol)
    refs = [_ref_info(project, frames, a, p, tol) for a, p in zip(anchors, points)]
    d = _direction(g, points[0], points[1])
    current = _measure(g, points[0], points[1])
    out: dict[str, Any] = {"id": eid, "current": current, "target": float(value), "delta": float(value) - current, "ok": False, "steps": [], "stationary": None,
                           "movable": None, "reason": None, "policy": None, "refs": [r["label"] for r in refs]}

    def refuse(reason: str) -> dict[str, Any]:
        out["reason"] = reason
        return out
    lost = [r for r in refs if r["kind"] == "lost"]
    if lost:
        return refuse("A reference of this dimension is lost (" + ", ".join(r["label"] for r in lost) + "): pick a new reference for it first")
    if all(r["kind"] == "free" for r in refs):
        return refuse("This is an independent measurement: neither reference is tied to an element, so there is nothing to move")
    if dim["mode"] == "reference" and not ignore_mode:
        return refuse("This dimension only reports the distance (reference). Make it editable in its properties to change the model with it")
    if dim["locked"] and not ignore_lock:
        return refuse(f"This dimension is locked at {dim['value']:g}: unlock it before changing its value")
    try:
        stationary, movable, policy = _sides(refs, dim, side)
    except BadRequest as error:
        return refuse(str(error))
    out.update(stationary=stationary, movable=movable, policy=policy)
    delta = float(value) - current
    if abs(delta) <= VERIFY_TOL:
        out["ok"] = True
        return out
    try:
        if refs[0]["element"] is not None and refs[0]["element"] == refs[1]["element"]:
            steps = _same_element(project, frames, refs, anchors, stationary, movable, delta, d)
        else:
            u = d if movable == 1 else (-d[0], -d[1])
            steps = _move_steps(project, frames, refs[movable], (u[0] * delta, u[1] * delta), refs[stationary])
    except BadRequest as error:
        return refuse(str(error))
    out["steps"], out["ok"] = steps, True
    out["moves"] = sorted({s["name"] for s in steps})
    return out


def plan_value(project: Any, vid: str, eid: str, value: Any, side: int | None = None) -> dict[str, Any]:
    """Read-only: what editing this dimension to ``value`` (in the project's drawing unit) would do. Used for the preview before the edit is committed."""
    if side is not None and side not in (0, 1):
        raise BadRequest("The stationary side is 0 (first reference) or 1 (second reference)")
    plan = _plan(project, vid, eid, float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else value, side)
    ref_names = plan.get("refs") or []
    if plan["ok"] and plan["stationary"] is not None:
        plan["summary"] = (f"{ref_names[plan['stationary']]} stays; " + (", ".join(plan.get("moves", [])) + " moves" if plan["steps"] else "nothing moves"))
    return plan


def _apply_steps(project: Any, vid: str, steps: Sequence[Mapping[str, Any]]) -> None:
    from . import relationships as RS
    from .reference_lines import move_hosted_references
    f_m = _metres(project)
    for s in steps:
        oid = s["id"]
        if s["op"] == "translate":
            dx, dy = s["dx"] * f_m, s["dy"] * f_m
            moved = RS.apply_move(project, [oid], dx, dy, 0.0, groups=True)                 # links and groups move together, each element once
            move_hosted_references(project, moved, (dx, dy, 0.0))
        elif s["op"] == "stretch":
            meta = E.meta_of(project, oid)
            keep = {k: tuple(E.m(meta, k)[:2]) for k in ("start", "end")}
            keep[s["end"]] = (s["to"][0], s["to"][1])
            E.stretch_wall(project, oid, keep["start"] if s["end"] == "start" else None, keep["end"] if s["end"] == "end" else None)
        elif s["op"] == "thickness":
            E.set_property(project, oid, "thickness", s["to_mm"])
            f = _frames(project, vid)[oid]
            now = f["hi"] if s["keep_face"] > 0 else f["lo"] if s["keep_face"] < 0 else 0.0
            shift = s["keep_offset"] - now                                                   # the stationary face goes back to where it was
            if abs(shift) > 1e-9:
                dx, dy = f["n"][0] * shift * f_m, f["n"][1] * shift * f_m
                moved = RS.apply_move(project, [oid], dx, dy, 0.0, groups=True)
                move_hosted_references(project, moved, (dx, dy, 0.0))
        else:                                                                                # pragma: no cover - the planner only writes these three
            raise BadRequest(f"Unknown dimension step {s['op']}")


def drive(project: Any, vid: str, eid: str, value: Any, side: int | None = None) -> dict[str, Any]:
    """Change the model so that this dimension reads ``value`` (drawing units), through the owning elements' own edits. Raises (and the command rolls back) when
    the dimension cannot drive, or when the model does not end up exactly at the value (for instance because a linked or grouped element moved with it)."""
    plan = _plan(project, vid, eid, value, side)
    if not plan["ok"]:
        raise Conflict(plan["reason"], hint="Unlock it, make it editable, choose the other reference to stay, or pick a new reference")
    project.touch(f"drawing:{vid}")
    doc = project.drawing(vid)
    ent = doc.get(eid)
    if plan["stationary"] is not None and _dim_of(ent)["anchor"] != plan["stationary"] and side in (0, 1):
        dim = _dim_of(ent)
        dim["anchor"] = side                                                                  # the side the person chose is remembered for next time
        _save_dim(doc, eid, dim)
    if plan["steps"]:
        _apply_steps(project, vid, plan["steps"])
        sync(project)                                                                         # the dimensions (this one included) follow the new model
        enforce(project, driven=eid)
    ent = doc.get(eid)
    g, anchors = ent["geometry"], _anchors_of(ent)
    tol = TOLERANCE_MM / _unit_mm(project)
    now = _measure(g, *_points_now(_frames(project, vid), g, anchors, tol))
    if abs(now - float(value)) > max(VERIFY_TOL, 1e-9 * abs(value)):
        raise Conflict(f"The model could not be changed to exactly {value:g}: the dimension now reads {now:g}", hint="A linked or grouped element may have moved with it, or another constraint holds the model")
    return {"id": eid, "value": now, "moved": plan.get("moves", []), "stationary": plan["stationary"], "movable": plan["movable"], "policy": plan["policy"]}


# --------------------------------------------------------------------------------------------------------------------------- locks and EQ
def _locked_and_groups(project: Any) -> tuple[list[tuple[str, str]], dict[tuple[str, str], list[tuple[int, str]]]]:
    locked, groups = [], {}
    for vid, doc, ids in _plans_with_dimensions(project):
        for eid in sorted(ids):
            dim = _dim_of(doc.get(eid))
            if dim["locked"] and dim["value"] is not None:
                locked.append((vid, eid))
            if dim["eq"]:
                groups.setdefault((vid, dim["eq"]), []).append((int(dim["index"] or 0), eid))
    for members in groups.values():
        members.sort()
    return locked, groups


def _now(project: Any, vid: str, eid: str, frames: Mapping[str, Mapping[str, Any]]) -> tuple[Mapping[str, Any], list[list[float]], float]:
    ent = project.drawing(vid).get(eid)
    tol = TOLERANCE_MM / _unit_mm(project)
    points = _points_now(frames, ent["geometry"], _anchors_of(ent), tol)
    return ent, points, _measure(ent["geometry"], points[0], points[1])


def _label_of(project: Any, vid: str, eid: str, frames: Mapping[str, Mapping[str, Any]]) -> str:
    ent, points, value = _now(project, vid, eid, frames)
    tol = TOLERANCE_MM / _unit_mm(project)
    names = [(_ref_info(project, frames, a, p, tol).get("label") or "?") for a, p in zip(_anchors_of(ent), points)]
    return f"{names[0]} to {names[1]} ({value:g})"


def enforce(project: Any, driven: str | None = None) -> int:
    """Hold every locked dimension at its value and every EQ group equal, by moving the *movable* side with the owning element's own edit. Called inside every model
    command, after the command's own change. Raises ``Conflict`` (and the command rolls back) when the constraints cannot all be met, naming the dimensions, or
    when a person directly moved the movable side of a locked dimension. Returns how many elements it moved."""
    locked, groups = _locked_and_groups(project)
    if not locked and not groups:
        return 0
    before = _before(project)
    frames: dict[str, Mapping[str, Any]] = {}

    def frame(vid: str) -> Mapping[str, Mapping[str, Any]]:
        if vid not in frames:
            frames[vid] = _frames(project, vid)
        return frames[vid]
    tol = TOLERANCE_MM / _unit_mm(project)
    moved_total = 0
    # 1. What did the command itself move? Decided before anything is restored, so a restoring move is never mistaken for a person's. Every lock's sides are
    #    worked out now: a lock that is fine at this moment may be knocked out of line by the restoring of another (a row of dimensions that hold each other).
    stays: dict[tuple[str, str], int | None] = {}
    for vid, eid in locked:
        ent, points, value = _now(project, vid, eid, frame(vid))
        dim = _dim_of(ent)
        refs = [_ref_info(project, frame(vid), a, p, tol) for a, p in zip(_anchors_of(ent), points)]
        violated = abs(value - float(dim["value"])) > VERIFY_TOL and eid != driven
        try:
            stationary, movable, _ = _sides(refs, dim, None)
        except BadRequest as error:
            if violated:
                raise Conflict(f"The locked dimension {_label_of(project, vid, eid, frame(vid))} is no longer {dim['value']:g} and cannot be restored: {error}") from None
            stays[(vid, eid)] = None
            continue
        stays[(vid, eid)] = stationary
        if not violated:
            continue
        was = before.get(eid)
        if was is not None:
            mov = [math.dist(points[i], was[i]) > tol * 1e-3 for i in (0, 1)]
            if mov[movable] and not mov[stationary]:
                raise Conflict(f"{_label_of(project, vid, eid, frame(vid))} is locked at {dim['value']:g}: unlock it before changing this distance",
                               hint="Unlock the dimension (its lock icon), or move the element it keeps still instead")
    # 2. Restore the locks, then equalise, repeating a bounded number of times: a set that does not settle is a conflict, not a loop. A row of locks needs one
    #    pass per link in the worst order, so the bound grows with the number of locks.
    for _ in range(min(len(locked) + MAX_PASSES, 60)):
        did = False
        for vid, eid in locked:
            stationary = stays[(vid, eid)]
            if stationary is None:
                continue
            ent, points, value = _now(project, vid, eid, frame(vid))
            dim = _dim_of(ent)
            if abs(value - float(dim["value"])) <= VERIFY_TOL:
                continue
            plan = _plan(project, vid, eid, float(dim["value"]), stationary, ignore_lock=True, frames=frame(vid))
            if not plan["ok"]:
                raise Conflict(f"The locked dimension {_label_of(project, vid, eid, frame(vid))} cannot be kept at {dim['value']:g}: {plan['reason']}")
            _apply_steps(project, vid, plan["steps"])
            frames.pop(vid, None)
            moved_total += len(plan["steps"])
            did = True
        for (vid, gid), members in sorted(groups.items()):
            did |= _equalise(project, vid, gid, [e for _, e in members], frame)
            frames.pop(vid, None)
        if not did:
            break
    # 3. Verify, with fresh frames: this is the evidence, not the solver's own report.
    frames.clear()
    problems = []
    for vid, eid in locked:
        ent, points, value = _now(project, vid, eid, frame(vid))
        want = float(_dim_of(ent)["value"])
        if abs(value - want) > VERIFY_TOL:
            problems.append(f"{_label_of(project, vid, eid, frame(vid))} should be {want:g}")
    for (vid, gid), members in sorted(groups.items()):
        values = [_now(project, vid, e, frame(vid))[2] for _, e in members]
        if max(values) - min(values) > VERIFY_TOL:
            problems.append("equal spacing of " + ", ".join(f"{v:g}" for v in values) + " cannot be met")
    if problems:
        raise Conflict("The dimension constraints conflict: " + "; ".join(problems), hint="Unlock a dimension or remove the equal spacing that fights it")
    return moved_total


def _equalise(project: Any, vid: str, gid: str, eids: Sequence[str], frame: Any) -> bool:
    """Move the interior references of one EQ group so every segment is as long as the others, with the outer two references kept still. True when it moved anything."""
    f = frame(vid)
    rows = [_now(project, vid, e, f) for e in eids]
    values = [r[2] for r in rows]
    if max(values) - min(values) <= VERIFY_TOL:
        return False
    first, last = rows[0], rows[-1]
    d = _direction(first[0]["geometry"], first[1][0], last[1][1])
    n = len(rows)
    start = first[1][0][0] * d[0] + first[1][0][1] * d[1]
    end = last[1][1][0] * d[0] + last[1][1][1] * d[1]
    tol = TOLERANCE_MM / _unit_mm(project)
    steps: list[dict[str, Any]] = []
    for i in range(1, n):
        ent_a, pts_a, _ = rows[i - 1]
        current = pts_a[1][0] * d[0] + pts_a[1][1] * d[1]
        target = start + (end - start) * i / n
        if abs(target - current) <= VERIFY_TOL:
            continue
        ref = _ref_info(project, f, _anchors_of(ent_a)[1], pts_a[1], tol)
        try:
            steps += _move_steps(project, f, ref, (d[0] * (target - current), d[1] * (target - current)), {})
        except BadRequest as error:
            raise Conflict(f"Equal spacing has no solution: {error}") from None
    _apply_steps(project, vid, steps)
    return bool(steps)


def analyze(project: Any) -> list[dict[str, Any]]:
    """Read-only findings about every dimension: invalid (lost reference), independent, conflicting, redundant (two locks on the same pair of references), circular
    (a lock whose movable side is another lock's stationary side and back) and overconstrained (one element held by two locks). Each says which dimensions."""
    findings: list[dict[str, Any]] = []
    held: dict[tuple[str, str], list[tuple[str, str]]] = {}
    pairs: dict[tuple[str, tuple[str, str]], list[str]] = {}
    edges: dict[str, set[str]] = {}
    for vid, doc, ids in _plans_with_dimensions(project):
        frames = _frames(project, vid)
        for eid in sorted(ids):
            info = describe(project, vid, eid, frames)
            if info["kind"] == "invalid":
                findings.append({"type": "invalid", "dimension": eid, "view": vid, "message": info["blocked"]})
            elif info["kind"] == "independent":
                findings.append({"type": "independent", "dimension": eid, "view": vid, "message": info["blocked"]})
            if not info["locked"] or info["kind"] == "invalid":
                continue
            refs = info["refs"]
            names = tuple(sorted(r["element"] or "" for r in refs))
            pairs.setdefault((vid, names), []).append(eid)
            if info.get("movable") is not None:
                mover, still = refs[info["movable"]]["element"], refs[info["stationary"]]["element"]
                if mover:
                    held.setdefault((vid, mover), []).append((eid, still or ""))
                    edges.setdefault(mover, set()).add(still or "")
    for (vid, names), eids in pairs.items():
        if len(eids) > 1:
            findings.append({"type": "redundant", "dimensions": eids, "view": vid, "message": "Several locked dimensions hold the same two references"})
    for (vid, mover), holders in held.items():
        if len(holders) > 1:
            findings.append({"type": "overconstrained", "dimensions": [h[0] for h in holders], "view": vid,
                             "message": "One element is held by more than one locked dimension: they can only all be kept while what they measure from stays put"})
    for a, targets in edges.items():
        for b in targets:
            if a in edges.get(b, ()) and a < b:
                findings.append({"type": "circular", "elements": [a, b], "message": "Two locked dimensions each hold one element relative to the other"})
    for vid, doc, ids in _plans_with_dimensions(project):                      # read-only: what the constraints say now, without moving anything
        frames = _frames(project, vid)
        for eid in sorted(ids):
            dim = _dim_of(doc.get(eid))
            if dim["locked"] and dim["value"] is not None:
                _, _, value = _now(project, vid, eid, frames)
                if abs(value - float(dim["value"])) > VERIFY_TOL:
                    findings.append({"type": "conflicting", "dimension": eid, "view": vid,
                                     "message": f"Locked at {float(dim['value']):g} but measures {value:g}: something holds the model away from it"})
    return findings


# ---------------------------------------------------------------------------------------------------------------------- picking and placing
def candidates(project: Any, vid: str, point: Sequence[float], tolerance_mm: float | None = None) -> list[dict[str, Any]]:
    """Everything a dimension point at ``point`` could be tied to, nearest first, each labelled and saying what it is (face, corner, centre line, centre...). The
    last entry is always the *independent* point: a coordinate that stays where it is put. The first entry is what the point snaps to when nothing else is chosen."""
    tol = (TOLERANCE_MM if tolerance_mm is None else float(tolerance_mm)) / _unit_mm(project)
    frames = _frames(project, vid)
    out = []
    for k, anchor in enumerate(_candidates(point, frames, tol)):
        info = _ref_info(project, frames, anchor, _resolve(anchor, frames, tol) or point, tol)
        out.append({"index": k, "associative": True, "kind": info["kind"], "label": info["label"], "element": info.get("element"), "point": info["point"],
                    "movable": info["movable"], "why": info["why"]})
    out.append({"index": -1, "associative": False, "kind": "free", "label": "Independent point", "element": None, "point": [point[0], point[1]], "movable": False,
                "why": "it is an independent point, not tied to any element"})
    return out


def _picked(project: Any, vid: str, point: Sequence[float], pick: Any) -> dict[str, Any] | None:
    """The anchor chosen for one point: ``None`` = the nearest candidate (or nothing when nothing is there), ``-1`` = independent, ``k`` = the k-th candidate."""
    tol = TOLERANCE_MM / _unit_mm(project)
    if pick is None:
        return None
    if isinstance(pick, bool) or not isinstance(pick, int):
        raise BadRequest("A pick is a whole number: the candidate's index, or -1 for an independent point")
    if pick == -1:
        return {"free": True, "at": [float(point[0]), float(point[1])]}
    found = _candidates(point, _frames(project, vid), tol)
    if not 0 <= pick < len(found):
        raise BadRequest(f"There are {len(found)} things to attach to at that point, so pick {pick} is not one of them")
    return found[pick]


def place(project: Any, vid: str, eid: str, picks: Sequence[Any]) -> None:
    """Record the references the person chose for a dimension just drawn (``bind`` then links whatever they left unchosen, by position)."""
    doc = project.drawing(vid)
    g = doc.get(eid)["geometry"]
    anchors = [_picked(project, vid, g[key], pick) for key, pick in zip(("p1", "p2"), list(picks) + [None, None])]
    if any(a is not None for a in anchors):
        tol = TOLERANCE_MM / _unit_mm(project)
        frames = _frames(project, vid)
        g2 = dict(g)
        for i, (key, a) in enumerate(zip(("p1", "p2"), anchors)):                      # a point tied to a feature sits exactly on it
            if a is not None and not a.get("free"):
                resolved = _resolve(a, frames, tol)
                if resolved is not None:
                    anchors[i] = {**a, "at": resolved}
                    g2[key] = [float(resolved[0]), float(resolved[1])]
        if g2 != g:
            doc.update(eid, geometry=g2)
        _save_anchors(doc, eid, anchors)


# ------------------------------------------------------------------------------------------------------------------------------- settings
def set_flags(project: Any, vid: str, eid: str, *, mode: Any = None, locked: Any = None, anchor: Any = "keep") -> dict[str, Any]:
    """Change a dimension's mode (``reference`` only reports; ``editable`` drives the model), its lock, or which reference stays when it is edited."""
    doc = project.drawing(vid)
    ent = doc.get(eid)
    if ent["geometry"].get("dim_type") not in SUPPORTED:
        raise BadRequest("Only linear and aligned dimensions associate with the model")
    dim = _dim_of(ent)
    if mode is not None:
        if mode not in ("reference", "editable"):
            raise BadRequest("A dimension is either 'reference' (only reports) or 'editable' (drives the model)")
        if mode == "reference" and dim["locked"]:
            raise BadRequest("A locked dimension drives the model: unlock it before making it a reference")
        dim["mode"] = mode
    if anchor != "keep":
        if anchor not in (0, 1, None) or isinstance(anchor, bool):
            raise BadRequest("The stationary reference is 0 (first), 1 (second) or None (automatic)")
        if anchor is not None:
            info = describe(project, vid, eid)
            other = info["refs"][1 - anchor]
            if info["kind"] in ("invalid", "independent"):
                raise BadRequest(info["blocked"])
            if not other["movable"]:
                raise BadRequest(f"The other reference cannot move: {other['label']} — {other['why']}")
        dim["anchor"] = anchor
    if locked is not None:
        if not isinstance(locked, bool):
            raise BadRequest("locked is true or false")
        if locked:
            info = describe(project, vid, eid)
            if info["kind"] == "invalid" or info["kind"] == "independent":
                raise BadRequest(info["blocked"])
            if dim["eq"]:
                raise BadRequest("This segment is held equal by EQ: turn EQ off before locking it")
            dim["mode"] = "editable"                                        # a lock drives the model: it is an editable dimension
            _save_dim(doc, eid, dim)
            plan = _plan(project, vid, eid, info["value"], None, ignore_lock=True, ignore_mode=True)
            if not plan["ok"]:
                raise BadRequest("It cannot be locked: " + plan["reason"])
            dim["locked"], dim["value"] = True, float(info["value"])
        else:
            dim["locked"], dim["value"] = False, None
    project.touch(f"drawing:{vid}")
    _save_dim(doc, eid, dim)
    return {"id": eid, "mode": dim["mode"], "locked": dim["locked"], "anchor": dim["anchor"], "value": dim["value"]}


def reassociate(project: Any, vid: str, eid: str, side: int, point: Sequence[float] | None, pick: Any = None) -> dict[str, Any]:
    """Tie one reference of a dimension to something else (the way back for a lost reference), or make it an independent point (``pick=-1``). The reference moves to
    ``point`` (default: where it is). A locked dimension is locked at its new distance."""
    if side not in (0, 1) or isinstance(side, bool):
        raise BadRequest("Pick which reference: 0 (first) or 1 (second)")
    doc = project.drawing(vid)
    ent = doc.get(eid)
    g, dim, anchors = dict(ent["geometry"]), _dim_of(ent), _anchors_of(ent)
    key = ("p1", "p2")[side]
    target = [float(point[0]), float(point[1])] if point is not None else [float(g[key][0]), float(g[key][1])]
    chosen = _picked(project, vid, target, pick)
    if chosen is None:
        chosen = _anchor_for(target, _frames(project, vid), TOLERANCE_MM / _unit_mm(project))
    if chosen is None:
        chosen = {"free": True, "at": target}
    tol = TOLERANCE_MM / _unit_mm(project)
    resolved = _resolve(chosen, _frames(project, vid), tol) or target
    chosen = {**chosen, "at": resolved}
    project.touch(f"drawing:{vid}")
    g[key] = [float(resolved[0]), float(resolved[1])]
    anchors[side] = chosen
    doc.update(eid, geometry=g)
    _save_anchors(doc, eid, anchors)
    if dim["locked"]:
        dim["value"] = _measure(g, g["p1"], g["p2"])
        _save_dim(doc, eid, dim)
    _propagate_shared(project, vid, eid, [side], g, anchors)
    return {"id": eid, "side": side, "reference": _ref_info(project, _frames(project, vid), chosen, resolved, tol)["label"]}


def _propagate_shared(project: Any, vid: str, eid: str, sides: Sequence[int], g: Mapping[str, Any], anchors: Sequence[Any]) -> None:
    """A chain's neighbouring segments share their references: when one segment's reference changes the neighbour's follows (and the overall is re-derived)."""
    doc = project.drawing(vid)
    dim = _dim_of(doc.get(eid))
    if dim["chain"] is None or dim["role"] == "overall":
        return
    members = _chain_members(doc, _dimensions(doc)).get(dim["chain"], [])
    order = [e for _, e in members]
    if eid not in order:
        return
    i = order.index(eid)
    for side in sides:
        j = i - 1 if side == 0 else i + 1
        if not 0 <= j < len(order):
            continue
        other = doc.get(order[j])
        og = dict(other["geometry"])
        okey, oside = ("p2", 1) if side == 0 else ("p1", 0)
        og[okey] = list(g[("p1", "p2")[side]])
        oa = _anchors_of(other)
        oa[oside] = anchors[side]
        doc.update(order[j], geometry=og)
        _save_anchors(doc, order[j], oa)


def propagate(project: Any, vid: str, eid: str, old: Mapping[str, Any]) -> None:
    """After a person drags a dimension's grips: a chain segment's moved reference moves its neighbour's, and a dragged dimension line moves the whole chain's line."""
    doc = project.drawing(vid)
    ent = doc.get(eid)
    g, dim = ent["geometry"], _dim_of(ent)
    if dim["chain"] is None:
        return
    if dim["role"] != "overall":
        moved = [s for s, key in ((0, "p1"), (1, "p2")) if math.dist(old[key], g[key]) > 1e-9]
        if moved:
            _propagate_shared(project, vid, eid, moved, g, _anchors_of(ent))
        if math.dist(old["dimline_point"], g["dimline_point"]) > 1e-9:
            for _, other in _chain_members(doc, _dimensions(doc)).get(dim["chain"], []):
                if other != eid:
                    og = dict(doc.get(other)["geometry"])
                    og["dimline_point"] = list(g["dimline_point"])
                    doc.update(other, geometry=og)


def move_line(project: Any, vid: str, eid: str, dx: float, dy: float) -> int:
    """Move a dimension's line (a chain's segments and overall together) without touching what it measures. Returns how many dimension lines moved."""
    doc = project.drawing(vid)
    dim = _dim_of(doc.get(eid))
    ids = [eid]
    if dim["chain"] is not None:
        members = _chain_members(doc, _dimensions(doc))
        ids = [e for _, e in members.get(dim["chain"], [])] + [e for _, e in members.get(dim["chain"] + "#overall", [])]
    project.touch(f"drawing:{vid}")
    for oid in ids:
        g = dict(doc.get(oid)["geometry"])
        g["dimline_point"] = [g["dimline_point"][0] + dx, g["dimline_point"][1] + dy]
        doc.update(oid, geometry=g)
    return len(ids)


# --------------------------------------------------------------------------------------------------------------------------------- chains
STYLE_KEYS = ("text_height", "text_position", "precision", "suffix", "arrow_size")


def _style_of(g: Mapping[str, Any]) -> dict[str, Any]:
    return {k: g[k] for k in STYLE_KEYS if g.get(k) is not None}


def _segment(project: Any, vid: str, p1: Sequence[float], p2: Sequence[float], line: Sequence[float], angle: float, anchors: Sequence[Any], dim: Mapping[str, Any],
             style: Mapping[str, Any], layer: Mapping[str, Any]) -> str:
    doc = project.drawing(vid)
    eid = doc.add_dimension_linear([float(p1[0]), float(p1[1])], [float(p2[0]), float(p2[1])], [float(line[0]), float(line[1])], angle=angle, **dict(style), **dict(layer))
    _save_anchors(doc, eid, list(anchors))
    _save_dim(doc, eid, {**_dim_of({}), **dim})
    return eid


def _chain_of(project: Any, vid: str, cid: str) -> tuple[Any, list[str], str | None]:
    doc = project.drawing(vid)
    members = _chain_members(doc, _dimensions(doc))
    segments = [e for _, e in members.get(cid, [])]
    if not segments:
        raise NotFound("That chain does not exist (any more)")
    overall = members.get(cid + "#overall")
    return doc, segments, (overall[0][1] if overall else None)


def _renumber(doc: Any, segments: Sequence[str]) -> None:
    for i, eid in enumerate(segments):
        dim = _dim_of(doc.get(eid))
        if dim["index"] != i:
            dim["index"] = i
            _save_dim(doc, eid, dim)


def _overall_line(project: Any, g: Mapping[str, Any], d: tuple[float, float], first: Sequence[float]) -> list[float]:
    gap = 600.0 / _unit_mm(project)                                         # 600 mm outside the segments' line, on the side the line was placed on
    n = (-d[1], d[0])
    side = 1.0 if (g["dimline_point"][0] - first[0]) * n[0] + (g["dimline_point"][1] - first[1]) * n[1] >= 0 else -1.0
    return [g["dimline_point"][0] + n[0] * gap * side, g["dimline_point"][1] + n[1] * gap * side]


def create_chain(project: Any, vid: str, points: Sequence[Sequence[float]], line: Sequence[float], orientation: str, overall: bool, picks: Sequence[Any] | None,
                 layer: Mapping[str, Any]) -> dict[str, Any]:
    """A continuous chain: one dimension per gap between consecutive references, all on one dimension line, neighbours sharing their reference, and (if asked) an
    overall dimension from the first to the last. Pick the references in order along the chain."""
    if not 3 <= len(points) <= 64:
        raise BadRequest("A chain needs 3 to 64 references (two or more dimensions)")
    if orientation not in ("horizontal", "vertical", "aligned"):
        raise BadRequest("A chain is 'horizontal', 'vertical' or 'aligned'")
    pts = [[float(p[0]), float(p[1])] for p in points]
    chosen = list(picks or []) + [None] * (len(pts) - len(picks or []))
    d = (1.0, 0.0) if orientation == "horizontal" else (0.0, 1.0) if orientation == "vertical" else _unit((pts[-1][0] - pts[0][0], pts[-1][1] - pts[0][1]))
    if d == (0.0, 0.0):
        raise BadRequest("The first and last references of an aligned chain must differ")
    along = [p[0] * d[0] + p[1] * d[1] for p in pts]
    if along[-1] < along[0]:
        pts, chosen, along = pts[::-1], chosen[::-1], along[::-1]
    gaps = [b - a for a, b in zip(along, along[1:])]
    if min(gaps) <= VERIFY_TOL:
        raise BadRequest("Pick the references in order along the chain, each further on than the one before (two of these are at the same place along it)")
    anchors = [_picked(project, vid, p, k) for p, k in zip(pts, chosen)]
    tol = TOLERANCE_MM / _unit_mm(project)
    frames = _frames(project, vid)
    anchors = [a if a is not None else _anchor_for(p, frames, tol) for a, p in zip(anchors, pts)]
    for i, a in enumerate(anchors):                                         # the dimension point is where the reference really is
        if a is not None and not a.get("free"):
            r = _resolve(a, frames, tol)
            if r is not None:
                anchors[i] = {**a, "at": r}
                pts[i] = r
    angle = math.atan2(d[1], d[0])
    cid = new_id()
    style, ids = {}, []
    for i in range(len(pts) - 1):
        ids.append(_segment(project, vid, pts[i], pts[i + 1], line, angle, [anchors[i], anchors[i + 1]],
                            {"chain": cid, "index": i, "role": "segment"}, style, layer))
    out: dict[str, Any] = {"chain": cid, "segments": ids, "overall": None}
    if overall:
        g0 = {"dimline_point": list(line)}
        out["overall"] = _segment(project, vid, pts[0], pts[-1], _overall_line(project, g0, d, pts[0]), angle, [anchors[0], anchors[-1]],
                                  {"chain": cid, "index": 0, "role": "overall"}, style, layer)
    return out


def chain_overall(project: Any, vid: str, cid: str, on: bool) -> dict[str, Any]:
    doc, segments, overall = _chain_of(project, vid, cid)
    project.touch(f"drawing:{vid}")
    if not on:
        if overall:
            doc.remove([overall])
        return {"chain": cid, "overall": None}
    if overall:
        return {"chain": cid, "overall": overall}
    first, last = doc.get(segments[0]), doc.get(segments[-1])
    g = first["geometry"]
    d = _direction(g, g["p1"], last["geometry"]["p2"])
    eid = _segment(project, vid, g["p1"], last["geometry"]["p2"], _overall_line(project, g, d, g["p1"]), float(g.get("angle", 0.0)),
                   [_anchors_of(first)[0], _anchors_of(last)[1]], {"chain": cid, "index": 0, "role": "overall"}, _style_of(g), {"layer": first["layer"]})
    return {"chain": cid, "overall": eid}


def _clone_segment(project: Any, vid: str, template: Mapping[str, Any], p1: Sequence[float], p2: Sequence[float], anchors: Sequence[Any], index: int) -> str:
    g = template["geometry"]
    dim = _dim_of(template)
    dim.update(index=index, locked=False, value=None, auto_text=None)
    return _segment(project, vid, p1, p2, g["dimline_point"], float(g.get("angle", 0.0)), anchors, dim, _style_of(g), {"layer": template["layer"]})


def chain_add(project: Any, vid: str, cid: str, point: Sequence[float], pick: Any = None) -> dict[str, Any]:
    """Add a reference to a chain: beyond either end it extends the chain, between two it splits the dimension there (the new part joins any EQ group)."""
    doc, segments, _ = _chain_of(project, vid, cid)
    first = doc.get(segments[0])
    d = _direction(first["geometry"], first["geometry"]["p1"], doc.get(segments[-1])["geometry"]["p2"])
    tol = TOLERANCE_MM / _unit_mm(project)
    anchor = _picked(project, vid, point, pick) or _anchor_for(point, _frames(project, vid), tol) or {"free": True, "at": [float(point[0]), float(point[1])]}
    resolved = _resolve(anchor, _frames(project, vid), tol) or [float(point[0]), float(point[1])]
    anchor = {**anchor, "at": resolved}
    s = resolved[0] * d[0] + resolved[1] * d[1]
    stops = [doc.get(segments[0])["geometry"]["p1"]] + [doc.get(e)["geometry"]["p2"] for e in segments]
    pos = [p[0] * d[0] + p[1] * d[1] for p in stops]
    if any(abs(s - q) <= VERIFY_TOL for q in pos):
        raise BadRequest("There is already a reference of this chain at that place")
    project.touch(f"drawing:{vid}")
    if s < pos[0]:
        new = _clone_segment(project, vid, first, resolved, stops[0], [anchor, _anchors_of(first)[0]], 0)
        order = [new] + segments
    elif s > pos[-1]:
        last = doc.get(segments[-1])
        new = _clone_segment(project, vid, last, stops[-1], resolved, [_anchors_of(last)[1], anchor], len(segments))
        order = segments + [new]
    else:
        k = next(i for i in range(len(segments)) if pos[i] < s < pos[i + 1])
        seg = doc.get(segments[k])
        if _dim_of(seg)["locked"]:
            raise BadRequest("This dimension is locked: unlock it before adding a reference inside it")
        old_anchors = _anchors_of(seg)
        g = dict(seg["geometry"])
        new = _clone_segment(project, vid, seg, resolved, g["p2"], [anchor, old_anchors[1]], k + 1)
        g["p2"] = list(resolved)
        g.pop("text", None) if _dim_of(seg)["auto_text"] == seg["geometry"].get("text") else None
        doc.update(segments[k], geometry=g)
        _save_anchors(doc, segments[k], [old_anchors[0], anchor])
        order = segments[:k + 1] + [new] + segments[k + 1:]
    _renumber(doc, order)
    return {"chain": cid, "added": new, "segments": order}


def chain_remove(project: Any, vid: str, cid: str, ref: int) -> dict[str, Any]:
    """Take one reference out of a chain (counting from 0 at the first): an end reference removes its dimension, an inner one joins its two dimensions into one."""
    doc, segments, _ = _chain_of(project, vid, cid)
    if isinstance(ref, bool) or not isinstance(ref, int) or not 0 <= ref <= len(segments):
        raise BadRequest(f"This chain has {len(segments) + 1} references, numbered from 0")
    if len(segments) < 2:
        raise BadRequest("A chain keeps at least one dimension: delete the dimension instead")
    project.touch(f"drawing:{vid}")
    if ref in (0, len(segments)):
        gone = segments[0 if ref == 0 else -1]
        doc.remove([gone])
        order = [e for e in segments if e != gone]
    else:
        a, b = doc.get(segments[ref - 1]), doc.get(segments[ref])
        if _dim_of(a)["locked"] or _dim_of(b)["locked"]:
            raise BadRequest("A locked dimension is next to that reference: unlock it before taking the reference out")
        g = dict(a["geometry"])
        g["p2"] = list(b["geometry"]["p2"])
        if _dim_of(a)["auto_text"] == g.get("text"):
            g.pop("text", None)
        doc.update(segments[ref - 1], geometry=g)
        _save_anchors(doc, segments[ref - 1], [_anchors_of(a)[0], _anchors_of(b)[1]])
        doc.remove([segments[ref]])
        order = [e for e in segments if e != segments[ref]]
    _renumber(doc, order)
    groups: dict[str, list[str]] = {}
    for eid in order:
        gid = _dim_of(doc.get(eid))["eq"]
        if gid:
            groups.setdefault(gid, []).append(eid)
    for members in groups.values():
        if len(members) < 2:
            for eid in members:
                dim = _dim_of(doc.get(eid))
                dim.update(eq=None, eq_show=False)
                _save_dim(doc, eid, dim)
    return {"chain": cid, "segments": order}


def set_eq(project: Any, vid: str, cid: str, on: bool, show: bool = True) -> dict[str, Any]:
    """Hold the segments of a chain equal (EQ): the first and last reference stay, the references between them are spaced equally. Enforced after every change."""
    doc, segments, _ = _chain_of(project, vid, cid)
    project.touch(f"drawing:{vid}")
    gid = new_id() if on else None
    if on:
        if len(segments) < 2:
            raise BadRequest("Equal spacing needs a chain of at least two dimensions")
        for eid in segments:
            if _dim_of(doc.get(eid))["locked"]:
                raise BadRequest("A dimension of this chain is locked: unlock it before holding the chain equal")
            info = describe(project, vid, eid)
            if info["kind"] in ("invalid", "independent"):
                raise BadRequest(f"Equal spacing needs every reference tied to the model: {info['blocked']}")
    for eid in segments:
        dim = _dim_of(doc.get(eid))
        dim.update(eq=gid, eq_show=bool(show) and on)
        _save_dim(doc, eid, dim)
    return {"chain": cid, "eq": gid, "segments": segments}


def finish(project: Any) -> int:
    """Re-derive the chains' overall dimensions and EQ marks after a command that only edited drawings."""
    return _finish_chains(project)


# ------------------------------------------------------------------------------------------------------------------------ Properties panel
KIND_TEXT = {"editable": "Follows the model, and changes it when its value is edited", "driving": "Locked: holds this distance in the model",
             "reference": "Follows the model, only reports the distance", "independent": "Not tied to the model: a plain measurement",
             "invalid": "A reference was lost (its element was deleted)"}


def property_group(project: Any, vid: str, eid: str) -> dict[str, Any] | None:
    """The Properties panel's rows for one dimension: what it is tied to, its value (editable when it can drive the model, with the reason when it cannot), the
    reference-or-editable mode, the lock, which reference stays still, and a chain's overall dimension and EQ."""
    view = project.view(vid)
    if view["kind"] != "plan" or not view.get("level_id"):
        return None
    info = describe(project, vid, eid)
    if info["kind"] == "unsupported":
        return None
    unit = project.drawing(vid).unit
    rows: list[dict[str, Any]] = [{"label": "Association", "type": "readonly", "value": KIND_TEXT[info["kind"]]}]
    for i, ref in enumerate(info["refs"]):
        word = "First" if i == 0 else "Second"
        row: dict[str, Any] = {"label": f"{word} reference", "type": "readonly", "value": ref["label"] + (" (follows the model)" if ref["kind"] not in ("free", "lost", "hidden") else "")}
        if ref["element"] and ref["kind"] not in ("lost", "hidden"):
            row = {**row, "type": "link", "value": ref["label"], "target": {"select": {"model": ref["element"]}}}
        rows.append(row)
    if info["kind"] in ("editable", "driving"):
        rows.append({"key": "dim_value", "label": "Value", "type": "number", "value": round(info["value"], 6), "unit": unit})
        if info.get("blocked"):
            rows.append({"label": "Cannot change the model", "type": "readonly", "value": info["blocked"]})
        elif info.get("stationary") is not None:
            rows.append({"label": "Editing keeps", "type": "readonly", "value": info["refs"][info["stationary"]]["label"] + " still"})
    elif info["kind"] == "reference":
        rows.append({"label": "Value", "type": "readonly", "value": f"{info['value']:,.1f} {unit}"})
    if info["kind"] in ("editable", "driving", "reference"):
        rows.append({"key": "dim_mode", "label": "Behaviour", "type": "choice", "value": info["mode"],
                     "choices": [{"value": "editable", "label": "Editable: changes the model"}, {"value": "reference", "label": "Reference: only reports"}]})
        rows.append({"key": "dim_locked", "label": "Lock", "type": "choice", "value": "on" if info["locked"] else "off",
                     "choices": [{"value": "off", "label": "Unlocked"}, {"value": "on", "label": "Locked: hold this distance"}]})
        anchor = info["anchor"]
        rows.append({"key": "dim_anchor", "label": "Stays still", "type": "choice", "value": "auto" if anchor is None else str(anchor),
                     "choices": [{"value": "auto", "label": "Automatic"}, {"value": "0", "label": f"First: {info['refs'][0]['label']}"},
                                 {"value": "1", "label": f"Second: {info['refs'][1]['label']}"}]})
    if info["chain"] is not None:
        doc = project.drawing(vid)
        members = _chain_members(doc, _dimensions(doc))
        has_overall = bool(members.get(info["chain"] + "#overall"))
        rows.append({"key": f"dim_overall:{info['chain']}", "label": "Overall dimension", "type": "choice", "value": "on" if has_overall else "off",
                     "choices": [{"value": "off", "label": "Hidden"}, {"value": "on", "label": "Shown"}]})
        if info["role"] != "overall":
            rows.append({"key": f"dim_eq:{info['chain']}", "label": "Equal spacing (EQ)", "type": "choice", "value": "on" if info["eq"] else "off",
                         "choices": [{"value": "off", "label": "Off"}, {"value": "on", "label": "Hold segments equal"}]})
    return {"title": "Associations", "rows": rows}
