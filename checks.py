"""Model coordination checks that look across elements: duplicates, annotation associations and geometry conflicts.

The single-element checks (missing level or host, openings that do not fit, invalid parameters) live with the elements themselves
(``elements.check``); the document checks (a view that lost its drawing, a sheet that places a deleted view) with the project. What is here
needs the whole model at once.

Every finding says what kind of problem it is (``category``): references, hosting, parameters, consistency, associations, geometry or
documentation. Geometry conflicts are found in two steps. Bounding boxes rule out the pairs that cannot touch; a pair whose boxes overlap by more
than a few millimetres in all three directions is then measured: the solids are intersected (SGEO's mesh Boolean) and the pair is reported when what
they share is itself more than a few millimetres deep. So a table in a wall is a clash, and a table in the doorway of that wall is not. A pair that
cannot be measured (the Boolean libraries are not installed, or an element is not a closed solid) stays in the list as a candidate that says "may
clash". Walls that meet at a corner overlap by design and are not tested against each other."""
from __future__ import annotations

import math
from typing import Any

from src.utils.spatial_formats.common.errors import SpatialFormatError

from . import annotations as AN
from . import elements as E

PENETRATION = 0.005                      # metres two elements must share in every direction to count
MAX_MEASURED = 400                       # pairs whose shared volume is computed in one check; the rest stay bounding-box candidates
MAX_PAIRS = 50_000
MAX_REPORTED = 100
CLASHING = {"generic": ("wall", "structural", "stair", "floor", "roof", "generic"), "stair": ("wall", "structural", "floor", "roof")}
LIMITATIONS = [
    "Geometry conflicts are found by bounding-box overlap and then measured on the elements' solids. One that says 'may clash' could not be measured and is only a bounding-box candidate.",
    "Walls that meet at corners overlap by design, so walls are not tested against each other; clashes are tested for generic elements and stairs against walls, structure, floors and roofs.",
    "These are consistency checks of the model's own data, not a code-compliance or engineering check.",
]


def _signature(project: Any, oid: str) -> tuple | None:
    meta = E.meta_of(project, oid)
    cat = E.m(meta, "category")
    r = lambda v: round(float(v), 4)                                                                       # noqa: E731
    if cat == "wall":
        return (cat, E.m(meta, "level"), tuple(map(r, E.m(meta, "start"))), tuple(map(r, E.m(meta, "end"))))
    if cat == "structural" and E.is_column(meta):
        return ("column", E.m(meta, "level"), tuple(map(r, E.m(meta, "point"))))
    if cat == "structural":
        return ("beam", E.m(meta, "level"), tuple(map(r, E.m(meta, "start"))), tuple(map(r, E.m(meta, "end"))))
    if cat == "generic":
        if project.model.get(oid).get("family_id") is None:                                                 # generated cladding: its group guarantees one panel per key
            return None
        return (cat, project.model.get(oid).get("family_id"), E.m(meta, "level"), tuple(map(r, E.m(meta, "point"))), r(E.m(meta, "base_offset", 0.0)))
    if cat in E.OPENINGS:
        return (cat, E.m(meta, "host"), r(E.m(meta, "offset")), r(E.m(meta, "sill", 0.0)))
    if cat == "grid":
        return (cat, tuple(map(r, E.m(meta, "start"))), tuple(map(r, E.m(meta, "end"))))
    return None


def duplicates(project: Any) -> list[dict[str, str]]:
    seen: dict[tuple, str] = {}
    out = []
    for oid in E.element_ids(project):
        sig = _signature(project, oid)
        if sig is None:
            continue
        if sig in seen:
            name = project.model.get(oid)["name"] or sig[0]
            out.append(E.issue("warning", oid, f"{name} sits exactly on top of {project.model.get(seen[sig])['name'] or sig[0]}: one of them is a duplicate", "consistency"))
        else:
            seen[sig] = oid
    return out


def overlapping_openings(project: Any) -> list[dict[str, str]]:
    out = []
    for wid in E.element_ids(project):
        if E.category(project, wid) != "wall":
            continue
        spans = [(E.opening_span(project.model.get(h)["metadata"]), h) for h in E.hosted(project, wid)]
        for i, (a, ha) in enumerate(spans):
            for b, hb in spans[i + 1:]:
                if a[0] < b[1] - 1e-9 and b[0] < a[1] - 1e-9 and a[2] < b[3] - 1e-9 and b[2] < a[3] - 1e-9:
                    out.append(E.issue("error", ha, f"{project.model.get(ha)['name']} and {project.model.get(hb)['name']} overlap in the same wall", "hosting"))
    return out


def associations(project: Any) -> list[dict[str, str]]:
    out = []
    for tag in AN.all_tags(project):
        if tag["detached"]:
            out.append(E.issue("error", tag["entity"], f"A tag in {tag['view_name']} ('{tag['text'].splitlines()[0] if tag['text'] else ''}') points at an element that no longer exists", "associations"))
    return out


def _glazes_opening_of(project: Any, piece: str, other: str) -> bool:
    """True when ``piece`` is a generated window light or mullion and ``other`` is the wall that window is hosted in."""
    window = E.m(E.meta_of(project, piece), "window")
    return bool(window) and E.alive(project, window) and E.m(E.meta_of(project, window), "host") == other


def shared_solid(first: dict[str, Any], second: dict[str, Any]) -> tuple[float, float] | None:
    """What two tessellated solids have in common: ``(volume, depth)`` in model units, the depth being the smallest side of the common part's box; ``(0, 0)`` when they share nothing and None
    when it cannot be measured. Coordinates are taken relative to the first solid, so a model far from its origin loses no precision."""
    try:
        import numpy as np
        import trimesh
        from src.utils.spatial_formats.sgeo.modifier_ops import manifold_boolean
        origin = np.asarray(first["vertices"], dtype=float).min(axis=0)
        solids = [trimesh.Trimesh(vertices=np.asarray(m["vertices"], dtype=float) - origin, faces=np.asarray(m["faces"], dtype=np.int64), process=False) for m in (first, second)]
        for m in solids:
            m.merge_vertices()
        common = manifold_boolean(solids[0], solids[1], "intersection")
    except (ImportError, ValueError, RuntimeError, SpatialFormatError):
        return None
    if not len(common.faces):
        return 0.0, 0.0
    p = common.vertices[common.faces]
    volume = float(np.einsum("ij,ij->i", p[:, 0], np.cross(p[:, 1], p[:, 2])).sum() / 6.0)
    return volume, float(np.ptp(common.vertices, axis=0).min())


def _measured(project: Any, a: str, b: str) -> tuple[float, float] | None:
    """``shared_solid`` of two elements, remembered for as long as neither element's solid changes."""
    try:
        meshes = [project.model.tessellate(o) for o in (a, b)]
    except Exception:                                                       # noqa: BLE001 - an element without a solid is reported by the geometry checks; here it is simply not measurable
        return None
    if not all(m.get("faces") for m in meshes):
        return None
    key = (a, b, *(hash((tuple(map(tuple, m["vertices"])), len(m["faces"]))) for m in meshes))
    memory = project.__dict__.setdefault("_clash_memory", {})
    if key not in memory:
        if len(memory) > 4 * MAX_MEASURED:
            memory.clear()
        memory[key] = shared_solid(*meshes)
    return memory[key]


def clashes(project: Any) -> list[dict[str, str]]:
    """Generic elements and stairs that stand inside something they should not: box overlaps, each measured on the solids themselves."""
    kinds = {oid: E.category(project, oid) for oid in E.element_ids(project)}
    wanted = {oid: c for oid, c in kinds.items() if c in CLASHING or any(c in v for v in CLASHING.values())}
    if len(wanted) < 2 or not any(c in CLASHING for c in wanted.values()):
        return []
    boxes = project.model._model.bounds_by_object()
    items = sorted(((boxes[o][0][0], o) for o in wanted if o in boxes), key=lambda t: t[0])
    out: list[dict[str, str]] = []
    checked = measured = 0
    for i, (_, a) in enumerate(items):
        lo_a, hi_a = boxes[a]
        for _, b in items[i + 1:]:
            lo_b, hi_b = boxes[b]
            if lo_b[0] > hi_a[0] - PENETRATION:
                break                                                       # sorted by minimum x: nothing further along can overlap
            checked += 1
            if checked > MAX_PAIRS:
                out.append(E.issue("info", a, f"Clash checking stopped after {MAX_PAIRS} candidate pairs; the model is large", "geometry"))
                return out
            ca, cb = kinds[a], kinds[b]
            if not (cb in CLASHING.get(ca, ()) or ca in CLASHING.get(cb, ())):
                continue
            if _glazes_opening_of(project, a, b) or _glazes_opening_of(project, b, a):
                continue                                                    # a window's light stands in the wall's opening by design
            depth = min(min(hi_a[k], hi_b[k]) - max(lo_a[k], lo_b[k]) for k in range(3))
            if depth > PENETRATION:
                na, nb = project.model.get(a)["name"] or ca, project.model.get(b)["name"] or cb
                shared = _measured(project, a, b) if measured < MAX_MEASURED else None
                measured += 1
                if shared is None:
                    out.append(E.issue("warning", a, f"{na} and {nb} may clash: their bounding boxes overlap by at least {depth * 1000:.0f} mm in every direction (the solids themselves could not be compared)", "geometry"))
                elif shared[1] > PENETRATION:
                    out.append(E.issue("warning", a, f"{na} and {nb} clash: they share {shared[0]:.4g} m³, at least {shared[1] * 1000:.0f} mm in every direction", "geometry"))
                else:
                    continue                                                # the boxes overlap, the solids do not (a table in a doorway)
                if len(out) >= MAX_REPORTED:
                    out.append(E.issue("info", a, f"Only the first {MAX_REPORTED} candidate clashes are listed", "geometry"))
                    return out
    return out


def coordination(project: Any) -> list[dict[str, str]]:
    return duplicates(project) + overlapping_openings(project) + associations(project) + clashes(project)
