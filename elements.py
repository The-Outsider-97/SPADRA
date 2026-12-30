"""Building elements: walls with real openings, doors, windows, floors, roofs and beams.

Every element is stored as **parameters** (in the SGEO object's ``spadra:`` metadata) and its geometry is derived from them by
``regenerate``. So editing a parameter, moving a wall, or deleting a door always leaves the model consistent, and the floor plan,
the 3D view and the schedules all read the same parameters. Lengths in metadata are metres; the project's drawing unit only appears at
the edges (commands in, plan overlay out).

Hosting: a door or window records the id of its wall (``host``) and where along it (``offset`` from the wall's start to the opening's
centre). The wall's mesh has the opening cut through it; moving, lengthening or re-levelling the wall moves its openings with it, and
anything that would no longer fit (a wall shortened past a door, two openings overlapping) is refused as a whole.
"""
from __future__ import annotations

import copy
import math
import re
from typing import Any, Callable, Mapping, NamedTuple, Sequence

from ..tools.errors import BadRequest, NotFound
from ..tools.validation import number, text
from src.utils.spatial_formats.common.errors import SpatialFormatError

from . import geometry as G
from . import sfb as SF
from . import classifications as CL
from . import viewrange as VR
from . import hardware as HW
from . import window_ops as WO

NS = "spadra"
MATERIALS = ("Concrete", "Timber", "Glass", "Masonry", "Steel", "Plasterboard")
MATERIAL_COLORS = {"Reinforced concrete": "#8E939B", "Concrete": "#B8BABF", "Timber": "#B3804D", "Glass": "#8CBFE0", "Masonry": "#B86B57", "Steel": "#808FA3", "Aluminium": "#B9C0C8", "Plasterboard": "#EBE8E0"}
BEAM_MATERIALS = ("Steel", "Concrete", "Timber")
CUT_HEIGHT = 1.5                      # default cut plane, relative to the associated level (metres)
DOOR_LEAF = 0.05                      # thickness of the drawn door leaf, m
MIN_OPENING_ANGLE, MAX_OPENING_ANGLE = 5.0, 170.0     # degrees: how far a hinged leaf is drawn open in plan (a leaf folded flat against the wall is not a swing)
DEFAULT_OPENING_ANGLE = 90.0
GLASS = 0.03                          # thickness of the drawn glazing panel, m
ROOF_TYPES = {"flat": "Flat Roof", "shed": "Shed Roof", "gable": "Gable Roof", "hip": "Hip Roof"}      # the four everyday roofs; each can be changed to another later
OPENINGS = ("door", "window")
DEPTH_REFS = ("centre", "near", "far", "custom")   # across the wall, by its directed path: near = the right-hand face, far = the left-hand face (see depth_shift)
SLIDE_MOUNTS = ("surface", "pocket")               # a leaf on a track in front of the wall face, or one that slides into a cavity inside the wall
SLIDE_DIRECTIONS = ("left", "right", "both")      # as seen from the face the leaf runs on; "both" is a bi-parting pair
SLIDE_GAP = 0.02                                   # m: between a sliding leaf and the wall face, and between two rails
RAIL = 0.04                                        # m: the drawn track above a surface-mounted sliding door
WINDOW_OPERATIONS = WO.TYPES                       # the seven families (window_ops.py); a window saved with "fixed" or "casement" reads unchanged
SPECIAL = ("wall", "door", "window", "roof_window", "opening_profile", "floor", "roof", "structural", "room", "stair", "generic", "extrusion", "void", "sweep", "gutter", "downpipe", "foundation", "curtainwall", "drain", "flashing")
FORMS = ("extrusion", "void", "sweep")                     # solids made from a profile (see forms.py)
FLOOR_TYPES = ("Generic Floor", "Structural Slab")
IDENTITY = [1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0]
DEFAULT_MATERIALS = {"wall": "Concrete", "floor": "Concrete", "roof": "Concrete", "beam": "Steel", "structural": "Steel", "foundation": "Concrete", "curtainwall": "Aluminium", "gutter": "Aluminium", "downpipe": "Aluminium", "flashing": "Aluminium"}
FLOOR_CATEGORIES = ("floor", "roof", "foundation", "structural", "curtainwall", "gutter", "downpipe", "flashing")


def default_material(project: Any, category: str) -> str:
    """Project material override, then the category default, then the general fallback."""
    return (project.manifest.get("default_materials") or {}).get(category) or DEFAULT_MATERIALS.get(category) or MATERIALS[0]


def default_color(project: Any, category: str) -> str | None:
    """Color of the selected default material, honoring project-level overrides."""
    material = default_material(project, category)
    return (project.manifest.get("material_colors") or {}).get(material) or MATERIAL_COLORS.get(material)


# ---------------------------------------------------------------------------------------------------------------------- access
def meta_of(project: Any, oid: str) -> dict[str, Any]:
    """A detached copy of one element's metadata. Only the metadata is copied: ``model.get`` copies the whole object with its mesh, which made every
    parameter read as slow as copying the geometry."""
    raw = getattr(project.model, "_model", None)
    if raw is not None and hasattr(raw, "objects") and hasattr(raw, "_mutation_lock"):
        with raw._mutation_lock:
            for obj in raw.objects:
                if obj["id"] == oid:
                    return copy.deepcopy(obj.get("metadata") or {})
        raise NotFound(f"Element {oid} does not exist")
    try:
        return project.model.get(oid)["metadata"]
    except SpatialFormatError as exc:
        raise NotFound(f"Element {oid} does not exist") from exc


def select_meta(project: Any, keep: Callable[[Mapping[str, Any]], Any]) -> list[tuple[str, dict[str, Any]]]:
    """(id, detached metadata) of the elements whose metadata ``keep`` accepts, in document order. One pass that copies only the matches:
    asking element by element with :func:`meta_of` is quadratic. ``keep`` reads the live metadata and must not change it."""
    raw = getattr(project.model, "_model", None)
    if raw is not None and hasattr(raw, "objects") and hasattr(raw, "_mutation_lock"):
        with raw._mutation_lock:
            return [(obj["id"], copy.deepcopy(obj.get("metadata") or {})) for obj in raw.objects if keep(obj.get("metadata") or {})]
    return [(oid, meta) for oid in element_ids(project) if keep(meta := meta_of(project, oid))]


def peek(project: Any, ids: Sequence[str]) -> dict[str, Mapping[str, Any]]:
    """The records of many elements, found in one pass and **not copied**: for reading only. Ids that do not exist are left out."""
    wanted = set(ids)
    raw = getattr(project.model, "_model", None)
    if raw is not None and hasattr(raw, "objects") and hasattr(raw, "_mutation_lock"):
        with raw._mutation_lock:
            return {obj["id"]: obj for obj in raw.objects if obj["id"] in wanted}
    return {oid: project.model.get(oid) for oid in wanted if alive(project, oid)}


def category(project: Any, oid: str) -> str:
    return str(meta_of(project, oid).get(f"{NS}:category", "generic"))


def m(meta: Mapping[str, Any], key: str, default: Any = None) -> Any:
    return meta.get(f"{NS}:{key}", default)


def color(value: Any) -> str | None:
    """A normalized sRGB color, or None to remove an appearance override."""
    if value is None or value == "":
        return None
    if not isinstance(value, str) or re.fullmatch(r"#[0-9a-fA-F]{6}", value) is None:
        raise BadRequest("A material color must be a six-digit HEX value such as #4477AA, or empty to reset")
    return value.upper()


def appearance_color(project: Any, meta: Mapping[str, Any], oid: str | None = None) -> str | None:
    """Instance override takes precedence over a project-level material appearance."""
    material = m(meta, "material")
    if m(meta, "category") == "foundation":                                          # concrete with declared bars is shown as reinforced concrete
        from . import foundations as FD
        material = FD.display_material(meta)
    base = m(meta, "color") or project.manifest.get("material_colors", {}).get(material) or MATERIAL_COLORS.get(material)
    from . import parametric_properties as PP
    rule = PP.appearance_rule(project, meta, oid)
    return rule["top"] if rule and rule["mode"] == "solid" else base


def all_ids(doc: Any, **query: Any) -> list[str]:
    """Every id matching a query. SGEO and SDRW cap one query at ``MAX_QUERY_LIMIT`` (10,000); that limit is respected, so page."""
    out: list[str] = []
    while True:
        page = doc.query_ids(limit=10_000, offset=len(out), **query)
        out.extend(page)
        if len(page) < 10_000:
            return out


def element_ids(project: Any) -> list[str]:
    return all_ids(project.model)


def hosted(project: Any, wall_id: str) -> list[str]:
    """The doors and windows in a wall, in document order. SGEO filters on the metadata itself, so no element is copied to find them."""
    return list(project.model.query_ids(metadata={f"{NS}:host": wall_id}, limit=10_000))


def level_elevation(project: Any, level_id: str) -> float:
    return float(project.level(level_id)["elevation"])


def _attach(project: Any, oid: str, values: Mapping[str, Any]) -> None:
    project.model.attach_semantics(oid, dict(values), namespace=NS)


def _unchanged(old: Any, new: Any) -> bool:
    return type(old) is type(new) and old == new


def _refresh_meta(project: Any, oid: str, values: Mapping[str, Any]) -> None:
    """:func:`_attach` for derived values, written only when they differ. Every write to the model re-validates the whole document, so a rebuild that
    rewrote what was already there made each edit cost the square of the number of openings in the wall."""
    have = project.model.get(oid)["metadata"]
    if not all(f"{NS}:{k}" in have and _unchanged(have[f"{NS}:{k}"], v) for k, v in values.items()):
        _attach(project, oid, values)


def _refresh_solid(project: Any, oid: str, geometry: Mapping[str, Any], transform: list[float] | None = None) -> None:
    """Store a rebuilt solid and, when given, its transform: only the parts that differ from what is stored."""
    have = project.model.get(oid)
    changes: list[dict[str, Any]] = []
    if have.get("geometry") != geometry:
        changes.append({"op": "geometry", "id": oid, "value": dict(geometry)})
    if transform is not None and list(have.get("transform") or IDENTITY) != list(transform):
        changes.append({"op": "transform", "id": oid, "value": list(transform)})
    if changes:                                                                 # one write: each one validates the whole model
        project.model.apply(changes)


def _rot(angle: float, cx: float, cy: float, cz: float) -> list[float]:
    c, s = math.cos(angle), math.sin(angle)
    return [c, -s, 0.0, cx, s, c, 0.0, cy, 0.0, 0.0, 1.0, cz, 0.0, 0.0, 0.0, 1.0]


def _positive_volume(mesh: G.Mesh) -> G.Mesh:
    """Make the faces face outwards whatever the mapping that produced them did to the winding."""
    verts, faces = mesh
    total = 0.0
    for a, b, c in faces:
        A, B, C = verts[a], verts[b], verts[c]
        total += A[0] * (B[1] * C[2] - B[2] * C[1]) - A[1] * (B[0] * C[2] - B[2] * C[0]) + A[2] * (B[0] * C[1] - B[1] * C[0])
    return (verts, faces) if total >= 0 else (verts, [[a, c, b] for a, b, c in faces])


def _set_mesh(project: Any, oid: str, mesh: G.Mesh, transform: list[float] | None = None) -> None:
    """Store a mesh. Given world-space vertices and no transform, the mesh is stored around its own centre with a translation back to place,
    so the element's origin is its centre: an animated turn or scale then happens about the element itself, not about the model origin."""
    verts, faces = mesh
    if transform is None and verts:
        lo = [min(v[i] for v in verts) for i in range(3)]
        hi = [max(v[i] for v in verts) for i in range(3)]
        c = [(lo[i] + hi[i]) / 2 for i in range(3)]
        verts = [(v[0] - c[0], v[1] - c[1], v[2] - c[2]) for v in verts]
        transform = [1.0, 0.0, 0.0, c[0], 0.0, 1.0, 0.0, c[1], 0.0, 0.0, 1.0, c[2], 0.0, 0.0, 0.0, 1.0]
    _refresh_solid(project, oid, {"kind": "mesh", "vertices": [list(v) for v in verts], "faces": [list(f) for f in faces]}, transform or IDENTITY)


# ------------------------------------------------------------------------------------------------------------------------ walls
def wall_frame(project: Any, oid: str) -> dict[str, Any]:
    """Everything about a wall's placement: ends, length, angle, mid point and base elevation (all metres / radians), and how its
    two ends are joined to the walls they meet (``ends``, see ``wall_joins``)."""
    meta = meta_of(project, oid)
    if m(meta, "category") != "wall":
        raise BadRequest("That element is not a wall")
    start, end = tuple(m(meta, "start")), tuple(m(meta, "end"))
    length = math.dist(start, end)
    stored = m(meta, "ends") or G.SQUARE_ENDS
    return {"start": start, "end": end, "length": length, "angle": math.atan2(end[1] - start[1], end[0] - start[0]),
            "lean_angle": float(m(meta, "lean_angle", 0.0)) if m(meta, "lean_enabled", False) else 0.0,
            "mid": ((start[0] + end[0]) / 2, (start[1] + end[1]) / 2), "thickness": float(m(meta, "thickness")), "height": float(m(meta, "height")),
            "base": level_elevation(project, m(meta, "level")) + float(m(meta, "base_offset", 0.0)), "meta": meta,
            "top": [(float(a), float(b)) for a, b in (m(meta, "top_profile") or ())],
            "ends": ((float(stored[0][0]), float(stored[0][1])), (float(stored[1][0]), float(stored[1][1])))}


# ---------------------------------------------------------------------------------------------------------------------- wall joints
JOIN_TOLERANCE = 0.002            # m: wall ends closer than this are one point; an end this close to the side of a wall meets it


class _WallRow(NamedTuple):
    level: str
    start: tuple[float, float]
    end: tuple[float, float]
    thickness: float
    joins: tuple[str, ...]


def _wall_table(project: Any) -> dict[str, _WallRow]:
    """Every wall in the project, read in one pass over the scene without copying any geometry (SGEO's ``get`` copies, and scans, per call)."""
    scene = project.model._model
    out: dict[str, _WallRow] = {}
    with scene._mutation_lock:
        for obj in scene.objects:
            meta = obj.get("metadata") or {}
            if meta.get(f"{NS}:category") == "wall":
                start, end = tuple(meta[f"{NS}:start"]), tuple(meta[f"{NS}:end"])
                if math.dist(start, end) > 1e-6:
                    out[obj["id"]] = _WallRow(str(meta.get(f"{NS}:level")), start, end, float(meta[f"{NS}:thickness"]), tuple(meta.get(f"{NS}:joins") or ()))
    return out


def _distance_to_segment(p: tuple[float, float], a: tuple[float, float], b: tuple[float, float]) -> tuple[float, float]:
    """(distance from p to the segment ab, position of p's foot along ab from a)."""
    along = G.dot(G.sub(p, a), G.unit(G.sub(b, a)))
    return G.nearest_on_segment(p, a, b)[1], along


def wall_joins(project: Any, oid: str, table: Mapping[str, _WallRow] | None = None) -> dict[str, Any]:
    """How a wall's two ends meet other walls on its level, from the walls' own parameters (nothing is stored but the result).

    * Walls that end at the same point meet in a mitre (two walls, at any angle) or face to face round the point (three or more).
    * A wall that ends on the side of another (a T) is cut, slanted if need be, flush to that wall's near face; the through wall is untouched.
    * Anything else - walls that merely come near, walls that run along each other - is left square.

    Returns ``{"ends": ((start +y, start -y), (end +y, end -y)), "with": [ids that shaped it]}`` in the wall's own frame."""
    f = wall_frame(project, oid)
    level = str(m(f["meta"], "level"))
    rows = {k: row for k, row in (table if table is not None else _wall_table(project)).items() if row.level == level}     # walls join on their own level only
    return join_ends(rows, oid, f["start"], f["end"], f["thickness"], corner_modes=project.manifest.get("wall_corners", {}))


CORNER_MODES = ("through_selected", "through_other", "stepped_open", "miter")


def _corner_key(oid: str, start: bool, other: str, other_start: bool) -> str:
    """Stable end-to-end key; wall identity and endpoint do not depend on geometry or view."""
    return "|".join(sorted((f"{oid}:{'start' if start else 'end'}", f"{other}:{'start' if other_start else 'end'}")))


def _corner_mode_for(corner_modes: Mapping[str, str], key: str, oid: str) -> str:
    """Convert canonical first/second wall priority to the wall being evaluated."""
    saved = corner_modes.get(key, "miter")
    if saved in ("stepped_open", "miter"):
        return saved
    first = key.split("|", 1)[0].rsplit(":", 1)[0]
    return "through_selected" if (saved == "first_through") == (first == oid) else "through_other"


def _far_corner_ends(d: G.Point, t: float, other_d: G.Point, other_t: float) -> tuple[float, float] | None:
    """Trim a through-wall to the FAR face of the crossing wall (its butt end stops at our near face).

    This is a true end-face plane intersection, not an outline-only extension; unequal widths and non-right-angle corners
    produce the appropriate slanted end instead of an overlapped square. Values are in the wall's inward local frame.
    """
    if abs(G.cross(other_d, d)) < math.sin(G.MIN_BUTT_ANGLE):
        return None
    nearest = 1 if G.cross(other_d, d) > 0 else -1
    far_face = G.mul(G.left(other_d), -nearest * other_t / 2)
    result = []
    for face_side in (+1, -1):
        hit = G.intersect_lines(G.mul(G.left(d), face_side * t / 2), d, far_face, other_d)
        if hit is None or abs(hit[0]) > G.MITER_LIMIT * max(t, other_t):
            return None
        result.append(-hit[0])
    return result[0], result[1]


def join_ends(table: Mapping[str, _WallRow], oid: str, start: tuple[float, float], end: tuple[float, float], t: float,
              *, corner_modes: Mapping[str, str] | None = None) -> dict[str, Any]:
    """The joint rule for any thick line (a wall, a strip foundation): how the two ends of ``oid`` (from ``start`` to ``end``, ``t`` thick) meet the other
    lines of ``table`` (already limited to one level). See ``wall_joins`` for what is returned."""
    length = math.dist(start, end)
    u = G.unit(G.sub(end, start)) if length > 1e-9 else (1.0, 0.0)
    ends: list[tuple[float, float]] = []
    shaped: set[str] = set()
    for at_start, point, d in ((True, start, u), (False, end, (-u[0], -u[1]))):
        members = [(oid, d, t)]
        for xid, row in table.items():
            if xid == oid:
                continue
            for near, far in ((row.start, row.end), (row.end, row.start)):
                if math.dist(near, point) <= JOIN_TOLERANCE:
                    members.append((xid, G.unit(G.sub(far, near)), row.thickness))
                    shaped.add(xid)
                    break
        # At a T (or a cross) whose centre-line consists of two collinear,
        # equally thick walls, those two walls form the uninterrupted run.
        # The other arms butt against its faces.  A radial mitre of all three
        # arms leaves a small triangular void at the node and interrupts the
        # continuous run even though the walls have separate identities.
        through: tuple[str, str, tuple[float, float], float] | None = None
        if len(members) >= 3:
            pairs = []
            for i, (aid, ad, at) in enumerate(members):
                for bid, bd, bt in members[i + 1:]:
                    if abs(G.cross(ad, bd)) <= 1e-7 and G.dot(ad, bd) < -1 + 1e-7 and abs(at - bt) <= 1e-7:
                        pairs.append((min(aid, bid), max(aid, bid), ad, at))
            if pairs:
                through = min(pairs, key=lambda pair: (pair[0], pair[1]))
        style_ends: tuple[float, float] | None = None
        if len(members) == 2 and corner_modes:
            other_id, other_d, other_t = members[1]
            other_row = table[other_id]
            other_at_start = math.dist(other_row.start, point) <= JOIN_TOLERANCE
            key = _corner_key(oid, at_start, other_id, other_at_start)
            if key in corner_modes:
                mode = _corner_mode_for(corner_modes, key, oid)
                if mode == "stepped_open" or mode == "through_other":
                    style_ends = G.butt_ends(d, t, point, other_d, point, other_t)
                elif mode == "through_selected":
                    style_ends = _far_corner_ends(d, t, other_d, other_t)
                # A saved miter uses the ordinary exact miter evaluator.
        if style_ends is not None:
            left_right: tuple[float, float] | None = style_ends
        elif through and oid in through[:2]:
            left_right: tuple[float, float] | None = (0.0, 0.0)
        elif through:
            left_right = G.butt_ends(d, t, point, through[2], point, through[3])
        else:
            left_right = G.miter_node(members)[oid] if len(members) > 1 else None
        if left_right is None:                                                 # no wall ends here: does this end touch the side of one?
            best: tuple[float, str] | None = None
            for xid, row in table.items():
                if xid == oid:
                    continue
                dist, along = _distance_to_segment(point, row.start, row.end)
                if JOIN_TOLERANCE < along < math.dist(row.start, row.end) - JOIN_TOLERANCE and dist <= row.thickness / 2 + JOIN_TOLERANCE \
                        and (best is None or dist < best[0]):
                    best = (dist, xid)
            if best is not None:
                row = table[best[1]]
                axis = G.unit(G.sub(row.end, row.start))
                butt = G.butt_ends(d, t, point, axis, _foot(point, row, axis), row.thickness)
                if butt is not None:
                    left_right, shaped = butt, shaped | {best[1]}
        left, right = (round(v, 9) + 0.0 for v in (left_right if left_right is not None else (0.0, 0.0)))     # +0.0: no -0.0 in the stored joint
        # "left" and "right" above are looking along d, into the wall; the wall's own +y face is on the left at its start, the right at its end
        ends.append((left, right) if at_start else (right, left))
    return {"ends": (ends[0], ends[1]), "with": sorted(shaped)}


def wall_corner_controls(project: Any, oid: str, scale: float = 1.0,
                         table: Mapping[str, _WallRow] | None = None) -> list[dict[str, Any]]:
    """Two-wall, non-collinear endpoint corners, with one contextual control per end.

    T/cross junctions are excluded: those use the multi-wall priority resolver and
    must not be silently converted into two-wall schematic corner treatments.
    """
    fr = wall_frame(project, oid)
    table = table if table is not None else _wall_table(project)
    level = str(m(fr["meta"], "level"))
    styles = project.manifest.get("wall_corners", {})
    out = []
    for at_start, point, opposite in ((True, fr["start"], fr["end"]), (False, fr["end"], fr["start"])):
        d = G.unit(G.sub(opposite, point))
        matches = []
        for other, row in table.items():
            if other == oid or row.level != level:
                continue
            for other_at_start, near, far in ((True, row.start, row.end), (False, row.end, row.start)):
                if math.dist(near, point) <= JOIN_TOLERANCE:
                    other_d = G.unit(G.sub(far, near))
                    matches.append((other, other_at_start, other_d))
                    break
        if len(matches) != 1:
            continue
        other, other_at_start, other_d = matches[0]
        if abs(G.cross(d, other_d)) < math.sin(G.MIN_BUTT_ANGLE):
            continue
        key = _corner_key(oid, at_start, other, other_at_start)
        out.append({"endpoint": "start" if at_start else "end", "other": other,
                    "point": [round(point[0] * scale, 9), round(point[1] * scale, 9)],
                    "mode": _corner_mode_for(styles, key, oid)})
    return out


def set_wall_corner_mode(project: Any, oid: str, other: str, endpoint: str, mode: Any) -> None:
    """Persist the selected corner policy with stable wall+end references, then rebuild both independent solids."""
    if mode not in CORNER_MODES:
        raise BadRequest("Wall corner connection must be through_selected, through_other, stepped_open or miter")
    if endpoint not in ("start", "end"):
        raise BadRequest("Wall corner endpoint must be start or end")
    match = next((c for c in wall_corner_controls(project, oid) if c["other"] == other and c["endpoint"] == endpoint), None)
    if match is None:
        raise BadRequest("These walls do not form a two-wall endpoint corner", hint="Select a wall corner in plan; multi-wall junctions use the junction resolver")
    point = tuple(wall_frame(project, oid)[endpoint])
    om = wall_frame(project, other)
    other_at_start = math.dist(om["start"], point) <= JOIN_TOLERANCE
    key = _corner_key(oid, endpoint == "start", other, other_at_start)
    first = key.split("|", 1)[0].rsplit(":", 1)[0]
    canonical = mode if mode in ("stepped_open", "miter") else (
        "first_through" if (mode == "through_selected") == (oid == first) else "second_through")
    styles = project.manifest.setdefault("wall_corners", {})
    if canonical == "miter":
        styles.pop(key, None)
    else:
        styles[key] = canonical
    regenerate_wall(project, oid)


def _foot(point: tuple[float, float], row: _WallRow, axis: tuple[float, float]) -> tuple[float, float]:
    """The point on the axis of a wall nearest to ``point``."""
    along = G.dot(G.sub(point, row.start), axis)
    return (row.start[0] + axis[0] * along, row.start[1] + axis[1] * along)


def _touching(table: Mapping[str, _WallRow], oid: str, level: str, start: tuple[float, float], end: tuple[float, float], thickness: float) -> set[str]:
    """The walls whose shape depends on a wall at this place: those it shaped (on any level: it may just have left theirs), and those on
    its level that end on it or at its ends."""
    out: set[str] = {x for x, row in table.items() if oid in row.joins}
    for xid, row in table.items():
        if xid == oid or row.level != level:
            continue
        if any(math.dist(p, q) <= JOIN_TOLERANCE for p in (start, end) for q in (row.start, row.end)) or \
                any(_distance_to_segment(q, start, end)[0] <= thickness / 2 + JOIN_TOLERANCE for q in (row.start, row.end)):
            out.add(xid)
    return out


def opening_span(meta: Mapping[str, Any]) -> tuple[float, float, float, float]:
    """(x0, x1, sill, head): along the wall from its start, and up from its base, in metres."""
    centre, width, height, sill = float(m(meta, "offset")), float(m(meta, "width")), float(m(meta, "height")), float(m(meta, "sill", 0.0))
    return centre - width / 2, centre + width / 2, sill, sill + height


def frame_depth_offset(meta: Mapping[str, Any]) -> float:
    """The frame's own offset across the wall (m, + toward the far face). A door or window saved before frame and leaf were separate has only the single
    ``depth_offset``, which moved both: it is what each falls back to, so an older project looks exactly as it did."""
    v = m(meta, "frame_depth_offset")
    return float(m(meta, "depth_offset", 0.0) if v is None else v)


def leaf_depth_offset(meta: Mapping[str, Any]) -> float:
    """The leaf's own offset across the wall (m, + toward the far face); falls back to the legacy ``depth_offset`` like ``frame_depth_offset``."""
    v = m(meta, "leaf_depth_offset")
    return float(m(meta, "depth_offset", 0.0) if v is None else v)


def depth_shift(meta: Mapping[str, Any], wall_thickness: float, component: float, which: str = "leaf") -> float:
    """Where the middle of a door or window component ``component`` thick sits across its wall, in metres from the wall's centre line.

    The wall's directed path (start to end) gives the sides: **near** is the right-hand face, **far** the left-hand face, and a positive value moves
    toward the far face. ``depth_ref`` picks what the offset is measured from: *near* puts the component's near face flush with the wall's near face,
    *far* likewise, *centre* and *custom* start on the centre line; the offset is then added in every case. The reference plane is the same for the
    frame and the leaf, but each has its own offset: ``which`` is ``"frame"`` (``frame_depth_offset``) or ``"leaf"`` (``leaf_depth_offset``)."""
    room = max(0.0, wall_thickness / 2 - component / 2)
    ref = str(m(meta, "depth_ref", "centre"))
    offset = frame_depth_offset(meta) if which == "frame" else leaf_depth_offset(meta)
    return {"near": -room, "far": room}.get(ref, 0.0) + offset


def slide_toward(direction: str, face: int) -> str:
    """Which end of the wall a sliding leaf travels to. "Left" and "right" are as a person standing on the face the leaf runs on sees it: on the far
    (left-hand) face of the directed path, right is toward the wall's start; on the near face, toward its end."""
    right = "start" if face > 0 else "end"
    left = "end" if face > 0 else "start"
    return right if direction == "right" else left


def sliding_of(meta: Mapping[str, Any]) -> dict[str, Any]:
    return dict(m(meta, "sliding") or {})


def _slide_y(meta: Mapping[str, Any], panel: Mapping[str, Any], wall_t: float, leaf: float) -> float:
    """Across-the-wall position (m from the centre line) of a sliding leaf in its closed position."""
    sl = sliding_of(meta)
    layer, layers = int(panel.get("layer", 0)), int(sl.get("layers", 1))
    if sl.get("mount", "surface") == "pocket":
        return depth_shift(meta, wall_t, leaf) + (layer - (layers - 1) / 2) * (leaf + SLIDE_GAP)
    return int(panel.get("swing", 1)) * (wall_t / 2 + SLIDE_GAP + leaf / 2 + layer * (leaf + SLIDE_GAP))


def _profile_depth(profile: Mapping[str, Any], wall_t: float) -> float:
    return wall_t if m(profile, "depth_mode", "host") == "host" else float(m(profile, "depth"))


def _profile_shift(opening: Mapping[str, Any], profile: Mapping[str, Any], wall_t: float) -> float:
    """Where the frame's middle stands across the wall: the depth reference, then the door's or window's *frame* depth offset."""
    return depth_shift(opening, wall_t, _profile_depth(profile, wall_t), "frame")


def _leaf_shift_in_frame(opening: Mapping[str, Any], profile: Mapping[str, Any], wall_t: float) -> float:
    """Where the leaf's middle stands across the wall when it has a frame: centred in the frame's depth at the depth reference, then the *leaf* depth offset.
    The frame's own offset does not enter, so the two move independently."""
    return depth_shift(opening, wall_t, _profile_depth(profile, wall_t), "leaf")


def leaf_layout(project: Any, oid: str, wall_t: float, meta: Mapping[str, Any] | None = None, _depth: float | None = None) -> dict[str, Any]:
    """The one place that says where a door's or window's leaf is and how big it is, for the 3D solid, the plan symbol, the elevation symbol and the checks.

    ``raw_x0 .. raw_x1`` is the nominal opening along the wall; ``x0 .. x1`` and ``z0 .. z1`` the effective leaf, which is the opening less the frame's face width
    and the clearance when the opening has a frame; ``y_leaf`` and ``y_frame`` are where the leaf and the frame stand across the wall (m from the centre line,
    + toward the far face; ``y_frame`` is None without a frame). The hinge axis is vertical at ``(hinge_x, y_hinge)``: on the hinge edge of the leaf, on the leaf's
    face toward the side it swings to (``y_leaf + swing * thickness / 2``). That is where a real hinge pin is: the leaf turns away from the jamb instead of
    scraping it, and the plan's arc starts at that point, on the leaf, not on the wall face."""
    meta = meta if meta is not None else meta_of(project, oid)
    door = m(meta, "category") == "door"
    raw_x0, raw_x1, z0, z1 = opening_span(meta)
    x0, x1 = raw_x0, raw_x1
    profile = opening_profile(project, oid)
    thickness = _depth if _depth is not None else (DOOR_LEAF if door else GLASS)
    y_leaf = depth_shift(meta, wall_t, thickness, "leaf")
    y_frame = None
    inset = clearance = 0.0
    if profile:
        pm = meta_of(project, profile)
        inset, clearance = float(m(pm, "face_width")), float(m(pm, "clearance", 0.003))
        x0, x1 = x0 + inset + clearance, x1 - inset - clearance
        z0, z1 = z0 + (inset if not door else 0.0) + clearance, z1 - inset - clearance
        y_leaf = _leaf_shift_in_frame(meta, pm, wall_t)
        y_frame = _profile_shift(meta, pm, wall_t)
    lay = {"raw_x0": raw_x0, "raw_x1": raw_x1, "x0": x0, "x1": x1, "z0": z0, "z1": z1, "y_leaf": y_leaf, "y_frame": y_frame, "frame": profile,
           "frame_width": inset, "clearance": clearance, "thickness": thickness, "hinge_x": x0 if m(meta, "hinge", "start") == "start" else x1,
           "y_hinge": y_leaf + int(m(meta, "swing", 1)) * thickness / 2, "wall_thickness": wall_t}
    if door and _depth is None and m(meta, "panel_asset") and not has_panels(meta):      # a custom door panel is as deep as it is fitted: the hinge and the swing arc follow it
        from . import panel_assets as PA
        depth = PA.leaf_depth(project, meta, x1 - x0, z1 - z0, wall_t)
        if depth is not None and abs(depth - thickness) > 1e-9:
            return leaf_layout(project, oid, wall_t, meta, depth)
    return lay


def map_span(lay: Mapping[str, Any], a: float, b: float) -> tuple[float, float]:
    """A span along the wall inside the nominal opening (a panel's), fitted into the effective leaf span: the identity when there is no frame."""
    raw = lay["raw_x1"] - lay["raw_x0"]
    if raw <= 1e-12:
        return a, b
    k = (lay["x1"] - lay["x0"]) / raw
    return lay["x0"] + (a - lay["raw_x0"]) * k, lay["x0"] + (b - lay["raw_x0"]) * k


WALL_REFS = ("near", "centre", "far")


def ref_sign(ref: Any) -> int:
    """+1 when the reference line is the wall's near (right-hand) face, -1 when it is the far (left-hand) face, 0 for the centre line. The directed
    path start -> end defines "near" and "far": looking along it, the near face is on the right."""
    return {"near": 1, "far": -1}.get(str(ref), 0)


def _wall_normal(start: Any, end: Any) -> tuple[float, float]:
    d = math.dist(start, end)
    return (-(end[1] - start[1]) / d, (end[0] - start[0]) / d) if d > 1e-12 else (0.0, 1.0)


def reference_shift(meta: Mapping[str, Any], thickness: float | None = None) -> float:
    """How far (m, along the wall's left normal) the centre line lies from its reference line: the offset, plus half the thickness when the line is a face."""
    t = float(m(meta, "thickness")) if thickness is None else thickness
    return float(m(meta, "reference_offset", 0.0)) + ref_sign(m(meta, "reference", "centre")) * t / 2


def wall_reference_line(meta: Mapping[str, Any]) -> tuple[tuple[float, float], tuple[float, float]]:
    """The line the wall was placed on (what a person drew, snapped to and dimensions from), derived from the centre line, which stays the authority."""
    start, end = m(meta, "start"), m(meta, "end")
    nx, ny = _wall_normal(start, end)
    k = reference_shift(meta)
    return (start[0] - nx * k, start[1] - ny * k), (end[0] - nx * k, end[1] - ny * k)


def _move_end(project: Any, wid: str, which: str, point: tuple[float, float]) -> None:
    """Move one end of a wall along its own line, leaving what is hosted in it where it was (offsets are measured from the start)."""
    meta = meta_of(project, wid)
    start, end = m(meta, "start"), m(meta, "end")
    if which == "start":
        ux, uy = G.unit(G.sub(end, start))
        along = (point[0] - start[0]) * ux + (point[1] - start[1]) * uy
        for hid in hosted(project, wid):
            _attach(project, hid, {"offset": float(m(meta_of(project, hid), "offset")) - along})
    _attach(project, wid, {which: [float(point[0]), float(point[1])]})


def _line_cross(p: Any, d: Any, q: Any, e: Any) -> tuple[float, float] | None:
    det = d[0] * e[1] - d[1] * e[0]
    if abs(det) < 1e-3 * math.hypot(*d) * math.hypot(*e):
        return None
    k = ((q[0] - p[0]) * e[1] - (q[1] - p[1]) * e[0]) / det
    return (p[0] + d[0] * k, p[1] + d[1] * k)


def _shift_centre(project: Any, oid: str, d: float) -> set[str]:
    """Move a wall sideways by ``d`` m (along its left normal). A corner it forms with exactly one other wall keeps its shape: both walls' ends move to
    where their centre lines now cross (the other wall's end moves along its own line, what is hosted in it staying put). Returns the walls whose ends moved."""
    meta = meta_of(project, oid)
    start, end = tuple(m(meta, "start")), tuple(m(meta, "end"))
    if math.dist(start, end) <= 1e-6 or abs(d) < 1e-12:
        return set()
    nx, ny = _wall_normal(start, end)
    new = {"start": (start[0] + nx * d, start[1] + ny * d), "end": (end[0] + nx * d, end[1] + ny * d)}
    table, moved = _wall_table(project), set()
    level, direction = str(m(meta, "level")), (end[0] - start[0], end[1] - start[1])
    for which, old in (("start", start), ("end", end)):
        others = [(wid, row) for wid, row in table.items()
                  if wid != oid and row.level == level and (math.dist(row.start, old) <= JOIN_TOLERANCE or math.dist(row.end, old) <= JOIN_TOLERANCE)]
        if len(others) == 1:
            wid, row = others[0]
            cross = _line_cross(new["start"], direction, row.start, (row.end[0] - row.start[0], row.end[1] - row.start[1]))
            if cross is not None and math.dist(cross, new[which]) <= max(1.0, 20 * abs(d)):
                at_start = math.dist(row.start, old) <= JOIN_TOLERANCE
                new[which] = cross
                _move_end(project, wid, "start" if at_start else "end", cross)
                moved.add(wid)
    _attach(project, oid, {"start": [float(c) for c in new["start"]], "end": [float(c) for c in new["end"]]})
    return moved


def _sync_reference(project: Any, oid: str) -> set[str]:
    """When a wall that is placed by a face (or with an offset) changes thickness, its reference line stays where it was and the centre line follows,
    so a wall drawn along its outer face keeps that face. Returns the other walls whose ends moved with its corners (to rebuild)."""
    meta = meta_of(project, oid)
    t, before = float(m(meta, "thickness")), m(meta, "ref_thickness")
    if before is None or abs(float(before) - t) < 1e-9:
        if before is None and m(meta, "reference") is not None:
            _attach(project, oid, {"ref_thickness": t})
        return set()
    _attach(project, oid, {"ref_thickness": t})
    return _shift_centre(project, oid, ref_sign(m(meta, "reference", "centre")) * (t - float(before)) / 2)


def set_wall_reference(project: Any, oid: str, reference: Any = None, offset: Any = None) -> set[str]:
    """Change what a wall is placed by. The reference line stays where it is and the wall moves to sit as the new setting says (near/far: that face is
    on the line; centre: the line runs down the middle), so nothing is placed twice: only the centre line, the one authority, changes."""
    meta = meta_of(project, oid)
    new_ref = str(m(meta, "reference", "centre")) if reference is None else _choice(reference, WALL_REFS, "reference")
    new_off = float(m(meta, "reference_offset", 0.0)) if offset is None else number(offset, "reference offset", -100000, 100000) / 1000.0
    t = float(m(meta, "thickness"))
    delta = (new_off + ref_sign(new_ref) * t / 2) - reference_shift(meta, t)
    _attach(project, oid, {"reference": new_ref, "reference_offset": new_off, "ref_thickness": t})
    return _shift_centre(project, oid, delta)


def join_drawn_corners(project: Any, oid: str) -> set[str]:
    """A wall drawn from or to the end of another wall's reference line makes a corner with it: where the two walls' centre lines cross is the corner,
    whichever faces they were drawn along. Returns the walls whose ends moved."""
    meta = meta_of(project, oid)
    ref = wall_reference_line(meta)
    start, end = tuple(m(meta, "start")), tuple(m(meta, "end"))
    if math.dist(start, end) <= 1e-6:
        return set()
    level, moved = str(m(meta, "level")), set()
    others = []
    for wid in all_ids(project.model, metadata={f"{NS}:category": "wall"}):
        if wid == oid:
            continue
        om = meta_of(project, wid)
        if str(m(om, "level")) == level and math.dist(m(om, "start"), m(om, "end")) > 1e-6:
            others.append((wid, om, wall_reference_line(om)))
    new = {"start": start, "end": end}
    for which, drawn in (("start", ref[0]), ("end", ref[1])):
        hits = [(wid, om, which2) for wid, om, oref in others for which2, q in (("start", oref[0]), ("end", oref[1])) if math.dist(q, drawn) <= JOIN_TOLERANCE]
        if len(hits) != 1:
            continue
        wid, om, which2 = hits[0]
        cross = _line_cross(start, (end[0] - start[0], end[1] - start[1]), m(om, "start"), (m(om, "end")[0] - m(om, "start")[0], m(om, "end")[1] - m(om, "start")[1]))
        near_by = max(1.0, 10 * (float(m(meta, "thickness")) + float(m(om, "thickness"))))
        if cross is not None and math.dist(cross, new[which]) <= near_by:
            new[which] = cross
            _move_end(project, wid, which2, cross)
            moved.add(wid)
    _attach(project, oid, {"start": [float(c) for c in new["start"]], "end": [float(c) for c in new["end"]]})
    return moved


def flip_wall(project: Any, oid: str) -> None:
    """Reverse a wall's direction without moving it: start and end swap, near and far swap with them, the offset changes sign, and what is hosted in
    the wall is mirrored so each door and window stays exactly where it was in the room."""
    meta = meta_of(project, oid)
    if m(meta, "category") != "wall":
        raise BadRequest("Only a wall can be flipped")
    length = math.dist(m(meta, "start"), m(meta, "end"))
    swap = {"near": "far", "far": "near", "centre": "centre"}
    _attach(project, oid, {"start": list(m(meta, "end")), "end": list(m(meta, "start")), "reference": swap[str(m(meta, "reference", "centre"))],
                           "reference_offset": -float(m(meta, "reference_offset", 0.0)), "ref_thickness": float(m(meta, "thickness"))})
    for hid in hosted(project, oid):
        h = meta_of(project, hid)
        values: dict[str, Any] = {"offset": length - float(m(h, "offset")), "depth_offset": -float(m(h, "depth_offset", 0.0)),
                                  "depth_ref": swap[str(m(h, "depth_ref", "centre"))]}
        for key in ("frame_depth_offset", "leaf_depth_offset"):                      # near and far swap, so every across-the-wall offset changes sign
            if m(h, key) is not None:
                values[key] = -float(m(h, key))
        if m(h, "category") == "window":                                           # hinge end, swing side and interior swap with the wall's ends and faces
            values.update(WO.flip_values(h))
        if m(h, "panel_asset") or any(o.get("asset") for o in WO.overrides_of(h).values()):
            values["panel_face"] = -int(m(h, "panel_face", 1) or 1)                 # the panel keeps its face toward the room: a half turn about z
            values["panel_dx"] = -float(m(h, "panel_dx", 0.0))
            values["panel_dy"] = -float(m(h, "panel_dy", 0.0))
        if m(h, "category") == "door":
            values["hinge"] = "end" if m(h, "hinge", "start") == "start" else "start"
            values["swing"] = -int(m(h, "swing", 1))
            if m(h, "panels"):
                flip = {"start": "end", "end": "start"}
                values["panels"] = [{**q, "hinge": flip.get(q.get("hinge", "start"), "start"), "swing": -int(q.get("swing", 1)),
                                     "slide": flip.get(q.get("slide", "end"), "end")} for q in reversed(list(m(h, "panels")))]
            if m(h, "sliding"):
                values["sliding"] = {**sliding_of(h), "face": -int(sliding_of(h).get("face", 1))}
        _attach(project, hid, values)
    corners = project.manifest.get("wall_corners", {})                              # a saved corner style names the wall's ends: swap them with it
    if isinstance(corners, dict) and any(f"{oid}:" in str(k) for k in corners):
        remapped: dict[str, str] = {}
        for key, mode in corners.items():
            parts = str(key).split("|")
            if not any(part.startswith(f"{oid}:") for part in parts):
                remapped[key] = mode
                continue
            swapped = [f"{oid}:{'end' if part.endswith(':start') else 'start'}" if part.startswith(f"{oid}:") else part for part in parts]
            new_key = "|".join(sorted(swapped))
            if mode in ("first_through", "second_through") and new_key.split("|", 1)[0] != key.split("|", 1)[0]:
                mode = "second_through" if mode == "first_through" else "first_through"
            remapped[new_key] = mode
        corners.clear()
        corners.update(remapped)
    regenerate_wall(project, oid)
    from . import dimension_links, model_constraints, reference_lines, wall_locks      # records that name this wall's ends or faces by its direction
    for module in (dimension_links, wall_locks, reference_lines, model_constraints):
        module.reverse_wall(project, oid)


def regenerate_wall(project: Any, oid: str) -> None:
    """Rebuild a wall (and everything hosted on it) from parameters, then the walls it joins or used to join, whose ends depend on it.
    Refuses, with the reason, any combination that does not fit."""
    meta = meta_of(project, oid)
    if m(meta, "category") != "wall":
        raise BadRequest("That element is not a wall")
    followed = _sync_reference(project, oid)                                        # a thickness change keeps the reference line
    f = wall_frame(project, oid)
    table = _wall_table(project)
    affected = set(m(meta, "joins") or ()) | (_touching(table, oid, str(m(meta, "level")), f["start"], f["end"], f["thickness"]) if f["length"] > 1e-6 else set())
    _build_wall(project, oid, table)
    for wid in sorted(followed):                                                     # walls whose ends moved with this one's corner
        _build_wall(project, wid, _wall_table(project))
    _refresh_walls(project, affected - {oid} - followed)
    _refresh_roof_ends(project)                                                      # a roof that ends on this wall follows it


def _refresh_walls(project: Any, ids: Any) -> None:
    """Re-derive the joints of these walls (each against its own level), rebuilding only those whose joint actually changed."""
    ids = sorted(ids)
    if not ids:
        return
    table = _wall_table(project)
    for xid in ids:
        if xid not in table:                                                    # gone, or not a wall
            continue
        meta = meta_of(project, xid)
        joined = wall_joins(project, xid, table)
        if _same_ends(joined["ends"], m(meta, "ends")) and joined["with"] == sorted(m(meta, "joins") or ()):
            continue
        _build_wall(project, xid, table)


def _same_ends(a: Any, b: Any) -> bool:
    b = b or G.SQUARE_ENDS
    return all(abs(a[i][j] - b[i][j]) < 1e-9 for i in range(2) for j in range(2))


def _build_wall(project: Any, oid: str, table: Mapping[str, _WallRow]) -> None:
    """Derive one wall's joints and rebuild its solid and the doors and windows hosted in it."""
    from . import attachments as AT
    AT.refresh(project, oid)                                                    # a wall that follows a roof or level takes its height from it, whatever just changed
    f = wall_frame(project, oid)
    if f["length"] < 1e-6:
        raise BadRequest("A wall needs two different end points")
    if f["thickness"] <= 0 or f["height"] <= 0:
        raise BadRequest("Wall thickness and height must be positive")
    joined = wall_joins(project, oid, table)
    _refresh_meta(project, oid, {"ends": [list(joined["ends"][0]), list(joined["ends"][1])], "joins": joined["with"]})
    f = wall_frame(project, oid)
    # A collinear continuation is a real connection even though its resolved
    # end offsets are both zero. Layer extension validation therefore needs
    # endpoint incidence, not merely a non-square miter/butt offset.
    def connected_at(point: tuple[float, float]) -> bool:
        for other in joined["with"]:
            row = table.get(other)
            if row is None or row.level != str(m(f["meta"], "level")):
                continue
            if min(math.dist(point, row.start), math.dist(point, row.end)) <= JOIN_TOLERANCE:
                return True
            if _distance_to_segment(point, row.start, row.end)[0] <= row.thickness / 2 + JOIN_TOLERANCE:
                return True
        return False
    f["connected_ends"] = (connected_at(f["start"]), connected_at(f["end"]))
    (sl, sr), (el, er) = f["ends"]
    cut_start, cut_end = max(0.0, -sl, -sr), max(0.0, -el, -er)                # how far each end is cut back by its joint, at the most
    length, height = f["length"], f["height"]
    spans: list[tuple[float, float, float, float, str]] = []
    from . import forms as FX
    cuts = FX.remember_cuts(project, oid)                                       # rectangular voids through the whole thickness
    for hid in hosted(project, oid):
        hm = project.model.get(hid)["metadata"]
        x0, x1, z0, z1 = opening_span(hm)
        label = project.model.get(hid)["name"] or str(m(hm, "category")).title()
        if x0 < -1e-9 or x1 > length + 1e-9:
            raise BadRequest(f"{label} does not fit on the wall: it would run past the end of the wall")
        if x0 < cut_start + (1e-6 if cut_start else -1e-9) or x1 > length - cut_end - (1e-6 if cut_end else -1e-9):
            raise BadRequest(f"{label} does not fit on the wall: it would run into the corner where the wall meets another")
        if z0 < -1e-9 or z1 > height + 1e-9:
            raise BadRequest(f"{label} is taller than the wall")
        spans.append((x0, x1, z0, z1, hid))
    every = spans + [tuple(c) for c in cuts]
    for i, a in enumerate(every):
        for b in every[i + 1:]:
            if a[0] < b[1] - 1e-9 and b[0] < a[1] - 1e-9 and a[2] < b[3] - 1e-9 and b[2] < a[3] - 1e-9:
                raise BadRequest("Two openings in the same wall would overlap" if len(cuts) == 0 else "A void and an opening, or two voids, would overlap in the same wall")
    from . import layers as LY
    LY.prune(project, oid)                                                      # openings that are gone are forgotten by the layers that named them
    roof_surface = AT.roof_surface(project, oid, f)                            # each wall face has its own underside height
    def leaned(mesh: G.Mesh) -> G.Mesh:
        """Incline the authoritative solid about its base reference plane.

        The vertical coordinate is retained as the wall's height; scaling the
        transverse coordinate by sec(theta) keeps thickness measured normal to
        the inclined face. This affine map also carries cuts and layer shells.
        """
        theta = math.radians(f["lean_angle"])
        if abs(theta) < 1e-12:
            return mesh
        sec = 1.0 / math.cos(theta)
        tan = math.tan(theta)
        return ([[x, y * sec + (z + height / 2) * tan, z] for x, y, z in mesh[0]], mesh[1])
    try:
        if LY.is_layered(meta_of(project, oid)):                                # one shell per layer, each with the openings it inherits
            _set_mesh(project, oid, leaned(LY.wall_mesh(project, oid, f, every, top_surface=roof_surface)),
                      _rot(f["angle"], f["mid"][0], f["mid"][1], f["base"] + height / 2))
        elif every or f["ends"] != G.SQUARE_ENDS or f["top"]:
            local = [(x0 - length / 2, x1 - length / 2, z0 - height / 2, z1 - height / 2) for x0, x1, z0, z1, _ in every]
            top = [(s_ - length / 2, h_ - height / 2) for s_, h_ in f["top"]] or None
            surface = (lambda x, y: roof_surface(x, y) - height / 2) if roof_surface is not None else None
            width_breaks = AT.roof_width_breaks(project, oid, f) if surface is not None else ()
            breaks = AT.roof_breaks(project, oid, (-f["thickness"] / 2, 0.0, f["thickness"] / 2, *width_breaks), f) if surface is not None else ()
            _set_mesh(project, oid, leaned(G.wall_mesh(length, f["thickness"], height, local, f["ends"], top, surface, breaks, width_breaks)),
                      _rot(f["angle"], f["mid"][0], f["mid"][1], f["base"] + height / 2))
        elif abs(f["lean_angle"]) > 1e-12:
            _set_mesh(project, oid, leaned(G.wall_mesh(length, f["thickness"], height, (), f["ends"])),
                      _rot(f["angle"], f["mid"][0], f["mid"][1], f["base"] + height / 2))
        else:
            _refresh_solid(project, oid, {"kind": "box", "center": [0.0, 0.0, 0.0], "size": [length, f["thickness"], height]},
                           _rot(f["angle"], f["mid"][0], f["mid"][1], f["base"] + height / 2))
    except G.GeometryError as exc:
        raise BadRequest(str(exc)) from exc
    for hid in (s[4] for s in spans):
        _place_opening(project, hid, f)
        if abs(f["lean_angle"]) > 1e-12:
            # The hosted leaf and its opening undergo the same affine map.
            # Compose with the leaf's existing hinge transform rather than
            # replacing its orientation or converting it to a generic solid.
            theta = math.radians(f["lean_angle"])
            nx, ny = -math.sin(f["angle"]), math.cos(f["angle"])
            a = 1.0 / math.cos(theta) - 1.0
            t = math.tan(theta)
            mx, my, base = f["mid"][0], f["mid"][1], f["base"]
            d = nx * mx + ny * my
            warp = [1 + a * nx * nx, a * nx * ny, nx * t, -nx * (a * d + t * base),
                    a * ny * nx, 1 + a * ny * ny, ny * t, -ny * (a * d + t * base),
                    0, 0, 1, 0, 0, 0, 0, 1]
            old = project.model.get(hid)["transform"]
            project.model.set_transform(hid, [sum(warp[4 * row + i] * old[4 * i + col] for i in range(4))
                                              for row in range(4) for col in range(4)])
        profile = opening_profile(project, hid)
        if profile:
            regenerate_opening_profile(project, profile)


def _place_opening(project: Any, oid: str, frame: Mapping[str, Any]) -> None:
    """Position a door or window's own solid inside its opening. The object's origin is its hinge: the vertical axis at the hinge edge of the leaf, on its face
    toward the swing side, wherever the leaf stands across the wall (``leaf_layout``). An animated turn therefore swings the leaf about its real
    hinge, as the plan's swing arc does, and not about the wall face or its own centre. The leaf sits where the depth reference and the *leaf* depth offset put it
    (centred in its frame's depth when it has one); the frame has its own offset. A sliding door's leaves stand in their closed position, on their own plane (in
    front of the wall face, or in the wall's pocket), with the track above them when it is surface-mounted."""
    meta = project.model.get(oid)["metadata"]
    door = m(meta, "category") == "door"
    thickness = DOOR_LEAF if door else GLASS
    lay = leaf_layout(project, oid, frame["thickness"], meta)
    raw_x0, raw_x1, x0, x1, z0, z1, yd, hinge_x, yh = (lay[k] for k in ("raw_x0", "raw_x1", "x0", "x1", "z0", "z1", "y_leaf", "hinge_x", "y_hinge"))
    if lay["frame"] and (x1 - x0 < MIN_PANEL or z1 - z0 < MIN_PANEL):
        raise BadRequest("The opening profile leaves insufficient clear space for the panel", hint="Reduce the profile face width or enlarge the rough opening")
    c, s = math.cos(frame["angle"]), math.sin(frame["angle"])
    if has_panels(meta):                                                          # one leaf per panel, side by side, each its own closed shell; the origin is the door's start edge
        verts: list[list[float]] = []
        faces: list[list[int]] = []
        sliding = sliding_of(meta)
        rails: dict[tuple[float, int], list[float]] = {}
        for q, px0, px1 in panel_spans(meta):
            px0 = x0 + (px0 - raw_x0) * (x1 - x0) / (raw_x1 - raw_x0)
            px1 = x0 + (px1 - raw_x0) * (x1 - x0) / (raw_x1 - raw_x0)
            y = _slide_y(meta, q, frame["thickness"], thickness) if q["operation"] == "slide" else yd
            v, f_ = _box(px0 - x0, px1 - x0, y - thickness / 2, y + thickness / 2, -(z1 - z0) / 2, (z1 - z0) / 2)
            faces += [[a + len(verts), b + len(verts), c_ + len(verts)] for a, b, c_ in f_]
            verts += v
            if q["operation"] == "slide" and sliding.get("mount", "surface") == "surface":     # a track over the closed leaf and the way it travels
                travel = q["width"] if q["slide"] == "end" else -q["width"]
                lo, hi = sorted((px0 - x0, px1 - x0, px0 - x0 + travel, px1 - x0 + travel))[::3]
                key = (round(y, 6), 0)
                rails[key] = [min(lo, rails.get(key, [lo, hi])[0]), max(hi, rails.get(key, [lo, hi])[1]), y]
        for (_, _), (lo, hi, y) in rails.items():
            v, f_ = _box(lo, hi, y - RAIL / 2, y + RAIL / 2, (z1 - z0) / 2 + 0.01, (z1 - z0) / 2 + 0.01 + RAIL)
            faces += [[a + len(verts), b + len(verts), c_ + len(verts)] for a, b, c_ in f_]
            verts += v
        n_handle = 0
        hw_st = HW.settings(meta, True)
        if HW.active(hw_st):                                                      # a handle on the free edge of every hinged leaf
            HW.check_asset(project, hw_st)
            zc = (z0 + z1) / 2
            for q, px0, px1 in panel_spans(meta):
                if q["operation"] != "swing":
                    continue
                px0 = x0 + (px0 - raw_x0) * (x1 - x0) / (raw_x1 - raw_x0)
                px1 = x0 + (px1 - raw_x0) * (x1 - x0) / (raw_x1 - raw_x0)
                hx, fx = (px0, px1) if q["hinge"] == "start" else (px1, px0)
                for hv, hf in HW.door_parts(project, meta, hw_st, free_x=fx, hinge_x=hx, y_leaf=yd, thickness=thickness, bottom=z0, interior=int(q["swing"]),
                                            to_host=lambda pt, x0=x0, zc=zc: [pt[0] - x0, pt[1], pt[2] - zc]):
                    faces += [[a + len(verts), b + len(verts), c_ + len(verts)] for a, b, c_ in hf]
                    verts += hv
                    n_handle += len(hf)
        _refresh_meta(project, oid, {"handle_faces": n_handle})
        _set_mesh(project, oid, (verts, faces), _rot(frame["angle"], frame["start"][0] + c * x0, frame["start"][1] + s * x0, frame["base"] + (z0 + z1) / 2))
        _refresh_meta(project, oid, {"level": m(frame["meta"], "level")})
        return
    if not door and not simple_window(meta):                                      # several sashes, another family, a custom panel or a grid: one baked mesh, sash by sash
        _place_window(project, oid, meta, frame, lay)
        return
    custom = None
    if door and m(meta, "panel_asset"):                                           # a custom leaf: the asset fitted into the leaf rectangle, in the hinge-origin frame of the box it replaces
        from . import panel_assets as PA
        custom = PA.leaf_mesh(project, meta, (x0, x1, z0, z1), yd, frame["thickness"])
    hw_st = HW.settings(meta, door) if door else None
    n_handle = 0
    cz = (z0 + z1) / 2
    if door and HW.active(hw_st):                                                 # a handle is part of the leaf's mesh, in the leaf's own frame: it turns with the door
        HW.check_asset(project, hw_st)
        depth = lay["thickness"]
        bv, bf = custom if custom is not None else _box(x0, x1, yd - depth / 2, yd + depth / 2, z0, z1)
        verts = [[v[0] - hinge_x, v[1] - yh, v[2] - cz] for v in bv]
        faces = [list(f_) for f_ in bf]
        free_x = x1 if abs(hinge_x - x0) < 1e-12 else x0
        for hv, hf in HW.door_parts(project, meta, hw_st, free_x=free_x, hinge_x=hinge_x, y_leaf=yd, thickness=depth, bottom=z0, interior=int(m(meta, "swing", 1)),
                                    to_host=lambda pt: [pt[0] - hinge_x, pt[1] - yh, pt[2] - cz]):
            faces += [[a + len(verts), b + len(verts), c_ + len(verts)] for a, b, c_ in hf]
            verts += hv
            n_handle += len(hf)
        _refresh_solid(project, oid, {"kind": "mesh", "vertices": verts, "faces": faces})
    elif custom is not None:
        _refresh_solid(project, oid, {"kind": "mesh", "vertices": [[v[0] - hinge_x, v[1] - yh, v[2] - cz] for v in custom[0]], "faces": custom[1]})
    else:
        _refresh_solid(project, oid, {"kind": "box", "center": [(x0 + x1) / 2 - hinge_x, yd - yh, 0.0], "size": [x1 - x0, thickness, z1 - z0]})
    _refresh_meta(project, oid, {"handle_faces": n_handle})
    turn = 0.0
    if bool(m(meta, "show_open", False)) and opens(meta):                         # shown open in 3D: turned about its hinge by its opening angle
        from .door_swing import turn_sign
        turn = turn_sign(str(m(meta, "hinge", "start")), int(m(meta, "swing", 1))) * math.radians(float(m(meta, "opening_angle", DEFAULT_OPENING_ANGLE)))
    transform = (_rot(frame["angle"] + turn, frame["start"][0] + c * hinge_x - s * yh, frame["start"][1] + s * hinge_x + c * yh, frame["base"] + (z0 + z1) / 2))
    if list(project.model.get(oid)["transform"]) != list(transform):
        project.model.set_transform(oid, transform)
    _refresh_meta(project, oid, {"level": m(frame["meta"], "level")})


def opening_profile(project: Any, opening_id: str) -> str | None:
    """The independent profile assembly attached to an opening, if assigned."""
    ids = [oid for oid in all_ids(project.model, metadata={f"{NS}:opening": opening_id})
           if m(meta_of(project, oid), "category") == "opening_profile"]
    if len(ids) > 1:
        raise BadRequest("An opening has more than one frame profile; resolve the duplicate before editing")
    return ids[0] if ids else None


def _opening_section(raw: Any, to_m: float) -> tuple[list[list[float]], float, float]:
    """Validate a *closed* SDRW section in drawing units, normalized to an inward face-width axis.

    A supported profile is a single simple polygon. Nested holes, arcs and
    self-intersections are rejected, not silently replaced by a rectangle.
    Returned points are in metres, with s=0 at the rough-opening edge and
    the section's depth centred on the host wall.
    """
    if not isinstance(raw, (list, tuple)) or not 3 <= len(raw) <= 200:
        raise BadRequest("An opening profile needs one closed SDRW polygon with 3 to 200 vertices")
    points: list[tuple[float, float]] = []
    for q in raw:
        if not isinstance(q, (list, tuple)) or len(q) != 2:
            raise BadRequest("Every profile vertex must be [face width, depth]")
        points.append((number(q[0], "profile x", -1e6, 1e6) * to_m,
                       number(q[1], "profile y", -1e6, 1e6) * to_m))
    if math.dist(points[0], points[-1]) < 1e-8:
        points.pop()
    if len(points) < 3 or not G.is_simple_polygon(points) or abs(G.signed_area(points)) < 1e-9:
        raise BadRequest("The SDRW opening profile must have a non-self-intersecting closed contour with nonzero area")
    min_s, max_s = min(p[0] for p in points), max(p[0] for p in points)
    min_y, max_y = min(p[1] for p in points), max(p[1] for p in points)
    width, depth = max_s - min_s, max_y - min_y
    if not 0.005 <= width <= 0.25 or not 0.005 <= depth <= 5.0:
        raise BadRequest("An opening profile section must be 5–250 mm across its face and 5–5000 mm deep")
    return [[s - min_s, y - (min_y + max_y) / 2] for s, y in points], width, depth


def _opening_profile_section(project: Any, p: Mapping[str, Any], to_m: float) -> tuple[list[list[float]], float, float, dict[str, Any]] | None:
    """One authoritative profile section: direct sketch or existing SDRW closed-polyline entity."""
    raw = p.get("section")
    source: dict[str, Any] = {}
    drawing = p.get("profile_drawing")
    entity = p.get("profile_entity")
    if drawing is not None or entity is not None:
        if raw is not None or drawing is None or entity is None:
            raise BadRequest("Choose either a drawn section or both the SDRW drawing and closed profile entity")
        doc = project.drawing(str(drawing))
        try:
            shape = doc.get(str(entity))
        except Exception as exc:
            raise BadRequest("The specified SDRW profile entity does not exist") from exc
        geom = shape.get("geometry") or {}
        raw = geom.get("points")
        # Closed by its flag, or drawn back to its first point (older drawings keep such a polyline open, with the start repeated).
        looped = isinstance(raw, list) and len(raw) >= 4 and math.dist(raw[0], raw[-1]) < 1e-9
        if shape.get("kind") != "polyline" or not (geom.get("closed") or looped):
            raise BadRequest("An SDRW opening profile must be a closed polyline or rectangle")
        source = {"drawing": str(drawing), "entity": str(entity)}
    if raw is None:
        return None
    section, width, depth = _opening_section(raw, to_m)
    return section, width, depth, source


def _section_prism(section: list[list[float]], begin: float, end: float, side: str,
                   opening: Mapping[str, Any]) -> G.Mesh:
    """Extrude an SDRW cross-section along one jamb/head/sill, mapping to wall-local XYZ."""
    x0, x1, z0, z1 = opening_span(opening)
    verts, faces = G.prism([tuple(q) for q in section], begin, end)
    if side == "left":
        mapped = [[x0 + s, y, t] for s, y, t in verts]
    elif side == "right":
        mapped = [[x1 - s, y, t] for s, y, t in verts]
    elif side == "head":
        mapped = [[t, y, z1 - s] for s, y, t in verts]
    else:  # window sill
        mapped = [[t, y, z0 + s] for s, y, t in verts]
    return _positive_volume((mapped, faces))


def regenerate_opening_profile(project: Any, oid: str) -> None:
    """Rebuild a door/window profile against its *rough* opening and wall.

    The panel is then independently fitted to the resulting clear opening.
    This keeps the nominal door/window dimensions unchanged in their metadata.
    """
    meta = meta_of(project, oid)
    opid = str(m(meta, "opening", ""))
    if not alive(project, opid) or category(project, opid) not in OPENINGS:
        raise BadRequest("The opening profile has lost its host door or window")
    opening = meta_of(project, opid)
    frame = wall_frame(project, str(m(opening, "host")))
    face_width = float(m(meta, "face_width"))
    clearance = float(m(meta, "clearance", 0.003))
    x0, x1, z0, z1 = opening_span(opening)
    if x1 - x0 - 2 * (face_width + clearance) < MIN_PANEL or z1 - z0 - (2 if category(project, opid) == "window" else 1) * face_width - 2 * clearance < MIN_PANEL:
        raise BadRequest("The opening profile cannot fit within the rough opening", hint="Reduce the frame width or enlarge the door/window")
    depth = frame["thickness"] if m(meta, "depth_mode", "host") == "host" else float(m(meta, "depth"))
    if depth <= 0 or depth > 5.0:
        raise BadRequest("Opening profile depth must be positive and at most 5 m")
    stored = m(meta, "section")
    if stored:
        base_width = max(q[0] for q in stored)
        base_depth = max(q[1] for q in stored) - min(q[1] for q in stored)
        section = [[q[0] * face_width / base_width, q[1] * depth / base_depth] for q in stored]
    else:
        section = [[0.0, -depth / 2], [face_width, -depth / 2], [face_width, depth / 2], [0.0, depth / 2]]
    verts: list[list[float]] = []
    faces: list[list[int]] = []
    segments = [("left", z0 + (face_width if category(project, opid) == "window" else 0.0), z1 - face_width),
                ("right", z0 + (face_width if category(project, opid) == "window" else 0.0), z1 - face_width),
                ("head", x0, x1)]
    if category(project, opid) == "window":
        segments.append(("sill", x0, x1))
    for side, begin, end in segments:
        vv, ff = _section_prism(section, begin, end, side, opening)
        at = len(verts)
        shift = _profile_shift(opening, meta_of(project, oid), frame["thickness"])     # the frame sits where its door or window's depth reference puts it
        verts.extend([[q[0] - frame["length"] / 2, q[1] + shift, q[2] - frame["height"] / 2] for q in vv])
        faces.extend([[i + at for i in face] for face in ff])
    _set_mesh(project, oid, _positive_volume((verts, faces)),
              _rot(frame["angle"], frame["mid"][0], frame["mid"][1], frame["base"] + frame["height"] / 2))
    _attach(project, oid, {"level": m(frame["meta"], "level"), "wall": m(opening, "host"), "depth": depth})


def add_opening_profile(project: Any, p: Mapping[str, Any], to_m: float = 0.001) -> str:
    opid = text(p.get("opening"), "opening", 80)
    if not alive(project, opid) or category(project, opid) not in OPENINGS:
        raise BadRequest("Select a door or window to add an opening profile")
    existing = opening_profile(project, opid)
    if existing and not bool(p.get("replace", False)):
        raise BadRequest("This opening already has a profile; select the existing frame to edit it")
    source_section = _opening_profile_section(project, p, to_m)
    width = source_section[1] if source_section else number(p.get("width", 50), "profile face width (mm)", 5, 250) / 1000.0
    clearance = number(p.get("clearance", 3), "panel clearance (mm)", 0, 100) / 1000.0
    depth_mode = "fixed" if source_section or p.get("depth") is not None else "host"
    depth = (source_section[2] if source_section else float(number(p["depth"], "profile depth (mm)", 5, 5000) / 1000.0)) if depth_mode == "fixed" else 0.0
    material = _choice(p.get("material", "Timber"), MATERIALS, "material")
    opening = meta_of(project, opid)
    oid = existing or project.model.add_box(width=1.0, depth=1.0, height=1.0,
                                          name=text(p.get("name") or ("Door Opening Profile" if category(project, opid) == "door" else "Window Opening Profile"), "name", 80))
    _attach(project, oid, {"category": "opening_profile", "type": "Opening Profile", "opening": opid,
                           "wall": m(opening, "host"), "level": m(opening, "level"), "face_width": width,
                           "clearance": clearance, "depth_mode": depth_mode, "depth": depth, "material": material,
                           "section": source_section[0] if source_section else None,
                           "section_source": source_section[3] if source_section else None})
    regenerate_opening_profile(project, oid)
    regenerate_wall(project, str(m(opening, "host")))
    return oid


def remove_opening_profile(project: Any, opening_id: str) -> str:
    profile = opening_profile(project, opening_id)
    if not profile:
        raise NotFound("This door or window has no opening profile")
    remove(project, profile)
    return profile


def refresh_opening_profiles_for_drawing(project: Any, drawing_id: str, to_m: float, before: Any = None) -> None:
    """Synchronize referenced SDRW sections after a drawing edit, in the same undoable transaction.

    References are snapshots of the source *shape*, not its absolute drawing position.
    Deleting or invalidating a referenced contour is rejected, preserving the last
    valid model and the drawing. Unchanged sections cause no model recomputation.
    """
    for oid in all_ids(project.model):
        meta = meta_of(project, oid)
        if m(meta, "category") != "opening_profile":
            continue
        source = m(meta, "section_source")
        if not isinstance(source, Mapping) or source.get("drawing") != drawing_id:
            continue
        parsed = _opening_profile_section(project, {"profile_drawing": drawing_id,
                                                    "profile_entity": source.get("entity")}, to_m)
        if parsed is None:
            raise BadRequest("A referenced SDRW opening profile has no valid section")
        section, width, depth, _ = parsed
        if m(meta, "section") == section and m(meta, "face_width") == width and m(meta, "depth") == depth:
            continue
        project.touch("model")
        _attach(project, oid, {"section": section, "face_width": width,
                               "depth": depth, "depth_mode": "fixed"})
        regenerate_opening_profile(project, oid)
        opid = str(m(meta, "opening"))
        regenerate_wall(project, str(m(meta_of(project, opid), "host")))
    _refresh_grid_profiles_for_drawing(project, drawing_id, to_m, before)


def _refresh_grid_profiles_for_drawing(project: Any, drawing_id: str, to_m: float, before: Any) -> None:
    """The same for glazing bars made from a drawn profile. ``before`` is the drawing as it was: a source that was already unusable there (projects saved
    before bar profiles followed their drawing) keeps its last section and does not block unrelated edits."""
    from . import glazing_grid as GG
    for oid in all_ids(project.model):
        meta = meta_of(project, oid)
        source = m(meta, "grid_section_source")
        if m(meta, "category") != "window" or m(meta, "grid_profile") != "sdrw" or not isinstance(source, Mapping) or source.get("drawing") != drawing_id:
            continue
        try:
            values = GG.values(project, meta, "grid_profile_source", source, to_m)
        except BadRequest as exc:
            if before is not None and _usable_bar_profile(before, source.get("entity"), to_m):
                raise BadRequest("This drawn shape is the glazing-bar profile of a window, so it must stay a closed profile of a usable size: " + exc.message,
                                 hint="Make the window's bar profile a rectangle first") from exc
            continue
        if all(m(meta, key) == value for key, value in values.items()):
            continue
        project.touch("model")
        _attach(project, oid, values)
        regenerate_wall(project, str(m(meta, "host")))


def _usable_bar_profile(drawing: Any, entity: Any, to_m: float) -> bool:
    from . import glazing_grid as GG
    try:
        shape = drawing.get(str(entity))
        geom = shape.get("geometry") or {}
        _, width, depth = _opening_section(geom.get("points"), to_m)
    except Exception:                                    # noqa: BLE001 - missing or invalid: it was not usable
        return False
    return shape.get("kind") == "polyline" and GG.MIN_BAR <= width <= GG.MAX_BAR and GG.MIN_BAR <= depth <= GG.MAX_BAR


# ------------------------------------------------------------------------------------------------------------------------ door panels
PANEL_OPERATIONS = ("swing", "fixed", "slide")
MIN_PANEL = 0.05                      # m: a panel narrower than this is not a panel


def has_panels(meta: Mapping[str, Any]) -> bool:
    return m(meta, "category") == "door" and bool(m(meta, "panels"))


def door_panels(meta: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The panels of a door, from its start edge to its end. A door that was never given any is one panel with the door's own hinge and swing, so
    every door is already "a door of one panel"; adding a panel writes the list out."""
    stored = m(meta, "panels")
    if stored:
        return [{"id": str(q["id"]), "name": str(q.get("name") or ""), "width": float(q["width"]), "hinge": str(q.get("hinge", "start")),
                 "swing": int(q.get("swing", 1)), "operation": str(q.get("operation", "swing")), "slide": str(q.get("slide", "end")), "layer": int(q.get("layer", 0))}
                for q in stored]
    if m(meta, "width") is None:
        raise BadRequest("Only a door has panels")
    return [{"id": "p1", "name": "Panel 1", "width": float(m(meta, "width")), "hinge": str(m(meta, "hinge", "start")), "swing": int(m(meta, "swing", 1)), "operation": "swing", "slide": "end", "layer": 0}]


def panel_spans(meta: Mapping[str, Any]) -> list[tuple[dict[str, Any], float, float]]:
    """Each panel with where it lies along the wall: (panel, x0, x1)."""
    x = opening_span(meta)[0]
    out = []
    for q in door_panels(meta):
        out.append((q, x, x + q["width"]))
        x += q["width"]
    return out


def _store_panels(project: Any, oid: str, panels: list[dict[str, Any]]) -> None:
    """Write a door's panels, keep its width the sum of them, and rebuild the wall it is in (which rebuilds the door's solid)."""
    meta = meta_of(project, oid)
    _attach(project, oid, {"panels": panels, "width": sum(q["width"] for q in panels)})
    regenerate_wall(project, str(m(meta, "host")))


def _panel(panels: list[dict[str, Any]], pid: str) -> int:
    for i, q in enumerate(panels):
        if q["id"] == pid:
            return i
    raise NotFound(f"This door has no panel '{pid}'")


def add_panel(project: Any, oid: str) -> str:
    """Split the widest panel of a door in two (the new one hinged on the opposite jamb, as a pair of leaves is), so the opening stays as wide."""
    meta = meta_of(project, oid)
    if m(meta, "category") != "door":
        raise BadRequest("Only a door has panels")
    panels = door_panels(meta)
    if len(panels) >= 8:
        raise BadRequest("A door has at most 8 panels")
    k = max(range(len(panels)), key=lambda i: panels[i]["width"])
    half = panels[k]["width"] / 2
    if half < MIN_PANEL:
        raise BadRequest(f"The widest panel is {panels[k]['width'] * 1000:.0f} mm: it cannot be split into panels of at least {MIN_PANEL * 1000:.0f} mm")
    n = 1 + max(int(q["id"][1:]) for q in panels if q["id"][1:].isdigit())
    new = {**panels[k], "id": f"p{n}", "name": f"Panel {len(panels) + 1}", "width": half, "hinge": "end" if panels[k]["hinge"] == "start" else "start"}
    panels[k]["width"] = half
    panels.insert(k + 1, new)
    _store_panels(project, oid, panels)
    return new["id"]


def remove_panel(project: Any, oid: str, pid: str) -> None:
    """Remove a panel; its width goes to the panel beside it, so the opening stays as wide."""
    panels = door_panels(meta_of(project, oid))
    if len(panels) < 2:
        raise BadRequest("A door keeps at least one panel")
    i = _panel(panels, pid)
    j = i - 1 if i > 0 else 1
    panels[j]["width"] += panels[i]["width"]
    del panels[i]
    _store_panels(project, oid, panels)


def set_panel_field(project: Any, oid: str, pid: str, field: str, value: Any) -> None:
    """Edit one panel: ``width`` (mm; the panel beside it gives or takes the difference, so the door stays as wide), ``hinge``, ``swing``, ``operation``, ``name``."""
    meta = meta_of(project, oid)
    if m(meta, "category") != "door":
        raise BadRequest("Only a door has panels")
    panels = door_panels(meta)
    i = _panel(panels, pid)
    q = panels[i]
    if field == "width":
        if len(panels) < 2:
            raise BadRequest("A door of one panel is as wide as the door: change the door's width")
        new = _mm(value, "width", MIN_PANEL * 1000, 20000)
        j = i + 1 if i < len(panels) - 1 else i - 1
        other = panels[j]["width"] + q["width"] - new
        if other < MIN_PANEL - 1e-9:
            raise BadRequest(f"That would leave '{panels[j]['name'] or panels[j]['id']}' narrower than {MIN_PANEL * 1000:.0f} mm", hint="Make the other panels narrower first, or the door wider")
        q["width"], panels[j]["width"] = new, other
    elif field == "hinge":
        q["hinge"] = _choice(value, ("start", "end"), "hinge")
    elif field == "swing":
        q["swing"] = 1 if _choice(value, ("left", "right"), "swing") == "left" else -1
    elif field == "operation":
        q["operation"] = _choice(value, PANEL_OPERATIONS, "operation")
        if q["operation"] == "slide" and not sliding_of(meta):
            _attach(project, oid, {"sliding": {"leaves": len(panels), "direction": "custom", "mount": "surface", "face": q["swing"], "layers": 1 + max(p_["layer"] for p_ in panels)}})
    elif field == "slide":
        q["slide"] = _choice(value, ("start", "end"), "slide direction")
    elif field == "layer":
        q["layer"] = int(number(value, "rail", 0, 3))
    elif field == "name":
        q["name"] = text(value, "name", 40)
    else:
        raise BadRequest(f"'{field}' is not a panel property")
    _store_panels(project, oid, panels)


def _box(x0: float, x1: float, y0: float, y1: float, z0: float, z1: float) -> G.Mesh:
    v = [[x0, y0, z0], [x1, y0, z0], [x1, y1, z0], [x0, y1, z0], [x0, y0, z1], [x1, y0, z1], [x1, y1, z1], [x0, y1, z1]]
    f = [[0, 3, 2], [0, 2, 1], [4, 5, 6], [4, 6, 7], [0, 1, 5], [0, 5, 4], [2, 3, 7], [2, 7, 6], [0, 4, 7], [0, 7, 3], [1, 2, 6], [1, 6, 5]]
    return v, f


def opening_clearances(f: Mapping[str, Any]) -> tuple[float, float]:
    """How much of each end of a wall its corner joins take (metres): an opening's edge must stay clear of it. Shared by ``add_opening`` and the supervised pipeline's
    placement check, so what the pipeline predicts is what the command does."""
    (sl, sr), (el, er) = f["ends"]
    clear_start, clear_end = max(0.0, -sl, -sr), max(0.0, -el, -er)             # the corners at either end take some of the wall
    return clear_start + (0.005 if clear_start else 0.0), clear_end + (0.005 if clear_end else 0.0)


def add_opening(project: Any, kind: str, p: Mapping[str, Any], to_m: float) -> str:
    """Create a door or window on a wall. ``point`` (drawing units) or ``offset`` (m along the wall) says where; both are kept inside the wall."""
    wall = text(p.get("wall"), "wall", 80)
    f = wall_frame(project, wall)
    width = number(p.get("width", 900 if kind == "door" else 1200), "width", 100, 20000) / 1000.0
    height = number(p.get("height", 2100 if kind == "door" else 1200), "height", 100, 20000) / 1000.0
    sill = number(p.get("sill", 0 if kind == "door" else 900), "sill", 0, 20000) / 1000.0
    if p.get("offset") is not None:
        offset = number(p["offset"], "offset", 0, 100000)
    else:
        pt = p.get("point")
        if not isinstance(pt, (list, tuple)) or len(pt) != 2:
            raise BadRequest("Say where on the wall: give a point or an offset")
        ux, uy = math.cos(f["angle"]), math.sin(f["angle"])
        offset = (float(pt[0]) * to_m - f["start"][0]) * ux + (float(pt[1]) * to_m - f["start"][1]) * uy
    if width > f["length"] + 1e-9:
        raise BadRequest(f"The wall is only {f['length']:.2f} m long, too short for a {width:.2f} m {kind}")
    clear_start, clear_end = opening_clearances(f)
    if width + clear_start + clear_end > f["length"] + 1e-9:
        raise BadRequest(f"The wall is only {f['length']:.2f} m long, and its corners leave no room for a {width:.2f} m {kind}")
    lo, hi = width / 2 + clear_start, f["length"] - width / 2 - clear_end
    if getattr(project, "_strict", False) and not lo - 1e-9 <= offset <= hi + 1e-9:                          # strict: say so instead of moving it
        from . import numerics as NUM
        found = NUM.issue("spatial.opening_outside_host", "model.add_" + kind, "offset", f"between {lo:.3f} and {hi:.3f} m along the wall", round(offset, 6),
                          f"Place the {kind} between {lo:.3f} and {hi:.3f} m, or make the wall longer; it was not moved", wall=wall, wall_length=round(f["length"], 6), width=round(width, 6))
        raise BadRequest(found["message"], hint=found["remediation"], details={"issues": [found], "operation": "model.add_" + kind})
    offset = max(lo, min(hi, offset))
    values: dict[str, Any] = {"category": kind, "type": "Single Flush Door" if kind == "door" else "Fixed Window", "host": wall, "offset": offset,
                              "width": width, "height": height, "sill": sill, "level": m(f["meta"], "level"),
                              "material": p.get("material", "Timber" if kind == "door" else "Glass")}
    if values["material"] not in MATERIALS:
        raise BadRequest(f"material must be one of {', '.join(MATERIALS)}")
    values["hinge"] = _choice(p.get("hinge", "start"), ("start", "end"), "hinge")
    values["depth_ref"] = _choice(p.get("depth_ref", "centre"), DEPTH_REFS, "depth reference")
    values["depth_offset"] = number(p.get("depth_offset", 0), "depth offset", -5000, 5000) / 1000.0
    for key, label in (("frame_depth_offset", "frame depth offset"), ("leaf_depth_offset", "leaf depth offset")):      # independent of each other; absent = follow ``depth_offset``
        if p.get(key) is not None:
            values[key] = number(p[key], label, -5000, 5000) / 1000.0
    if kind == "door" and p.get("opening_angle") is not None:
        values["opening_angle"] = number(p["opening_angle"], "opening angle", MIN_OPENING_ANGLE, MAX_OPENING_ANGLE)
    if kind == "window":
        values["operation"] = _choice(p.get("operation", "fixed"), WINDOW_OPERATIONS, "operation")
    values["swing"] = 1 if _choice(p.get("swing", "left"), ("left", "right"), "swing") == "left" else -1      # which side of the wall the leaf opens to
    name = text(p.get("name") or kind.title(), "name", 80)
    oid = project.model.add_box(width=1.0, depth=1.0, height=1.0, name=name)
    _attach(project, oid, values)
    slide = p.get("sliding")
    if slide:
        if kind != "door":
            raise BadRequest("Only a door can slide")
        slide = dict(slide) if isinstance(slide, Mapping) else {}
        make_sliding(project, oid, slide.get("leaves", 1), slide.get("direction", "right"), slide.get("mount", "surface"), slide.get("face", 1))
    else:
        regenerate_wall(project, wall)
    return oid


def make_sliding(project: Any, oid: str, leaves: Any = 1, direction: Any = "right", mount: Any = "surface", face: Any = 1) -> None:
    """Make a door a sliding door (*schuifdeur*): one or two leaves that run on a track in front of the wall face (``surface``) or into a cavity in the wall
    (``pocket``). The leaves are ordinary door panels with the operation ``slide``, so they are edited, schedule and quantify like any panel.
    ``direction`` is "left" or "right" as seen from the face they run on (``face``: 1 the far, left-hand face of the wall's path, -1 the near one);
    ``both`` is a bi-parting pair, two leaves that part toward each end. Two leaves going the same way run on two rails."""
    meta = meta_of(project, oid)
    if m(meta, "category") != "door":
        raise BadRequest("Only a door can slide")
    try:
        count = int(float(leaves))
    except (TypeError, ValueError):
        raise BadRequest("A sliding door has one or two leaves") from None
    if count not in (1, 2):
        raise BadRequest("A sliding door has one or two leaves")
    direction = _choice(direction, SLIDE_DIRECTIONS, "sliding direction")
    mount = _choice(mount, SLIDE_MOUNTS, "mount")
    if direction == "both" and count != 2:
        raise BadRequest("A bi-parting pair needs two leaves")
    try:
        face = 1 if float(face) >= 0 else -1
    except (TypeError, ValueError):
        raise BadRequest("The face a sliding door runs on is 1 (far) or -1 (near)") from None
    width = float(m(meta, "width"))
    toward = slide_toward(direction, face)
    leaf = lambda i, w, to, layer: {"id": f"p{i}", "name": f"Leaf {i}", "width": w, "hinge": "start", "swing": face, "operation": "slide", "slide": to, "layer": layer}     # noqa: E731
    if count == 1:
        panels, layers = [leaf(1, width, toward, 0)], 1
    elif direction == "both":
        panels, layers = [leaf(1, width / 2, "start", 0), leaf(2, width / 2, "end", 0)], 1
    else:
        panels, layers = [leaf(1, width / 2, toward, 0), leaf(2, width / 2, toward, 1)], 2
    _attach(project, oid, {"sliding": {"leaves": count, "direction": direction, "mount": mount, "face": face, "layers": layers}, "panels": panels, "width": width,
                           "type": "Sliding Door"})
    regenerate_wall(project, str(m(meta, "host")))


def make_hinged(project: Any, oid: str) -> None:
    """Back from a sliding door to a plain single hinged door of the same size."""
    meta = meta_of(project, oid)
    if m(meta, "category") != "door":
        raise BadRequest("Only a door can be hinged")
    _attach(project, oid, {"sliding": None, "panels": None, "type": "Single Flush Door"})
    regenerate_wall(project, str(m(meta, "host")))


def opening_depth_y(project: Any, oid: str, meta: Mapping[str, Any], wall_t: float) -> float:
    """Across-the-wall position of a door's or window's own leaf, m from the wall's centre line (``leaf_layout``'s ``y_leaf``)."""
    return leaf_layout(project, oid, wall_t, meta)["y_leaf"]


# ------------------------------------------------------------------------------------------------------------------------ floors
def _boundary(points: Any, to_m: float, label: str) -> list[list[float]]:
    if not isinstance(points, (list, tuple)) or not 3 <= len(points) <= 2000:
        raise BadRequest(f"A {label} needs 3 or more corner points")
    out = []
    for q in points:
        if not isinstance(q, (list, tuple)) or len(q) != 2:
            raise BadRequest("Every corner must be a point [x, y]")
        out.append([float(number(q[0], "x", -1e9, 1e9)) * to_m, float(number(q[1], "y", -1e9, 1e9)) * to_m])
    if not G.is_simple_polygon([tuple(q) for q in out]):
        raise BadRequest(f"The {label} outline crosses itself or repeats a point")
    if abs(G.signed_area([tuple(q) for q in out])) < 1e-6:
        raise BadRequest(f"The {label} outline has no area")
    return out


def regenerate_floor(project: Any, oid: str) -> None:
    meta = project.model.get(oid)["metadata"]
    top = level_elevation(project, m(meta, "level")) + float(m(meta, "offset", 0.0))
    from . import forms as FX
    from . import layers as LY
    cut = FX.remember_cuts(project, oid)                                             # voids through the slab's thickness: holes, and notches in its edge
    try:
        if LY.is_layered(meta):                                                      # one slab per layer, each with the voids it inherits
            outline = [tuple(q) for q in m(meta, "boundary")]
            verts: list[Any] = []
            faces: list[Any] = []
            counts: list[int] = []
            for lay, c in zip(LY.stack(project, oid), cut):
                v, f = FX._solid(c.outline or outline, c.holes, top - lay["offset"] - lay["thickness"], top - lay["offset"])
                at = len(verts)
                verts += [list(p) for p in v]
                faces += [[a + at, b + at, c_ + at] for a, b, c_ in f]
                counts.append(len(f))
            LY.record(project, oid, counts)
            _set_mesh(project, oid, _positive_volume((verts, faces)))
            return
        _set_mesh(project, oid, FX._solid(cut.outline or [tuple(q) for q in m(meta, "boundary")], cut.holes, top - float(m(meta, "thickness")), top))
    except G.GeometryError as exc:
        raise BadRequest(str(exc)) from exc


def set_boundary(project: Any, oid: str, points: Any, to_m: float) -> None:
    """Replace the outline of a floor or roof (corner points in drawing units), as stretching an edge or corner does. The element is rebuilt in the same
    command, so a room, a wall attached to the roof, an opening cut or a gutter follows; an outline the element cannot have (a pitched roof that is no
    longer a rectangle, a crossing outline) is refused with the reason and nothing changes."""
    cat = m(meta_of(project, oid), "category")
    if cat not in ("floor", "roof"):
        raise BadRequest("Only a floor or a roof has an outline to stretch")
    _attach(project, oid, {"boundary": _boundary(points, to_m, cat)})
    regenerate_floor(project, oid) if cat == "floor" else regenerate_roof(project, oid)


def add_floor(project: Any, p: Mapping[str, Any], to_m: float) -> str:
    level = project.level(text(p.get("level"), "level", 80))
    boundary = _boundary(p.get("points"), to_m, "floor")
    thickness = number(p.get("thickness", 200), "thickness", 10, 5000) / 1000.0
    material = _choice(p.get("material", default_material(project, "floor")), MATERIALS, "material")
    oid = project.model.add_box(width=1.0, depth=1.0, height=1.0, name=text(p.get("name") or "Floor", "name", 80))
    _attach(project, oid, {"category": "floor", "type": "Generic Floor", "level": level["id"], "boundary": boundary, "thickness": thickness, "offset": 0.0, "material": material})
    regenerate_floor(project, oid)
    return oid


# ------------------------------------------------------------------------------------------------------------------------- roofs
def _rectangle(boundary: list[list[float]]) -> tuple[tuple[float, float], tuple[float, float], tuple[float, float], float, float]:
    """(centre, long-axis unit vector, short-axis unit vector, long length, short length) of a rectangular outline, else an error."""
    if len(boundary) != 4:
        raise BadRequest("A pitched roof needs a four-corner rectangular outline")
    p = [tuple(q) for q in boundary]
    e = [G.sub(p[(i + 1) % 4], p[i]) for i in range(4)]
    if any(abs(G.dot(e[i], e[(i + 1) % 4])) > 1e-6 * G.norm(e[i]) * G.norm(e[(i + 1) % 4]) for i in range(4)) or abs(G.norm(e[0]) - G.norm(e[2])) > 1e-6 * G.norm(e[0]):
        raise BadRequest("A pitched roof needs a rectangular outline (right-angled corners)")
    a, b = (e[0], e[1]) if G.norm(e[0]) >= G.norm(e[1]) else (e[1], e[0])
    centre = (sum(q[0] for q in p) / 4, sum(q[1] for q in p) / 4)
    return centre, G.unit(a), G.unit(b), G.norm(a), G.norm(b)


def _hip_mesh(centre: tuple[float, float], along: tuple[float, float], across: tuple[float, float], length: float, width: float, rise: float,
              thickness: float, base: float) -> G.Mesh:
    """A hip roof: four slopes of one pitch meeting at a ridge ``length - width`` long (a pyramid when the outline is square). The slab is
    ``thickness`` thick measured straight down, and its edges at the eaves are vertical."""
    ridge = (length - width) / 2
    top = width / 2 * rise
    pts = [(-width / 2, -length / 2, 0.0), (width / 2, -length / 2, 0.0), (width / 2, length / 2, 0.0), (-width / 2, length / 2, 0.0),
           (0.0, -ridge, top), (0.0, ridge, top)]
    n = len(pts)
    merge = {5: 4, n + 5: n + 4} if ridge < 1e-9 else {}                               # a square outline: both ends of the ridge are one apex
    verts = [[centre[0] + across[0] * s + along[0] * t, centre[1] + across[1] * s + along[1] * t, base + z] for s, t, z in pts]
    verts += [[v[0], v[1], v[2] - thickness] for v in verts]
    quads = [(0, 1, 4), (1, 2, 5, 4), (2, 3, 5), (3, 0, 4, 5)]                     # the four slopes, as seen from above
    faces: list[list[int]] = []
    def add(poly: tuple[int, ...], shift: int, up: bool) -> None:
        idx = [merge.get(i + shift, i + shift) for i in (poly if up else reversed(poly))]
        for k in range(1, len(idx) - 1):
            tri = [idx[0], idx[k], idx[k + 1]]
            if len(set(tri)) == 3:
                faces.append(tri)
    for q in quads:
        add(q, 0, True)
        add(q, n, False)
    for i in range(4):                                                                # the vertical edge at each eave
        j = (i + 1) % 4
        faces += [[n + i, n + j, j], [n + i, j, i]]
    if merge:                                                                         # leave out the vertices nothing uses
        keep = [i for i in range(len(verts)) if i not in merge]
        new = {old: k for k, old in enumerate(keep)}
        return [verts[i] for i in keep], [[new[i] for i in f] for f in faces]
    return verts, faces


def roof_rise(meta: Mapping[str, Any]) -> float:
    """How far the top of a pitched roof stands above its eaves (m); 0 for a flat roof."""
    kind = m(meta, "roof")
    if kind == "flat":
        return 0.0
    width = _rectangle([list(q) for q in m(meta, "boundary")])[4]
    return (width if kind == "shed" else width / 2) * math.tan(math.radians(float(m(meta, "pitch"))))


def roof_ridge(meta: Mapping[str, Any]) -> tuple[tuple[float, float], tuple[float, float]] | None:
    """Gable ridge endpoints in plan (metres), respecting its transverse offset."""
    if m(meta, "roof") != "gable":
        return None
    centre, along, across, length, _ = _rectangle([list(q) for q in m(meta, "boundary")])
    shift = float(m(meta, "ridge_offset", 0.0))
    return tuple((centre[0] + across[0] * shift + along[0] * t,
                  centre[1] + across[1] * shift + along[1] * t) for t in (-length / 2, length / 2))  # type: ignore[return-value]


Facet = tuple[list[tuple[float, float]], tuple[float, float, float]]


def _plane(points: list[tuple[float, float, float]]) -> tuple[float, float, float]:
    """(a, b, c) of the plane z = a·x + b·y + c through the first three points that are not in a line (a facet is never vertical)."""
    p0 = points[0]
    for i in range(1, len(points)):
        for j in range(i + 1, len(points)):
            u = (points[i][0] - p0[0], points[i][1] - p0[1], points[i][2] - p0[2])
            v = (points[j][0] - p0[0], points[j][1] - p0[1], points[j][2] - p0[2])
            n = (u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0])
            if abs(n[2]) > 1e-12:
                a, b = -n[0] / n[2], -n[1] / n[2]
                return a, b, p0[2] - a * p0[0] - b * p0[1]
    raise BadRequest("A roof facet has no plane")


def roof_facets(project: Any, meta: Mapping[str, Any]) -> list[Facet]:
    """The underside of a roof as planar facets: each is a plan polygon (m) and the plane ``z = a·x + b·y + c`` (absolute z) its underside lies in.
    A flat roof is one facet; a shed roof one slope; a gable roof two; a hip roof four (a pyramid when the outline is square). The underside is the
    top surface lowered by the roof's thickness measured straight down, as the roof is built."""
    base = level_elevation(project, m(meta, "level")) + float(m(meta, "offset", 0.0))
    thickness, kind = float(m(meta, "thickness")), m(meta, "roof")
    boundary = [(float(q[0]), float(q[1])) for q in m(meta, "boundary")]
    if kind == "flat":
        return [(boundary, (0.0, 0.0, base))]
    centre, along, across, length, width = _rectangle([list(q) for q in boundary])
    rise = math.tan(math.radians(float(m(meta, "pitch"))))
    world = lambda s, t, z: (centre[0] + across[0] * s + along[0] * t, centre[1] + across[1] * s + along[1] * t, base + z - thickness)       # noqa: E731
    if kind == "shed":
        shapes = [[(-width / 2, -length / 2, 0.0), (width / 2, -length / 2, width * rise), (width / 2, length / 2, width * rise), (-width / 2, length / 2, 0.0)]]
    elif kind == "gable":
        r = width / 2 * rise
        ridge = float(m(meta, "ridge_offset", 0.0))
        if abs(ridge) >= width / 2 - 0.05:
            raise BadRequest("The ridge must remain at least 50 mm inside both eaves")
        shapes = [[(-width / 2, -length / 2, 0.0), (ridge, -length / 2, r), (ridge, length / 2, r), (-width / 2, length / 2, 0.0)],
                  [(ridge, -length / 2, r), (width / 2, -length / 2, 0.0), (width / 2, length / 2, 0.0), (ridge, length / 2, r)]]
    else:                                                                              # hip
        ridge, top = (length - width) / 2, width / 2 * rise
        pts = [(-width / 2, -length / 2, 0.0), (width / 2, -length / 2, 0.0), (width / 2, length / 2, 0.0), (-width / 2, length / 2, 0.0), (0.0, -ridge, top), (0.0, ridge, top)]
        shapes = [[pts[i] for i in q] for q in ((0, 1, 4), (1, 2, 5, 4), (2, 3, 5), (3, 0, 4, 5))]
    out: list[Facet] = []
    for shape in shapes:
        pts3 = [world(*q) for q in shape]
        ring: list[tuple[float, float]] = []
        for q in pts3:                                                                  # a square hip roof has a ridge of no length: drop repeated corners
            if not ring or math.dist(ring[-1], q[:2]) > 1e-9:
                ring.append((q[0], q[1]))
        if len(ring) > 1 and math.dist(ring[0], ring[-1]) < 1e-9:
            ring.pop()
        if len(ring) >= 3:
            out.append((ring, _plane(pts3)))
    return out


def roof_eave_edges(meta: Mapping[str, Any]) -> list[int]:
    """The outline edges (by index: edge ``i`` runs from corner ``i`` to the next) a roof sheds water to: every edge of a flat or hip roof, the long
    edges of a gable roof (its ridge runs the long way), and the low long edge of a shed roof (it rises towards the other)."""
    boundary = [tuple(q) for q in m(meta, "boundary")]
    kind = m(meta, "roof")
    count = len(boundary)
    if kind in ("flat", "hip"):
        return list(range(count))
    centre, along, across, length, width = _rectangle([list(q) for q in boundary])
    keep = []
    for i in range(count):
        a, b = boundary[i], boundary[(i + 1) % count]
        d = G.sub(b, a)
        if abs(G.dot(d, along)) < 0.5 * G.norm(d):                                     # not along the long axis: a gable end
            continue
        side = G.dot(G.sub(((a[0] + b[0]) / 2, (a[1] + b[1]) / 2), centre), across)
        if kind == "shed" and side > 0:                                               # a shed roof rises towards +across; water leaves at -across
            continue
        keep.append(i)
    return keep


def roof_eaves(meta: Mapping[str, Any]) -> list[tuple[tuple[float, float], tuple[float, float]]]:
    """The eave edges as plan segments (m), in order round the outline."""
    boundary = [tuple(q) for q in m(meta, "boundary")]
    return [(boundary[i], boundary[(i + 1) % len(boundary)]) for i in roof_eave_edges(meta)]


# ------------------------------------------------------------------------------------------------------------- roof end connections
# How a pitched roof ends at an eave, in the cross-section across that eave: the end of the slab is cut by a plane (square to the slope, plumb or
# horizontal) placed so that one point of the cut face (its underside corner, middle or top corner) stands over a chosen line of the wall that carries it
# (its near face, centre line or far face, plus an offset). "Near" is the wall face nearest the roof's ridge, "far" the outer one. The presets below are the
# 14 connection details A1 to D3 of the reference sheet, as combinations of those parameters; every parameter can then be edited on its own.
ROOF_CUTS = ("square", "plumb", "horizontal")
ROOF_ANCHORS = {"underside": 0.0, "mid": 0.5, "top": 1.0}
ROOF_END_LAYERS = ("through", "own")
# type: (title, cut, wall reference, anchor on the cut face, bearing, default heel in m: + stands above the wall top, - is embedded in it)
ROOF_END_TYPES: dict[str, tuple[str, str, str, str, str, float]] = {
    "A1": ("Square-cut roof end, near-face bearing alignment", "square", "near", "underside", "top", 0.0),
    "A2": ("Square-cut roof end, centreline bearing alignment", "square", "centre", "underside", "top", 0.0),
    "A3": ("Square-cut roof end, far-face bearing alignment", "square", "far", "underside", "top", 0.0),
    "B1": ("Plumb-cut roof end, near-face alignment", "plumb", "near", "underside", "top", 0.0),
    "B2": ("Plumb-cut roof end, centreline alignment", "plumb", "centre", "underside", "top", 0.0),
    "B3": ("Plumb-cut roof end, far-face alignment", "plumb", "far", "underside", "top", 0.0),
    "C1": ("Horizontal-cut roof end, far-face edge alignment", "horizontal", "far", "underside", "top", 0.0),
    "C2": ("Horizontal-cut roof end, projecting", "horizontal", "near", "mid", "top", 0.0),
    "C3": ("Horizontal-cut roof end, centreline-referenced", "horizontal", "centre", "mid", "top", 0.0),
    "C4": ("Horizontal-cut roof end, flush alignment", "horizontal", "far", "top", "top", 0.0),
    "C5": ("Horizontal-cut roof end, near-face edge alignment", "horizontal", "near", "top", "top", 0.0),
    "D1": ("Raised-heel roof connection", "square", "near", "underside", "top", 0.1),
    "D2": ("Plumb-cut roof end, near-face butt abutment", "plumb", "near", "underside", "face", 0.0),
    "D3": ("Embedded/intersecting roof end, plumb-cut", "plumb", "far", "underside", "top", -0.1),
}
ROOF_END_TOLERANCE = 0.002             # m: a roof corner this close to its target height is seated


def _line_hit(p0: tuple[float, float], dv: tuple[float, float], c: float, tan: float) -> tuple[float, float]:
    """Where the line p0 + k·dv crosses the slope line z = c − q·tan (section coordinates: q outward from the outline, z up)."""
    k = (c - p0[1] - p0[0] * tan) / (dv[1] + dv[0] * tan)
    return (p0[0] + k * dv[0], p0[1] + k * dv[1])


def end_cut(cut: str, lam: float, q_ref: float, tan: float, top_c: float, t: float) -> tuple[tuple[float, float], tuple[float, float], tuple[tuple[float, float], tuple[float, float]]]:
    """The cut that puts the point at fraction ``lam`` of the cut face (0 the underside corner, 1 the top corner) over ``q_ref``, for a slab whose top
    surface is z = top_c - q·tan and that is ``t`` thick straight down. Returns the underside corner, the top corner and the cut line (point, direction)."""
    alpha = math.atan(tan)
    if cut == "plumb":
        line = ((q_ref, 0.0), (0.0, 1.0))
    elif cut == "square":
        q_u = q_ref - lam * t * math.cos(alpha) * math.sin(alpha)
        line = ((q_u, top_c - t - q_u * tan), (math.sin(alpha), math.cos(alpha)))
    else:
        q_u = q_ref - lam * t / tan
        line = ((q_u, top_c - t - q_u * tan), (1.0, 0.0))
    return _line_hit(*line, top_c - t, tan), _line_hit(*line, top_c, tan), line


def roof_end_config(meta: Mapping[str, Any], edge: int) -> dict[str, Any] | None:
    stored = (m(meta, "roof_ends") or {}).get(str(edge))
    return dict(stored) if stored else None


def normalise_roof_end(p: Mapping[str, Any], current: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """A complete, valid connection from what was given: a preset type fills the rest, any parameter then overrides it (mm in, m stored)."""
    base = dict(current or {})
    kind = p.get("type", base.get("type", "B1"))
    if kind != "custom" and kind not in ROOF_END_TYPES:
        raise BadRequest(f"type must be custom or one of {', '.join(ROOF_END_TYPES)}")
    if "type" in p and kind in ROOF_END_TYPES:                                       # choosing a preset resets the parameters it defines
        _, cut, ref, anchor, bearing, heel = ROOF_END_TYPES[kind]
        base = {"cut": cut, "ref": ref, "anchor": anchor, "bearing": bearing, "heel": heel, "offset": 0.0, "layers": base.get("layers", "through"), "wall": base.get("wall")}
    cfg = {"type": kind, "cut": base.get("cut", "plumb"), "ref": base.get("ref", "near"), "anchor": base.get("anchor", "underside"), "bearing": base.get("bearing", "top"),
           "heel": float(base.get("heel", 0.0)), "offset": float(base.get("offset", 0.0)), "layers": base.get("layers", "through"), "wall": base.get("wall")}
    if "cut" in p:
        cfg["cut"] = _choice(p["cut"], ROOF_CUTS, "cut orientation")
    if "ref" in p:
        cfg["ref"] = _choice(p["ref"], WALL_REFS, "wall alignment")
    if "anchor" in p:
        cfg["anchor"] = _choice(p["anchor"], tuple(ROOF_ANCHORS), "cut anchor")
    if "bearing" in p:
        cfg["bearing"] = _choice(p["bearing"], ("top", "face"), "bearing condition")
    elif "face" in p:
        # Older roof-end callers use "face" for the bearing condition.
        # The canonical "bearing" key takes precedence when both are present.
        cfg["bearing"] = _choice(p["face"], ("top", "face"), "bearing condition")
    if "layers" in p:
        cfg["layers"] = _choice(p["layers"], ROOF_END_LAYERS, "layer behaviour")
    if "heel" in p:
        cfg["heel"] = number(p["heel"], "heel (mm)", -5000, 5000) / 1000.0
    if "offset" in p:
        cfg["offset"] = number(p["offset"], "offset (mm)", -5000, 5000) / 1000.0
    if "wall" in p:
        cfg["wall"] = text(p["wall"], "wall", 80) if p["wall"] else None
    if kind in ROOF_END_TYPES and (cfg["cut"], cfg["ref"], cfg["anchor"]) != ROOF_END_TYPES[kind][1:4]:
        cfg["type"] = "custom"                                                       # edited away from its preset: it is its own detail now
    return cfg


def _edge_section(meta: Mapping[str, Any], edge: int) -> dict[str, Any]:
    boundary = [tuple(q) for q in m(meta, "boundary")]
    centre, along, across, length, width = _rectangle([list(q) for q in boundary])
    a, b = boundary[edge], boundary[(edge + 1) % len(boundary)]
    sigma = 1.0 if G.dot(G.sub(((a[0] + b[0]) / 2, (a[1] + b[1]) / 2), centre), across) > 0 else -1.0
    return {"a": a, "b": b, "sigma": sigma, "along": along, "across": across, "centre": centre, "length": length, "width": width,
            "normal": (across[0] * sigma, across[1] * sigma), "tan": math.tan(math.radians(float(m(meta, "pitch"))))}


def _wall_under_eave(project: Any, sec: Mapping[str, Any], under_z: float, explicit: str | None) -> dict[str, Any] | None:
    """The wall that carries an eave: parallel to it, overlapping most of its length, nearest to it in plan and with its top near the roof."""
    a, nrm, along = sec["a"], sec["normal"], sec["along"]
    best: tuple[float, dict[str, Any]] | None = None
    for wid in all_ids(project.model, metadata={f"{NS}:category": "wall"}):
        if explicit and wid != explicit:
            continue
        wm = meta_of(project, wid)
        s, e = tuple(m(wm, "start")), tuple(m(wm, "end"))
        d = G.sub(e, s)
        if G.norm(d) < 1e-6 or abs(d[0] * sec["along"][1] - d[1] * sec["along"][0]) > 0.02 * G.norm(d):
            continue
        lo, hi = sorted((G.dot(G.sub(s, a), along), G.dot(G.sub(e, a), along)))
        if min(hi, sec["length"]) - max(lo, 0.0) < 0.25 * sec["length"] and not explicit:
            continue
        mid = ((s[0] + e[0]) / 2, (s[1] + e[1]) / 2)
        q_c = G.dot(G.sub(mid, a), nrm)
        top = level_elevation(project, m(wm, "level")) + float(m(wm, "base_offset", 0.0)) + float(m(wm, "height"))
        if not explicit and (abs(q_c) > 1.5 or abs(top - under_z) > 3.0):
            continue
        thick = float(m(wm, "thickness"))
        if best is None or abs(q_c) < best[0]:
            best = (abs(q_c), {"id": wid, "q_centre": q_c, "q_near": q_c - thick / 2, "q_far": q_c + thick / 2, "top": top, "thickness": thick})
    return best[1] if best else None


def roof_end_cuts(project: Any, meta: Mapping[str, Any], overrides: Mapping[int, Mapping[str, Any]] | None = None) -> dict[int, dict[str, Any]]:
    """Every eave of a roof that has an end connection, resolved against the walls as they are now: the cut line and its corners in the eave's
    cross-section (``q`` outward from the outline, ``z`` m above the roof's top surface at the outline), where it lands on the wall, and what is
    wrong or notable about it (``notes``). Raises when a cut would leave nothing of the slope."""
    out: dict[int, dict[str, Any]] = {}
    kind = m(meta, "roof")
    configs = {int(k): dict(v) for k, v in (m(meta, "roof_ends") or {}).items()}
    for k, v in (overrides or {}).items():
        configs[int(k)] = dict(v)
    if not configs:
        return out
    if kind not in ("gable", "shed"):                                                    # a roof changed to flat or hip keeps its settings but they have no effect
        return out
    eaves = roof_eave_edges(meta)
    t = float(m(meta, "thickness"))
    base = level_elevation(project, m(meta, "level")) + float(m(meta, "offset", 0.0))                  # the top surface at the outline
    for edge, cfg in sorted(configs.items()):
        if edge not in eaves:
            continue
        sec = _edge_section(meta, edge)
        tan = sec["tan"]
        wall = _wall_under_eave(project, sec, base - t, cfg.get("wall"))
        notes: list[dict[str, str]] = []
        if cfg.get("wall") and wall is None:
            notes.append({"severity": "warning", "code": "wall_missing", "message": "The wall this end is tied to is gone or is not parallel to the eave: positioned from the roof outline instead"})
        if wall is None:
            wall_q = {"near": 0.0, "centre": 0.0, "far": 0.0}
            if not cfg.get("wall"):
                notes.append({"severity": "info", "code": "no_wall", "message": "No wall found under this eave: the cut is positioned from the roof outline"})
        else:
            wall_q = {"near": wall["q_near"], "centre": wall["q_centre"], "far": wall["q_far"]}
        q_ref = wall_q[cfg["ref"]] + float(cfg.get("offset", 0.0))
        lam = ROOF_ANCHORS[cfg["anchor"]]
        u, tp, line = end_cut(cfg["cut"], lam, q_ref, tan, 0.0, t)
        if max(u[0], tp[0]) > 5.0:
            raise BadRequest("The cut would end more than 5 m outside the roof outline")
        ridge = float(m(meta, "ridge_offset", 0.0)) if kind == "gable" else None
        half = sec["width"] / 2
        far_side = ridge if ridge is not None else -sec["sigma"] * half                               # where the slope this eave belongs to begins
        for q, _z in (u, tp):                                                                          # a cut must leave some of the slope
            if half + q - sec["sigma"] * far_side < 0.02:
                raise BadRequest(f"The end cut of eave {edge + 1} would cut away the whole slope up to the {'ridge' if ridge is not None else 'high edge'}")
        p_anchor = (u[0] + lam * (tp[0] - u[0]), u[1] + lam * (tp[1] - u[1]))
        item: dict[str, Any] = {"edge": edge, "cfg": cfg, "sigma": sec["sigma"], "wall": wall, "q_ref": q_ref, "line": line, "under": u, "top": tp, "anchor": p_anchor,
                                "base": base, "thickness": t, "tan": tan, "notes": notes, "wall_q": wall_q}
        if wall is not None:
            z_anchor = base + p_anchor[1]
            gap = z_anchor - wall["top"]
            item["gap"] = gap
            heel = float(cfg.get("heel", 0.0))
            face = cfg.get("bearing", "top") == "face"
            item["seat_delta"] = ((base + tp[1]) - wall["top"] - heel) if face else gap - heel          # an abutment is seated by its upper corner, a bearing by its lower one
            projection = max(0.0, max(u[0], tp[0]) - wall["q_far"])
            item["projection"] = projection
            delta = item["seat_delta"]
            if face:
                if abs(q_ref - wall["q_near"]) > 0.005 or cfg["cut"] != "plumb":
                    notes.append({"severity": "info", "code": "abut_offset", "message": f"The cut stands {abs(q_ref - wall['q_near']) * 1000:.0f} mm from the near face of the wall: it only abuts it with a plumb cut at 0 mm offset"})
                if delta > ROOF_END_TOLERANCE:
                    notes.append({"severity": "warning", "code": "wall_below_roof", "message": f"The wall top is {delta * 1000:.0f} mm below the roof's upper corner at the abutment"})
                elif delta < -ROOF_END_TOLERANCE:
                    notes.append({"severity": "info", "code": "wall_above_roof", "message": f"The wall rises {-delta * 1000:.0f} mm above the roof's upper corner (aligned at 0 mm)"})
                else:
                    notes.append({"severity": "info", "code": "abutment", "message": "The roof abuts the near face of the wall with its upper corner at the wall top: vertical face contact, not bearing on the wall top. Its own support is not modelled"})
            else:
                if delta > ROOF_END_TOLERANCE:
                    notes.append({"severity": "warning", "code": "roof_floating", "message": f"The roof corner stands {delta * 1000:.0f} mm above where it should bear ({gap * 1000:.0f} mm above the wall top, target {heel * 1000:.0f}): seat the roof or accept the gap"})
                elif delta < -ROOF_END_TOLERANCE:
                    notes.append({"severity": "warning", "code": "roof_embedded", "message": f"The roof corner is {-delta * 1000:.0f} mm lower than its target ({gap * 1000:.0f} mm from the wall top, target {heel * 1000:.0f}): it overlaps the wall"})
                elif heel > ROOF_END_TOLERANCE:
                    notes.append({"severity": "info", "code": "raised_heel", "message": f"Raised heel: the roof corner stands {gap * 1000:.0f} mm above the wall top; it needs a designed bearing and tie-down"})
                elif heel < -ROOF_END_TOLERANCE:
                    notes.append({"severity": "info", "code": "embedded", "message": f"Embedded end: the roof reaches {-gap * 1000:.0f} mm into the wall (an overlap of the two solids, not a notch cut in the wall)"})
                else:
                    notes.append({"severity": "info", "code": "bearing", "message": "The roof bears on the wall top"})
                inside = min(max(u[0], tp[0]), wall["q_far"]) - max(min(u[0], tp[0]), wall["q_near"])
                if cfg["cut"] == "horizontal" and abs(delta) <= ROOF_END_TOLERANCE:
                    if abs(inside) <= ROOF_END_TOLERANCE:
                        notes.append({"severity": "info", "code": "edge_contact", "message": "Edge contact: the horizontal cut meets the wall at its edge, without a horizontal bearing overlap"})
                    elif inside < 0:
                        notes.append({"severity": "warning", "code": "no_bearing", "message": "The horizontal bearing face does not touch the top of the wall"})
                elif cfg["cut"] != "horizontal" and not wall["q_near"] - ROOF_END_TOLERANCE <= u[0] <= wall["q_far"] + ROOF_END_TOLERANCE and abs(delta) <= ROOF_END_TOLERANCE:
                    notes.append({"severity": "warning", "code": "corner_off_wall", "message": "The roof's lower corner is not over the wall"})
            if projection > ROOF_END_TOLERANCE:
                notes.append({"severity": "info", "code": "projection", "message": f"The roof projects {projection * 1000:.0f} mm beyond the far face of the wall"})
        out[edge] = item
    return out


def effective_boundary(project: Any, meta: Mapping[str, Any]) -> list[tuple[float, float]]:
    """The outline with every eave that has an end connection moved to where its cut ends (the roof's outermost corner), which is where its fascia
    and gutter hang."""
    boundary = [tuple(map(float, q)) for q in m(meta, "boundary")]
    if not m(meta, "roof_ends"):
        return boundary
    for edge, c in roof_end_cuts(project, meta).items():
        sec = _edge_section(meta, edge)
        shift = max(c["under"][0], c["top"][0])
        for i in (edge, (edge + 1) % len(boundary)):
            boundary[i] = (boundary[i][0] + sec["normal"][0] * shift, boundary[i][1] + sec["normal"][1] * shift)
    return boundary


def seat_roof(project: Any, oid: str, edge: int) -> float:
    """Raise or lower a roof so the corner of one end connection bears as designed. The whole roof moves (one level offset), so its other ends move with it:
    returns by how much (m, + up)."""
    meta = meta_of(project, oid)
    cut = roof_end_cuts(project, meta).get(edge)
    if cut is None or cut["wall"] is None:
        raise BadRequest("Seating needs an end connection on a wall that carries this eave")
    move = -cut["seat_delta"]
    _attach(project, oid, {"offset": float(m(meta, "offset", 0.0)) + move})
    return move


def set_roof_end(project: Any, oid: str, edge: Any, params: Mapping[str, Any], seat: bool = False) -> dict[str, Any]:
    meta = meta_of(project, oid)
    if m(meta, "category") != "roof" or m(meta, "roof") not in ("gable", "shed"):
        raise BadRequest("End connections are defined for gable and shed roofs")
    try:
        edge = int(edge)
    except (TypeError, ValueError):
        raise BadRequest("edge must be the number of an eave edge") from None
    if edge not in roof_eave_edges(meta):
        raise BadRequest(f"Edge {edge} is not an eave of this roof (eaves: {', '.join(str(e) for e in roof_eave_edges(meta))})")
    cfg = normalise_roof_end(params, roof_end_config(meta, edge))
    ends = dict(m(meta, "roof_ends") or {})
    ends[str(edge)] = cfg
    _attach(project, oid, {"roof_ends": ends})
    moved = 0.0
    try:
        roof_end_cuts(project, meta_of(project, oid))                                   # refuses a cut that leaves nothing of the slope, before anything is built
        if seat:
            moved = seat_roof(project, oid, edge)
        regenerate_roof(project, oid)
    except BadRequest:
        raise
    from . import gutters as GU
    GU.follow(project, oid)
    return {"id": oid, "edge": edge, "end": cfg, "roof_moved": moved}


def clear_roof_end(project: Any, oid: str, edge: Any) -> None:
    meta = meta_of(project, oid)
    ends = dict(m(meta, "roof_ends") or {})
    if str(edge) not in ends:
        raise BadRequest("That eave has no end connection")
    del ends[str(edge)]
    _attach(project, oid, {"roof_ends": ends or None})
    regenerate_roof(project, oid)
    from . import gutters as GU
    GU.follow(project, oid)


def preview_roof_end(project: Any, params: Mapping[str, Any]) -> dict[str, Any]:
    """What a connection would make, for one eave, without making it: the cross-section to draw, the numbers and the findings. Read-only."""
    oid = text(params.get("id"), "id", 80)
    if not alive(project, oid) or m(meta_of(project, oid), "category") != "roof":
        raise NotFound(f"Roof {oid} does not exist")
    meta = meta_of(project, oid)
    if m(meta, "roof") not in ("gable", "shed"):
        raise BadRequest("End connections are defined for gable and shed roofs")
    edge = int(params.get("edge", -1))
    if edge not in roof_eave_edges(meta):
        raise BadRequest(f"Edge {edge} is not an eave of this roof")
    cfg = normalise_roof_end(params, roof_end_config(meta, edge))
    cut = roof_end_cuts(project, meta, {edge: cfg})[edge]
    t, tan, wall = cut["thickness"], cut["tan"], cut["wall"]
    ref_z = wall["top"] if wall else cut["base"]
    z = lambda value: round(value + cut["base"] - ref_z, 6)                          # noqa: E731  heights relative to the wall top (or the roof's top at the outline)
    q0 = min(cut["under"][0], cut["top"][0], cut["wall_q"]["near"]) - 0.7
    slab = [[round(q0, 6), z(-t - q0 * tan)], [round(cut["under"][0], 6), z(cut["under"][1])], [round(cut["top"][0], 6), z(cut["top"][1])], [round(q0, 6), z(-q0 * tan)]]
    return {"id": oid, "edge": edge, "end": cfg, "slab": slab, "reference": "wall top" if wall else "roof top at the outline",
            "wall": ({"id": wall["id"], "name": project.model.get(wall["id"])["name"], "near": round(wall["q_near"], 6), "far": round(wall["q_far"], 6),
                      "centre": round(wall["q_centre"], 6), "top": 0.0, "base": -1.0} if wall else None),
            "anchor": [round(cut["anchor"][0], 6), z(cut["anchor"][1])], "q_ref": round(cut["q_ref"], 6),
            "gap_mm": round(cut["gap"] * 1000, 3) if "gap" in cut else None, "seat_mm": round(-cut["seat_delta"] * 1000, 3) if "seat_delta" in cut else None,
            "projection_mm": round(cut.get("projection", 0.0) * 1000, 3), "notes": cut["notes"],
            "perpendicular_thickness_mm": round(t * math.cos(math.atan(tan)) * 1000, 3)}


def roof_end_issues(project: Any, oid: str, meta: Mapping[str, Any], label: str) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    stored = m(meta, "roof_ends") or {}
    if stored and m(meta, "roof") not in ("gable", "shed"):
        return [issue("warning", oid, f"{label} keeps end connections that only apply to gable and shed roofs: they are ignored", "connection")]
    for key in stored:
        if m(meta, "roof") in ("gable", "shed") and int(key) not in roof_eave_edges(meta):
            out.append(issue("warning", oid, f"{label}: the end connection set for edge {int(key) + 1} no longer applies (it is not an eave any more)", "connection"))
    try:
        cuts = roof_end_cuts(project, meta)
    except BadRequest as exc:
        return [issue("error", oid, f"{label}: {exc}", "geometry")]
    for edge, c in cuts.items():
        for note in c["notes"]:
            out.append(issue(note["severity"], oid, f"{label}, eave {edge + 1} ({c['cfg']['type']}): {note['message']}", "connection"))
    return out


def _refresh_roof_ends(project: Any) -> None:
    """A wall that carries a roof end has moved or changed: rebuild the roofs that have end connections."""
    for rid in all_ids(project.model, metadata={f"{NS}:category": "roof"}):
        if m(meta_of(project, rid), "roof_ends"):
            regenerate_roof(project, rid)
            from . import gutters as GU
            GU.follow(project, rid)


# ------------------------------------------------------------------------------------------------------------- roof windows
# A roof window (dakraam) sits in the plane of a gable or shed roof, at a place measured from the eave (x along the eave from its start corner, d up the slope
# to its centre), so it follows the roof when the roof's pitch, ridge, thickness, level or end connections change. Its opening goes straight through every layer
# of the roof (plumb reveals). The slab is rebuilt in pieces around the opening, so the hole is real geometry in the roof element, and the section, the
# elevations and the 3D view all show it without a separate drawing.
ROOF_WINDOW_CLEARANCE = 0.002          # m: the opening is this much larger than the frame all round
ROOF_WINDOW_MARGIN = 0.02              # m: least distance of an opening from the ridge, the end of the slope and the verges


def roof_windows(project: Any, roof_id: str) -> list[str]:
    return [oid for oid in project.model.query_ids(metadata={f"{NS}:host": roof_id}, limit=10_000) if m(meta_of(project, oid), "category") == "roof_window"]


def roof_window_frame(project: Any, roof: Mapping[str, Any], wm: Mapping[str, Any], cuts: Mapping[int, Mapping[str, Any]] | None = None) -> dict[str, Any]:
    """Where a roof window is, in the roof's own section coordinates (s across the roof, t along it, z above the roof's top surface at the outline), the opening
    it needs in the slab and the axes of its frame. Raises, with the reason, when it does not fit on its slope."""
    if m(roof, "roof") not in ("gable", "shed"):
        raise BadRequest("Roof windows are defined for gable and shed roofs")
    edge = int(m(wm, "edge"))
    if edge not in roof_eave_edges(roof):
        raise BadRequest(f"Edge {edge + 1} is not an eave of this roof, so a roof window cannot be on it")
    sec = _edge_section(roof, edge)
    sigma, tan, half, length = sec["sigma"], sec["tan"], sec["width"] / 2, sec["length"]
    alpha = math.atan(tan)
    ca, sa = math.cos(alpha), math.sin(alpha)
    width, height, depth = float(m(wm, "width")), float(m(wm, "height")), float(m(wm, "depth", 0.12))
    d, x = float(m(wm, "d")), float(m(wm, "x"))
    q_c = -d * ca
    reach = (height * ca + depth * sa) / 2 + ROOF_WINDOW_CLEARANCE                          # half the opening in plan, across the slope
    q_lo, q_hi = q_c - reach, q_c + reach
    ridge = float(m(roof, "ridge_offset", 0.0)) if m(roof, "roof") == "gable" else -sigma * half
    q_end = min((min(c["under"][0], c["top"][0]) for e, c in (cuts or {}).items() if c["sigma"] == sigma), default=0.0)
    if q_hi > q_end - ROOF_WINDOW_MARGIN:
        raise BadRequest("The roof window would reach the end of its slope: move it up the slope or make it shorter")
    if q_lo < -(half - sigma * ridge) + ROOF_WINDOW_MARGIN:
        raise BadRequest("The roof window would reach the ridge: move it down the slope or make it shorter")
    a, b = sec["a"], sec["b"]
    edge_dir = G.unit(G.sub(b, a))
    centre_xy = (a[0] + edge_dir[0] * x, a[1] + edge_dir[1] * x)
    t_c = G.dot(G.sub(centre_xy, sec["centre"]), sec["along"])
    t0, t1 = t_c - width / 2 - ROOF_WINDOW_CLEARANCE, t_c + width / 2 + ROOF_WINDOW_CLEARANCE
    if t0 < -length / 2 + ROOF_WINDOW_MARGIN or t1 > length / 2 - ROOF_WINDOW_MARGIN:
        raise BadRequest("The roof window would reach the end of the roof (the verge): move it along the eave")
    s_a, s_b = sorted((sigma * (half + q_lo), sigma * (half + q_hi)))
    s_c = sigma * (half + q_c)
    kerb = float(m(wm, "kerb", 0.0))
    return {"sigma": sigma, "s0": s_a, "s1": s_b, "t0": t0, "t1": t1, "s_c": s_c, "t_c": t_c, "z_c": d * sa, "q_c": q_c, "alpha": alpha, "sec": sec,
            "up": (-sigma * ca, sa), "normal": (sigma * sa, ca), "kerb": kerb, "width": width, "height": height, "depth": depth,
            "plan": [(sec["centre"][0] + sec["across"][0] * s + sec["along"][0] * t, sec["centre"][1] + sec["across"][1] * s + sec["along"][1] * t)
                     for s, t in ((s_a, t0), (s_b, t0), (s_b, t1), (s_a, t1))]}


def roof_window_holes(project: Any, roof_id: str, roof: Mapping[str, Any], cuts: Mapping[int, Mapping[str, Any]] | None) -> list[dict[str, Any]]:
    """The openings of every roof window on a roof, checked not to overlap one another."""
    holes = [roof_window_frame(project, roof, meta_of(project, wid), cuts) | {"id": wid} for wid in roof_windows(project, roof_id)]
    for i, p in enumerate(holes):
        for q in holes[i + 1:]:
            if p["s0"] < q["s1"] + ROOF_WINDOW_MARGIN and q["s0"] < p["s1"] + ROOF_WINDOW_MARGIN and p["t0"] < q["t1"] + ROOF_WINDOW_MARGIN and q["t0"] < p["t1"] + ROOF_WINDOW_MARGIN:
                raise BadRequest(f"Two roof windows ({project.model.get(p['id'])['name']} and {project.model.get(q['id'])['name']}) would overlap or touch")
    return holes


def _clip_s(poly: list[tuple[float, float]], lo: float, hi: float) -> list[tuple[float, float]]:
    """A polygon in (s, z) limited to lo <= s <= hi (Sutherland-Hodgman; the roof's section is one band in s, so one piece comes back)."""
    def against(points: list[tuple[float, float]], inside: Any, cross: float) -> list[tuple[float, float]]:
        out: list[tuple[float, float]] = []
        for i, p in enumerate(points):
            q = points[(i + 1) % len(points)]
            if inside(p):
                out.append(p)
            if inside(p) != inside(q):
                k = (cross - p[0]) / (q[0] - p[0])
                out.append((cross, p[1] + k * (q[1] - p[1])))
        return out
    if lo > -math.inf:
        poly = against(poly, lambda p: p[0] >= lo - 1e-12, lo)
    if hi < math.inf and poly:
        poly = against(poly, lambda p: p[0] <= hi + 1e-12, hi)
    return poly


def _slab_with_holes(profile: list[tuple[float, float]], length: float, holes: list[dict[str, Any]]) -> G.Mesh:
    """The roof section ``profile`` (s, z) swept along t over ``length``, with a plumb opening through it for every hole (s0, s1, t0, t1): the slab is made in
    pieces, each a closed prism, so that no boolean operation is needed and the reveals are exact."""
    stops = sorted({-length / 2, length / 2, *(h["t0"] for h in holes), *(h["t1"] for h in holes)})
    verts: list[list[float]] = []
    faces: list[list[int]] = []
    for ta, tb in zip(stops, stops[1:]):
        if tb - ta < 1e-9:
            continue
        gone = sorted((h["s0"], h["s1"]) for h in holes if h["t0"] <= ta + 1e-9 and h["t1"] >= tb - 1e-9)
        kept, cursor = [], -math.inf
        for s0, s1 in gone:
            kept.append((cursor, s0))
            cursor = s1
        kept.append((cursor, math.inf))
        for lo, hi in kept:
            piece = _clip_s(profile, lo, hi)
            if len(piece) >= 3 and abs(G.signed_area(piece)) > 1e-10:
                v, f_ = G.prism(piece, ta, tb)
                faces += [[a + len(verts), b + len(verts), c + len(verts)] for a, b, c in f_]
                verts += [list(p) for p in v]
    return verts, faces


def regenerate_roof_window(project: Any, oid: str) -> None:
    """The window's own solid (a frame and a pane in the plane of the roof), placed from the roof it is in."""
    meta = meta_of(project, oid)
    roof_id = str(m(meta, "host", ""))
    if not alive(project, roof_id) or category(project, roof_id) != "roof":
        raise BadRequest("The roof window has lost its roof")
    roof = meta_of(project, roof_id)
    fr = roof_window_frame(project, roof, meta, roof_end_cuts(project, roof))
    base = level_elevation(project, m(roof, "level")) + float(m(roof, "offset", 0.0))
    sec = fr["sec"]
    w, h, depth, fw = fr["width"], fr["height"], fr["depth"], min(float(m(meta, "frame_width", 0.07)), fr["width"] / 3, fr["height"] / 3)
    pane = 0.024
    parts = [_box(-w / 2, -w / 2 + fw, -h / 2, h / 2, -depth, 0.0), _box(w / 2 - fw, w / 2, -h / 2, h / 2, -depth, 0.0),
             _box(-w / 2 + fw, w / 2 - fw, -h / 2, -h / 2 + fw, -depth, 0.0), _box(-w / 2 + fw, w / 2 - fw, h / 2 - fw, h / 2, -depth, 0.0),
             _box(-w / 2 + fw, w / 2 - fw, -h / 2 + fw, h / 2 - fw, -depth / 2 - pane / 2, -depth / 2 + pane / 2)]
    s_c, z_c = fr["s_c"] + fr["normal"][0] * fr["kerb"], fr["z_c"] + fr["normal"][1] * fr["kerb"]
    verts: list[list[float]] = []
    faces: list[list[int]] = []
    for v, f_ in parts:
        faces += [[a + len(verts), b + len(verts), c + len(verts)] for a, b, c in f_]
        for x, y, z in v:                                                   # x along the eave, y up the slope, z out of the roof
            s = s_c + fr["up"][0] * y + fr["normal"][0] * z
            t = fr["t_c"] + x
            verts.append([sec["centre"][0] + sec["across"][0] * s + sec["along"][0] * t, sec["centre"][1] + sec["across"][1] * s + sec["along"][1] * t,
                          base + z_c + fr["up"][1] * y + fr["normal"][1] * z])
    _set_mesh(project, oid, _positive_volume((verts, faces)))
    _attach(project, oid, {"level": m(roof, "level"), "plan": [list(p) for p in fr["plan"]]})


def add_roof_window(project: Any, p: Mapping[str, Any]) -> str:
    roof_id = text(p.get("roof"), "roof", 80)
    if not alive(project, roof_id) or category(project, roof_id) != "roof":
        raise BadRequest("Select a roof to put the window in")
    roof = meta_of(project, roof_id)
    if m(roof, "roof") not in ("gable", "shed"):
        raise BadRequest("Roof windows are defined for gable and shed roofs")
    eaves = roof_eave_edges(roof)
    edge = int(p.get("edge", eaves[0]))
    if edge not in eaves:
        raise BadRequest(f"Edge {edge} is not an eave of this roof (eaves: {', '.join(str(e) for e in eaves)})")
    sec = _edge_section(roof, edge)
    slope = (sec["width"] / 2 - sec["sigma"] * (float(m(roof, "ridge_offset", 0.0)) if m(roof, "roof") == "gable" else -sec["sigma"] * sec["width"] / 2)) / math.cos(math.atan(sec["tan"]))
    height = number(p.get("height", 980), "height", 100, 5000) / 1000.0
    values = {"category": "roof_window", "type": "Roof Window", "host": roof_id, "edge": edge, "level": m(roof, "level"),
              "width": number(p.get("width", 780), "width", 100, 5000) / 1000.0, "height": height,
              "x": (number(p["x"], "x", 0, 1e6) / 1000.0) if p.get("x") is not None else math.dist(sec["a"], sec["b"]) / 2,
              "d": (number(p["d"], "d", 0, 1e6) / 1000.0) if p.get("d") is not None else slope / 2,
              "kerb": number(p.get("kerb", 0), "kerb", -500, 1000) / 1000.0, "depth": number(p.get("depth", 120), "depth", 20, 600) / 1000.0,
              "frame_width": number(p.get("frame_width", 70), "frame width", 10, 500) / 1000.0, "material": "Glass"}
    oid = project.model.add_box(width=1.0, depth=1.0, height=1.0, name=text(p.get("name") or "Roof Window", "name", 80))
    _attach(project, oid, values)
    if p.get("x") is not None:
        regenerate_roof(project, roof_id)                                          # refuses (and the command rolls back) when it does not fit
        return oid
    mid, step, error = float(values["x"]), values["width"] + 0.3, None
    for k in range(0, 9):                                                          # no place asked for: the middle of the eave, else the nearest free place beside it
        for sign in ((1,) if k == 0 else (1, -1)):
            _attach(project, oid, {"x": mid + sign * k * step})
            try:
                regenerate_roof(project, roof_id)
                return oid
            except BadRequest as exc:
                error = exc
    raise error if error else BadRequest("The roof window does not fit")


def _roof_mesh(meta: Mapping[str, Any], base: float, thickness: float, cuts: Mapping[int, Mapping[str, Any]] | None = None, offset: float = 0.0,
               holes: list[dict[str, Any]] | None = None) -> G.Mesh:
    """One slab of a roof: its top surface where the roof's top is when its eaves are at ``base``, ``thickness`` thick straight down. ``cuts`` (see
    ``roof_end_cuts``) says where each eave is cut off; ``offset`` is how far below the whole roof's top surface this slab's own top lies (a layer)."""
    kind = m(meta, "roof")
    boundary = m(meta, "boundary")
    if kind == "flat":
        return G.prism([tuple(q) for q in boundary], base, base + thickness)
    centre, along, across, length, width = _rectangle(boundary)
    rise_angle = math.tan(math.radians(float(m(meta, "pitch"))))
    by_side = {c["sigma"]: c for c in (cuts or {}).values()}

    def end_pair(sigma: float) -> tuple[tuple[float, float], tuple[float, float]]:
        """The underside and top corners of this slab at one eave: square to the outline's plane unless an end connection cuts it."""
        c = by_side.get(sigma)
        if c is None:
            return (sigma * width / 2, -thickness), (sigma * width / 2, 0.0)
        if c["cfg"]["layers"] == "own":
            u, tp, _ = end_cut(c["cfg"]["cut"], ROOF_ANCHORS[c["cfg"]["anchor"]], c["q_ref"], rise_angle, 0.0, thickness)
        else:
            p0, dv = c["line"]
            p0 = (p0[0], p0[1] + offset)                                              # the whole roof's section, seen from this layer
            u, tp = _line_hit(p0, dv, -thickness, rise_angle), _line_hit(p0, dv, 0.0, rise_angle)
        return (sigma * (width / 2 + u[0]), u[1]), (sigma * (width / 2 + tp[0]), tp[1])

    if kind == "hip":
        return _positive_volume(_hip_mesh(centre, along, across, length, width, rise_angle, thickness, base))
    if kind == "gable":
        r = width / 2 * rise_angle
        ridge = float(m(meta, "ridge_offset", 0.0))
        if abs(ridge) >= width / 2 - 0.05:
            raise BadRequest("The ridge must remain at least 50 mm inside both eaves")
        (u_lo, t_lo), (u_hi, t_hi) = end_pair(-1.0), end_pair(1.0)
        profile = [u_lo, (ridge, r - thickness), u_hi, t_hi, (ridge, r), t_lo]
    else:
        r = width * rise_angle
        (u_lo, t_lo) = end_pair(-1.0)
        profile = [u_lo, (width / 2, r - thickness), (width / 2, r), t_lo]
    verts, faces = _slab_with_holes(profile, length, holes or []) if holes else G.prism(profile, -length / 2, length / 2)      # (s, z, t): across, up, along
    mapped = [[centre[0] + across[0] * s + along[0] * t, centre[1] + across[1] * s + along[1] * t, base + z] for s, z, t in verts]
    return _positive_volume((mapped, faces))


def regenerate_roof(project: Any, oid: str) -> None:
    meta = project.model.get(oid)["metadata"]
    base = level_elevation(project, m(meta, "level")) + float(m(meta, "offset", 0.0))
    from . import layers as LY
    try:
        cuts = roof_end_cuts(project, meta)
        holes = roof_window_holes(project, oid, meta, cuts) if m(meta, "roof") in ("gable", "shed") else []
        if LY.is_layered(meta):                                                    # one slab per layer, each lowered by the layers above it
            verts: list[Any] = []
            faces: list[Any] = []
            layers = LY.stack(project, oid)
            counts: list[int] = []
            whole = LY.total(layers)
            for lay in layers:
                # a flat roof stands on its level (its top rises as it thickens); a pitched one hangs from its eaves line (its underside drops)
                at_base = base + whole - lay["offset"] - lay["thickness"] if m(meta, "roof") == "flat" else base - lay["offset"]
                v, f = _roof_mesh(meta, at_base, lay["thickness"], cuts, 0.0 if m(meta, "roof") == "flat" else lay["offset"], holes)
                at = len(verts)
                verts += [list(p) for p in v]
                faces += [[a + at, b + at, c + at] for a, b, c in f]
                counts.append(len(f))
            LY.record(project, oid, counts)
            mesh: G.Mesh = _positive_volume((verts, faces))
        else:
            mesh = _roof_mesh(meta, base, float(m(meta, "thickness")), cuts, 0.0, holes)
        _set_mesh(project, oid, mesh)
        for hole in holes:                                                         # each roof window follows the roof it is in
            regenerate_roof_window(project, hole["id"])
        # Ridge members and edge trims are independently editable SGEO solids;
        # their placement is derived from the host roof every time it changes.
        for dependent in element_ids(project):
            if m(meta_of(project, dependent), "roof_host") == oid:
                regenerate_roof_accessory(project, dependent)
    except G.GeometryError as exc:
        raise BadRequest(str(exc)) from exc


def add_roof(project: Any, p: Mapping[str, Any], to_m: float) -> str:
    level = project.level(text(p.get("level"), "level", 80))
    kind = _choice(p.get("roof", "flat"), tuple(ROOF_TYPES), "roof")
    boundary = _boundary(p.get("points"), to_m, "roof")
    thickness = number(p.get("thickness", 200), "thickness", 10, 5000) / 1000.0
    pitch = number(p.get("pitch", 30), "pitch", 1, 80)
    material = _choice(p.get("material", default_material(project, "roof")), MATERIALS, "material")
    if kind != "flat":
        _rectangle(boundary)
    ridge_offset = number(p.get("ridge_offset", 0.0), "ridge offset (mm)", -1e6, 1e6) / 1000.0 if kind == "gable" else 0.0
    if kind == "gable" and abs(ridge_offset) >= _rectangle(boundary)[4] / 2 - 0.05:
        raise BadRequest("The ridge must remain at least 50 mm inside both eaves")
    oid = project.model.add_box(width=1.0, depth=1.0, height=1.0, name=text(p.get("name") or ROOF_TYPES[kind], "name", 80))
    _attach(project, oid, {"category": "roof", "type": ROOF_TYPES[kind], "roof": kind, "level": level["id"], "boundary": boundary, "thickness": thickness,
                           "pitch": pitch, "offset": 0.0, "ridge_offset": ridge_offset, "material": material})
    regenerate_roof(project, oid)
    return oid


# ------------------------------------------------------------------------------------------------------------------------- beams
def regenerate_beam(project: Any, oid: str) -> None:
    meta = project.model.get(oid)["metadata"]
    start, end = tuple(m(meta, "start")), tuple(m(meta, "end"))
    length = math.dist(start, end)
    if length < 1e-6:
        raise BadRequest("A beam needs two different end points")
    top = level_elevation(project, m(meta, "level")) + float(m(meta, "top"))
    family = str(m(meta, "profile", "rect"))
    if family != "rect":
        from . import profiles as PR
        rs = PR.rolled(PR.rings(family, m(meta, "dims")), float(m(meta, "roll", 0.0)))
        width, depth = PR.bounds(rs)
        verts, faces = PR.prism(rs, length * 1000.0)                                      # (s across, z up, t along) in mm
        ux, uy = (end[0] - start[0]) / length, (end[1] - start[1]) / length
        mapped = [[start[0] + ux * t / 1000.0 - uy * s_ / 1000.0, start[1] + uy * t / 1000.0 + ux * s_ / 1000.0, top + z / 1000.0] for s_, z, t in verts]
        _attach(project, oid, {"width": width / 1000.0, "depth": depth / 1000.0})         # the bounding box of the section as placed
        _set_mesh(project, oid, _positive_volume((mapped, faces)))
        return
    width, depth = float(m(meta, "width")), float(m(meta, "depth"))
    if width <= 0 or depth <= 0:
        raise BadRequest("Beam width and depth must be positive")
    project.model.set_geometry(oid, {"kind": "box", "center": [0.0, 0.0, 0.0], "size": [length, width, depth]})
    project.model.set_transform(oid, _rot(math.atan2(end[1] - start[1], end[0] - start[0]), (start[0] + end[0]) / 2, (start[1] + end[1]) / 2, top - depth / 2))


def beam_section(meta: Mapping[str, Any]) -> dict[str, Any]:
    """A beam's profile as stored: ``family`` ('rect' or a profile family), the ``size`` designation, ``dims`` (mm) and ``roll`` (degrees)."""
    family = str(m(meta, "profile", "rect"))
    if family == "rect":
        return {"family": "rect", "size": "Rectangular", "dims": {}, "roll": 0.0}
    return {"family": family, "size": str(m(meta, "size", "custom")), "dims": dict(m(meta, "dims") or {}), "roll": float(m(meta, "roll", 0.0))}


def add_beam(project: Any, p: Mapping[str, Any], to_m: float) -> str:
    level = project.level(text(p.get("level"), "level", 80))
    pts = []
    for key in ("start", "end"):
        q = p.get(key)
        if not isinstance(q, (list, tuple)) or len(q) != 2:
            raise BadRequest(f"{key} must be a point [x, y]")
        pts.append([float(number(q[0], key, -1e9, 1e9)) * to_m, float(number(q[1], key, -1e9, 1e9)) * to_m])
    family = p.get("profile", "rect")
    values: dict[str, Any] = {"category": "structural", "type": "Beam", "level": level["id"], "start": pts[0], "end": pts[1], "top": number(p.get("top", 3.0), "top", 0.1, 500)}
    if family == "rect":
        material = _choice(p.get("material", default_material(project, "beam")), BEAM_MATERIALS, "material")
        values.update(width=number(p.get("width", 200), "width", 10, 5000) / 1000.0, depth=number(p.get("depth", 400), "depth", 10, 5000) / 1000.0, material=material, profile="rect")
    else:
        from . import profiles as PR
        PR.check_family(family)
        material = _choice(p.get("material", default_material(project, "beam")), BEAM_MATERIALS, "material")
        if material != "Steel":
            raise BadRequest("Rolled and tube profiles are steel: choose the Steel material, or a rectangular beam")
        size = str(p.get("size") or PR.default_size(family))
        dims = PR.dims_of(family, size, p.get("dims") if isinstance(p.get("dims"), Mapping) else None)
        values.update(profile=family, size=size, dims=dims, roll=number(p.get("roll", 0.0), "roll", -360, 360), material=material, width=0.1, depth=0.1)
    oid = project.model.add_box(width=1.0, depth=1.0, height=1.0, name=text(p.get("name") or "Beam", "name", 80))
    _attach(project, oid, values)
    try:
        regenerate_beam(project, oid)
    except BadRequest:
        project.model.remove(oid)
        raise
    return oid


# ------------------------------------------ roof-hosted members (independent SGEO objects with stable host references)
ROOF_ACCESSORIES = {"ridge_beam": "Ridge Beam", "ridge_strap": "Ridge Strap", "roof_edge": "Roof Edge", "drip_edge": "Drip Edge"}


def _ridge_for_accessory(meta: Mapping[str, Any]) -> tuple[tuple[float, float], tuple[float, float]]:
    ridge = roof_ridge(meta)
    if ridge:
        return ridge
    if m(meta, "roof") == "hip":
        centre, along, _, length, width = _rectangle([list(p) for p in m(meta, "boundary")])
        half = (length - width) / 2
        if half > 0.025:
            return ((centre[0] - along[0] * half, centre[1] - along[1] * half),
                    (centre[0] + along[0] * half, centre[1] + along[1] * half))
    raise BadRequest("Only a roof with a real ridge can host a ridge beam or strap")


def edge_section_frame(project: Any, roof: Mapping[str, Any], edge: int) -> dict[str, Any]:
    """The cross-section of a roof's end along one outline edge, in that edge's section plane: ``q`` horizontal and outward, ``z`` up, both from the
    roof's outermost top corner (where the edge member's stations lie). It gives the roof-end cut as the vector ``du`` from that top corner down to the
    underside corner (plumb ``(0, -t)`` unless an end connection cuts the eave square or horizontal), the unit vector ``dcut`` up the cut face, the
    unit normal ``ncut`` out of the roof's material, the slope ``g`` (dz/dq) of the top surface across the edge, and the core's depth below the top.
    Everything an edge member's section is laid out from comes from here, so a fascia and a drip edge always sit on the actual cut."""
    thickness = float(m(roof, "thickness"))
    cursor, core_ranges = 0.0, []
    for layer in m(roof, "layers") or []:
        t = float(layer["thickness"])
        if layer.get("role") == "core":
            core_ranges.append((cursor, cursor + t))
        cursor += t
    core_depth = (core_ranges[0][0] + core_ranges[-1][1]) / 2 if core_ranges else thickness / 2
    du = (0.0, -thickness)
    cut = roof_end_cuts(project, roof).get(edge) if m(roof, "roof_ends") else None
    if cut is not None:
        du = (cut["under"][0] - cut["top"][0], cut["under"][1] - cut["top"][1])
    boundary = effective_boundary(project, roof)
    a, b = boundary[edge], boundary[(edge + 1) % len(boundary)]
    length = math.dist(a, b)
    sigma = 1.0 if G.signed_area(boundary) > 0 else -1.0
    n = (sigma * (b[1] - a[1]) / length, -sigma * (b[0] - a[0]) / length)
    facets = roof_facets(project, roof)
    mid = ((a[0] + b[0]) / 2 - n[0] * 1e-3, (a[1] + b[1]) / 2 - n[1] * 1e-3)

    def dist2(poly: list[tuple[float, float]]) -> float:
        best = math.inf
        for p, q in zip(poly, poly[1:] + poly[:1]):
            vx, vy = q[0] - p[0], q[1] - p[1]
            t = max(0.0, min(1.0, ((mid[0] - p[0]) * vx + (mid[1] - p[1]) * vy) / max(1e-16, vx * vx + vy * vy)))
            best = min(best, (mid[0] - p[0] - t * vx) ** 2 + (mid[1] - p[1] - t * vy) ** 2)
        return best
    plane = min(facets, key=lambda item: dist2(item[0]))[1]
    g = plane[0] * n[0] + plane[1] * n[1]
    length_du = math.hypot(*du)
    dcut = (-du[0] / length_du, -du[1] / length_du)
    inner_q = min(du[0], 0.0) - 0.05                                                  # a point in the slab, just inside the cut, on its mid-plane
    inner = (inner_q, g * inner_q - thickness / 2)
    face_mid = (du[0] / 2, du[1] / 2)
    ncut = (dcut[1], -dcut[0])
    if ncut[0] * (inner[0] - face_mid[0]) + ncut[1] * (inner[1] - face_mid[1]) > 0:
        ncut = (-ncut[0], -ncut[1])
    return {"du": du, "dcut": dcut, "ncut": ncut, "g": g, "thickness": thickness, "core_depth": core_depth, "cut": cut is not None,
            "kind": cut["cfg"]["cut"] if cut is not None else "plumb"}


def fascia_section(project: Any, roof: Mapping[str, Any], edge: int, width: float, depth: float, vertical_offset: float, lateral_offset: float) -> list[tuple[float, float]]:
    """A roof edge member's section in its edge's section plane (see ``edge_section_frame``): a ``width`` × ``depth`` rectangle whose inner face lies on
    the roof-end cut, parallel to it whatever the cut (plumb, square to the slope or horizontal), centred on the roof's core along the cut, moved
    ``vertical_offset`` along the cut and ``lateral_offset`` out from it. Corners in order: inner upper, outer upper, outer lower, inner lower."""
    fr = edge_section_frame(project, roof, edge)
    f = fr["core_depth"] / fr["thickness"] if fr["thickness"] > 0 else 0.5
    dc, nc = fr["dcut"], fr["ncut"]
    anchor = (fr["du"][0] * f + dc[0] * vertical_offset, fr["du"][1] * f + dc[1] * vertical_offset)
    out = []
    for w, c in ((0.0, 0.5), (1.0, 0.5), (1.0, -0.5), (0.0, -0.5)):
        across = lateral_offset + w * width
        out.append((anchor[0] + dc[0] * c * depth + nc[0] * across, anchor[1] + dc[1] * c * depth + nc[1] * across))
    return out


DRIP_DEFAULTS = {"flange": 0.075, "face": 0.05, "kick": 0.015, "kick_angle": 30.0, "thickness": 0.001, "vertical_offset": 0.0, "lateral_offset": 0.0}
DRIP_MATERIALS = ("Aluminium", "Steel", "Zinc", "Copper")


def drip_section(project: Any, roof: Mapping[str, Any], edge: int, meta: Mapping[str, Any]) -> list[tuple[float, float]]:
    """A drip edge's section in its edge's section plane: a sheet of ``thickness`` lying on the roof's top face for ``flange`` inward from the edge,
    turned down over the roof end (outside the edge member, when the edge has one) for ``face`` parallel to the roof-end cut, and kicked out by ``kick``
    at ``kick_angle`` from the face to throw the water clear. It is laid on the roof's top surface: when that surface rises or tilts, it follows."""
    fr = edge_section_frame(project, roof, edge)
    p = {k: float(m(meta, k, v)) for k, v in DRIP_DEFAULTS.items()}
    if not (0.01 <= p["flange"] <= 1.0 and 0.005 <= p["face"] <= 1.0 and 0.0 <= p["kick"] <= 0.2 and 0.0 <= p["kick_angle"] <= 80.0 and 0.0003 <= p["thickness"] <= 0.005):
        raise BadRequest("A drip edge needs a flange of 10-1000 mm, a face of 5-1000 mm, a kick of 0-200 mm at 0-80° and a sheet of 0.3-5 mm")
    standoff = p["lateral_offset"]
    roof_id = m(meta, "roof_host")
    for oid in element_ids(project):                                                 # an edge member on the same edge: the drip edge wraps it
        om = meta_of(project, oid)
        if m(om, "roof_host") == roof_id and m(om, "accessory_kind") == "roof_edge" and int(m(om, "edge", -1)) == edge:
            standoff += float(m(om, "lateral_offset", 0.0)) + float(m(om, "width"))
            break
    dc, nc, g = fr["dcut"], fr["ncut"], fr["g"]
    lift = p["vertical_offset"]
    # the top surface (z = g·q + lift) and the face line (the cut moved out by the standoff) meet at the drip edge's outer top corner
    fq, fz = nc[0] * standoff, nc[1] * standoff                                       # a point of the face line
    den = dc[1] - g * dc[0]
    if abs(den) < 1e-9:
        raise BadRequest("The roof end runs along the roof's top surface here: a drip edge cannot turn down over it")
    k = (g * fq + lift - fz) / den
    corner = (fq + dc[0] * k, fz + dc[1] * k)
    up = (-1.0, -g)                                                                   # one step in along the top surface
    norm = math.hypot(*up)
    inward = (up[0] / norm, up[1] / norm)                                             # up the top surface, into the roof
    p0 = (corner[0] + inward[0] * p["flange"], corner[1] + inward[1] * p["flange"])
    p2 = (corner[0] - dc[0] * p["face"], corner[1] - dc[1] * p["face"])
    ka = math.radians(p["kick_angle"])
    kick_dir = (-dc[0] * math.cos(ka) + nc[0] * math.sin(ka), -dc[1] * math.cos(ka) + nc[1] * math.sin(ka))
    line = [p0, corner, p2] + ([(p2[0] + kick_dir[0] * p["kick"], p2[1] + kick_dir[1] * p["kick"])] if p["kick"] > 1e-6 else [])
    try:
        outer = G.offset_chain(line, False, p["thickness"])
        side = outer[0][1] - p0[1] - g * (outer[0][0] - p0[0])
        if side < 0:                                                                  # the sheet thickens away from the roof, never into it
            outer = G.offset_chain(line, False, -p["thickness"])
    except G.GeometryError as exc:
        raise BadRequest(f"The drip edge's section cannot be made: {exc}") from exc
    return line + outer[::-1]


def _roof_edge_mesh(project: Any, roof: Mapping[str, Any], edge: int, width: float, depth: float, vertical_offset: float, lateral_offset: float,
                    section: list[tuple[float, float]] | None = None) -> G.Mesh:
    """One continuous watertight edge solid along a roof outline edge, with mitred *roof* corners and facet breaks.

    The section (``fascia_section`` unless one is given) is laid out in the edge's section plane, so it stands parallel to the roof-end cut: upright for
    a plumb end or an uncut outline, tilted square to the slope for a square cut, flat under a horizontal cut. Each station of the sweep lies on the
    roof's top surface at the edge (the gable's ridge crossing is a station of its own), and at the two ends the section is carried onto the vertical
    plane that bisects the outline corner, so neighbouring edge members meet on a shared plane without overlapping. Boundary corner mitres are
    computed from the neighbouring roof edges even when only one edge member has been installed.
    """
    boundary = effective_boundary(project, roof)                                      # an eave with an end connection is where it is cut, not where the outline was drawn
    a, b = boundary[edge], boundary[(edge + 1) % len(boundary)]
    dx, dy = b[0] - a[0], b[1] - a[1]
    length = math.hypot(dx, dy)
    if length < 1e-7:
        raise BadRequest("A roof boundary edge is too short")
    sigma = 1.0 if G.signed_area(boundary) > 0 else -1.0

    def outward(i: int) -> tuple[float, float, float]:
        start, stop = boundary[i % len(boundary)], boundary[(i + 1) % len(boundary)]
        vx, vy = stop[0] - start[0], stop[1] - start[1]
        norm = math.hypot(vx, vy)
        if norm < 1e-7:
            raise BadRequest("The roof outline contains a zero-length edge")
        return sigma * vy / norm, -sigma * vx / norm, 0.0

    facets = roof_facets(project, roof)
    thickness = float(m(roof, "thickness"))
    ridge = roof_ridge(roof)
    sec = section if section is not None else fascia_section(project, roof, edge, width, depth, vertical_offset, lateral_offset)

    def facet_distance_sq(poly: list[tuple[float, float]], x: float, y: float) -> float:
        return min((lambda dx, dy: dx * dx + dy * dy)(x - (p[0] + t * vx), y - (p[1] + t * vy))
                   for p, q in zip(poly, poly[1:] + poly[:1])
                   for vx, vy in [(q[0] - p[0], q[1] - p[1])]
                   for t in [max(0.0, min(1.0, ((x - p[0]) * vx + (y - p[1]) * vy) / max(1e-16, vx * vx + vy * vy)))])

    def roof_point(x: float, y: float) -> tuple[float, float, float]:
        # Use the roof facet actually incident on this *boundary edge*: extrapolated planes from a non-incident facet may be far below it.
        _, plane = min(facets, key=lambda item: facet_distance_sq(item[0], x, y))
        return x, y, plane[0] * x + plane[1] * y + plane[2] + thickness

    def edge_points(i: int) -> list[tuple[float, float, float]]:
        p, q = boundary[i % len(boundary)], boundary[(i + 1) % len(boundary)]
        ts = [0.0, 1.0]
        if ridge:
            line = G.intersect_lines(p, G.sub(q, p), ridge[0], G.sub(ridge[1], ridge[0]))
            if line and 1e-7 < line[0] < 1 - 1e-7 and -1e-7 <= line[1] <= 1 + 1e-7:
                ts.insert(1, line[0])
        return [roof_point(p[0] + (q[0] - p[0]) * t, p[1] + (q[1] - p[1]) * t) for t in ts]

    stations = edge_points(edge)
    normals = [outward(edge - 1), *([outward(edge)] * max(0, len(stations) - 2)), outward(edge + 1)]
    this_normal = outward(edge)

    def mitre(u: tuple[float, float, float], v: tuple[float, float, float]) -> tuple[float, float, float]:
        """The offset-line intersection: a point q out from both incident edges lies q times this vector out from their shared corner."""
        d = 1 + sum(u[i] * v[i] for i in range(3))
        if d < 0.05:
            raise BadRequest("This roof corner is too sharp to mitre with an edge profile")
        return tuple((u[i] + v[i]) / d for i in range(3))  # type: ignore[return-value]

    verts: list[list[float]] = []
    m_ = len(sec)
    for i, centre in enumerate(stations):
        prev_normal = normals[i] if i == 0 else this_normal
        next_normal = normals[i] if i == len(stations) - 1 else this_normal
        horizontal = mitre(prev_normal, next_normal)
        for q, z in sec:
            verts.append([centre[0] + horizontal[0] * q, centre[1] + horizontal[1] * q, centre[2] + z])
    sides: list[list[int]] = []
    for i in range(len(stations) - 1):
        first, second = m_ * i, m_ * (i + 1)
        for j in range(m_):
            k = (j + 1) % m_
            sides += [[first + j, first + k, second + k], [first + j, second + k, second + j]]
    last = m_ * (len(stations) - 1)
    caps = [[[t[0], t[2], t[1]], [last + t[0], last + t[1], last + t[2]]] for t in G.triangulate(sec)]
    faces = sides + [f for pair in caps for f in pair]
    if not G.is_closed((verts, faces)):                                                 # the caps' winding follows the section's: turn them to match the sides
        faces = sides + [f for c0, c1 in caps for f in ([c0[0], c0[2], c0[1]], [c1[0], c1[2], c1[1]])]
    return _positive_volume((verts, faces))


def regenerate_roof_accessory(project: Any, oid: str) -> None:
    meta = meta_of(project, oid)
    roof_id = str(m(meta, "roof_host", ""))
    if not alive(project, roof_id) or category(project, roof_id) != "roof":
        raise BadRequest("The roof accessory has lost its host roof")
    roof = meta_of(project, roof_id)
    kind = m(meta, "accessory_kind")
    if kind in ("roof_edge", "drip_edge"):
        edge = int(m(meta, "edge"))
        boundary = m(roof, "boundary")
        if edge < 0 or edge >= len(boundary):
            raise BadRequest("The roof edge reference is no longer valid")
        if kind == "drip_edge":
            _set_mesh(project, oid, _roof_edge_mesh(project, roof, edge, 0.0, 0.0, 0.0, 0.0, section=drip_section(project, roof, edge, meta)))
        else:
            _set_mesh(project, oid, _roof_edge_mesh(project, roof, edge, float(m(meta, "width")), float(m(meta, "depth")), float(m(meta, "vertical_offset", 0.0)),
                                                    float(m(meta, "lateral_offset", 0.0))))
        placed = effective_boundary(project, roof)                                    # where the eave really ends: the member's plan line must lie on its roof end, as its solid does
        start, end = placed[edge], placed[(edge + 1) % len(placed)]
        vx, vy = end[0] - start[0], end[1] - start[1]
        at = float(m(meta, "lateral_offset", 0.0)) / math.hypot(vx, vy)
        moved = ((start[0] + vy * at, start[1] - vx * at), (end[0] + vy * at, end[1] - vx * at))
        _attach(project, oid, {"level": m(roof, "level"), "start": list(moved[0]), "end": list(moved[1]),
                               "top": float(m(roof, "offset", 0.0)) + roof_rise(roof)})
        return
    a, b = _ridge_for_accessory(roof)
    lateral = float(m(meta, "lateral_offset", 0.0))
    if kind == "ridge_strap":
        _, along, across, _, _ = _rectangle([list(p) for p in m(roof, "boundary")])
        centre = ((a[0] + b[0]) / 2 + along[0] * lateral, (a[1] + b[1]) / 2 + along[1] * lateral)
        span = float(m(meta, "span", 0.8))
        a, b = ((centre[0] - across[0] * span / 2, centre[1] - across[1] * span / 2),
                (centre[0] + across[0] * span / 2, centre[1] + across[1] * span / 2))
    else:
        _, _, across, _, _ = _rectangle([list(p) for p in m(roof, "boundary")])
        a, b = ((a[0] + across[0] * lateral, a[1] + across[1] * lateral),
                (b[0] + across[0] * lateral, b[1] + across[1] * lateral))
    top = float(m(roof, "offset", 0.0)) + roof_rise(roof) - float(m(roof, "thickness")) + float(m(meta, "vertical_offset", 0.0))
    if kind == "ridge_strap":
        top -= float(m(meta, "span", 0.8)) / 2 * math.tan(math.radians(float(m(roof, "pitch"))))
    if top < 0.1:
        raise BadRequest("The roof accessory cannot fit below the roof at this level")
    _attach(project, oid, {"start": list(a), "end": list(b), "top": top, "level": m(roof, "level")})
    regenerate_beam(project, oid)


def add_roof_accessory(project: Any, p: Mapping[str, Any]) -> list[str]:
    """Ridge beams and straps, roof-edge members and drip edges on ``roof``. Along an edge, ``edge`` is 1, 2, ... or all; ``member`` (a roof-edge member
    or drip edge) stands for its roof and its edge, so an accessory can be added from the edge it goes on."""
    if p.get("member"):
        member = text(p.get("member"), "member", 80)
        mm = meta_of(project, member) if alive(project, member) else {}
        if not m(mm, "roof_host") or int(m(mm, "edge", -1)) < 0:
            raise BadRequest("Right-click a roof edge member or drip edge, or the roof itself")
        p = {**p, "roof": m(mm, "roof_host"), "edge": str(int(m(mm, "edge")) + 1)}
    roof_id = text(p.get("roof"), "roof", 80)
    if not alive(project, roof_id) or category(project, roof_id) != "roof":
        raise BadRequest("Select a roof to add a ridge or edge component")
    kind = _choice(p.get("kind"), tuple(ROOF_ACCESSORIES), "roof accessory")
    roof = meta_of(project, roof_id)
    along_edge = kind in ("roof_edge", "drip_edge")
    if not along_edge:
        _ridge_for_accessory(roof)
    boundary = m(roof, "boundary")
    if along_edge:
        requested = str(p.get("edge", "all"))
        if requested != "all" and (not requested.isdigit() or not 1 <= int(requested) <= len(boundary)):
            raise BadRequest(f"Choose roof edge 1 through {len(boundary)}, or all")
        edges = list(range(len(boundary))) if requested == "all" else [int(requested) - 1]
    else:
        edges = [-1]
    existing = {(m(meta_of(project, oid), "accessory_kind"), m(meta_of(project, oid), "edge")): oid for oid in element_ids(project)
                if m(meta_of(project, oid), "roof_host") == roof_id}
    created: list[str] = []
    for edge in edges:
        if (kind, edge) in existing:
            continue
        name = ROOF_ACCESSORIES[kind] + (f" {edge + 1}" if edge >= 0 else "")
        if kind == "drip_edge":                                                         # a sheet-metal flashing on the roof's top face, not a member
            values = {"category": "flashing", "type": ROOF_ACCESSORIES[kind], "level": m(roof, "level"), "roof_host": roof_id, "accessory_kind": kind, "edge": edge,
                      "material": _choice(p.get("material", "Aluminium"), DRIP_MATERIALS, "material")}
            for key, default in DRIP_DEFAULTS.items():
                if p.get(key) is not None:
                    values[key] = number(p[key], key.replace("_", " "), -5000, 5000) if key == "kick_angle" else number(p[key], key.replace("_", " "), -5000, 5000) / 1000.0
                else:
                    values[key] = default
        else:
            width = number(p.get("width", 60 if kind == "roof_edge" else 200 if kind == "ridge_beam" else 50), "width", 10, 1000) / 1000.0
            depth = number(p.get("depth", 180 if kind == "roof_edge" else 300 if kind == "ridge_beam" else 12), "depth", 10, 1000) / 1000.0
            material = _choice(p.get("material", "Timber" if kind != "ridge_strap" else "Steel"), BEAM_MATERIALS, "material")
            values = {"category": "structural", "type": ROOF_ACCESSORIES[kind], "profile": "rect", "level": m(roof, "level"),
                      "roof_host": roof_id, "accessory_kind": kind, "edge": edge, "width": width, "depth": depth, "material": material,
                      "span": number(p.get("span", 800), "span", 200, 3000) / 1000.0,
                      "vertical_offset": number(p.get("vertical_offset", 0), "vertical offset", -5000, 5000) / 1000.0,
                      "lateral_offset": number(p.get("lateral_offset", 0), "lateral offset", -5000, 5000) / 1000.0}
        oid = project.model.add_box(width=1.0, depth=1.0, height=1.0, name=name)
        _attach(project, oid, values)
        try:
            regenerate_roof_accessory(project, oid)
        except BadRequest:
            project.model.remove(oid)
            raise
        created.append(oid)
    if not created:
        raise BadRequest("This roof already has the selected accessory; select its existing element to edit it")
    if kind == "roof_edge":
        from . import gutters as GU
        GU.follow(project, roof_id)                     # new trim displaces any existing gutter runs without overwriting their requested gap
        for oid in element_ids(project):                # and a drip edge on the same edge moves out over it
            om = meta_of(project, oid)
            if m(om, "roof_host") == roof_id and m(om, "accessory_kind") == "drip_edge":
                regenerate_roof_accessory(project, oid)
    return created


def refresh_drip_edges(project: Any, roof_id: str) -> None:
    """Rebuild the drip edges of a roof: one wraps the edge member on its edge, so it follows that member's width and offset."""
    for oid in element_ids(project):
        om = meta_of(project, oid)
        if m(om, "roof_host") == roof_id and m(om, "accessory_kind") == "drip_edge":
            regenerate_roof_accessory(project, oid)


def set_drip_edge_property(meta: Mapping[str, Any], key: str, value: Any) -> dict[str, Any]:
    """One drip-edge parameter: lengths in mm (stored in m), the kick angle in degrees, the material."""
    limits = {"flange": (10, 1000), "face": (5, 1000), "kick": (0, 200), "thickness": (0.3, 5), "vertical_offset": (-500, 500), "lateral_offset": (-500, 500)}
    if key in limits:
        return {key: number(value, key.replace("_", " ") + " (mm)", *limits[key]) / 1000.0}
    if key == "kick_angle":
        return {key: number(value, "kick angle (°)", 0, 80)}
    if key == "material":
        return {key: _choice(value, DRIP_MATERIALS, "material")}
    raise BadRequest(f"'{key}' is not an editable drip-edge property", hint="Edit its flange, face, kick, kick angle, thickness, offsets or material")


def drip_edge_properties(project: Any, oid: str, out: dict[str, Any], volume: dict[str, Any]) -> dict[str, Any]:
    meta = meta_of(project, oid)
    roof_id = m(meta, "roof_host")
    roof_name = project.model.get(roof_id)["name"] if alive(project, roof_id) else "(missing roof)"
    mm = lambda k: round(float(m(meta, k, DRIP_DEFAULTS[k])) * 1000, 6)                         # noqa: E731
    out["top"] = [{"key": "flange", "label": "Flange on the roof", "type": "number", "unit": "mm", "value": mm("flange")},
                  {"key": "face", "label": "Face down the roof end", "type": "number", "unit": "mm", "value": mm("face")},
                  {"key": "kick", "label": "Drip kick", "type": "number", "unit": "mm", "value": mm("kick")},
                  {"key": "kick_angle", "label": "Kick angle (from the face)", "type": "number", "unit": "°", "value": float(m(meta, "kick_angle", DRIP_DEFAULTS["kick_angle"]))},
                  {"key": "thickness", "label": "Sheet thickness", "type": "number", "unit": "mm", "value": mm("thickness")},
                  {"key": "material", "label": "Material", "type": "choice", "value": m(meta, "material", "Aluminium"), "choices": _choices(DRIP_MATERIALS)}]
    fr = edge_section_frame(project, meta_of(project, roof_id), int(m(meta, "edge"))) if alive(project, roof_id) else None
    out["groups"] = [{"title": "Placement", "rows": [
        {"label": "Host roof", "type": "link", "value": roof_name, "target": {"select": {"model": roof_id}}},
        {"label": "Roof edge", "type": "readonly", "value": int(m(meta, "edge", 0)) + 1},
        {"label": "Lies on", "type": "readonly", "value": "the roof's top face" + (f", turned down parallel to its {fr['kind']} end cut" if fr else "")},
        {"key": "vertical_offset", "label": "Above the top face", "type": "number", "unit": "mm", "value": mm("vertical_offset")},
        {"key": "lateral_offset", "label": "Out from the roof end", "type": "number", "unit": "mm", "value": mm("lateral_offset")}]},
        {"title": "IFC", "rows": [{"label": "IFC entity", "type": "readonly", "value": "IfcCovering.USERDEFINED (ObjectType FLASHING)"}]},
        {"title": "Geometry", "rows": [volume]}]
    return out


def is_column(meta: Mapping[str, Any]) -> bool:
    return m(meta, "category") == "structural" and m(meta, "type") == "Column"


def regenerate_column(project: Any, oid: str) -> None:
    """A column is a vertical box centred on ``point``, from ``base`` to ``top`` (metres above its level), turned by ``rotation`` (radians)."""
    meta = project.model.get(oid)["metadata"]
    x, y = m(meta, "point")
    width, depth = float(m(meta, "width")), float(m(meta, "depth"))
    base, top = float(m(meta, "base", 0.0)), float(m(meta, "top"))
    if width <= 0 or depth <= 0:
        raise BadRequest("Column width and depth must be positive")
    if top - base < 0.01:
        raise BadRequest("A column must be at least 10 mm tall: its top has to be above its base")
    z0 = level_elevation(project, m(meta, "level")) + base
    project.model.set_geometry(oid, {"kind": "box", "center": [0.0, 0.0, 0.0], "size": [width, depth, top - base]})
    project.model.set_transform(oid, _rot(float(m(meta, "rotation", 0.0)), x, y, z0 + (top - base) / 2))


def add_column(project: Any, p: Mapping[str, Any], to_m: float) -> str:
    level = project.level(text(p.get("level"), "level", 80))
    q = p.get("point")
    if not isinstance(q, (list, tuple)) or len(q) != 2:
        raise BadRequest("point must be [x, y]")
    point = [float(number(q[0], "x", -1e9, 1e9)) * to_m, float(number(q[1], "y", -1e9, 1e9)) * to_m]
    material = _choice(p.get("material", default_material(project, "structural")), BEAM_MATERIALS, "material")
    base = number(p.get("base", 0.0), "base", -100, 500)
    top = number(p.get("top", 3.0), "top", -100, 500)
    oid = project.model.add_box(width=1.0, depth=1.0, height=1.0, name=text(p.get("name") or "Column", "name", 80))
    _attach(project, oid, {"category": "structural", "type": "Column", "level": level["id"], "point": point, "base": base, "top": top,
                           "width": number(p.get("width", 300), "width", 10, 5000) / 1000.0, "depth": number(p.get("depth", 300), "depth", 10, 5000) / 1000.0,
                           "rotation": math.radians(number(p.get("rotation", 0.0), "rotation", -360, 360)), "material": material})
    try:
        regenerate_column(project, oid)
    except BadRequest:
        project.model.remove(oid)
        raise
    return oid


def _choice(value: Any, allowed: tuple[str, ...], label: str) -> str:
    if value not in allowed:
        raise BadRequest(f"{label} must be one of {', '.join(allowed)}")
    return str(value)


# ------------------------------------------------------------------------------------------------------------------- regeneration
def regenerate(project: Any, oid: str) -> None:
    """Rebuild one element, and whatever depends on it, from its parameters."""
    meta = meta_of(project, oid)
    cat = m(meta, "category")
    if cat == "wall":
        regenerate_wall(project, oid)
    elif cat in OPENINGS:
        host = m(meta, "host")
        if host is None or not alive(project, host):
            raise BadRequest(f"This {cat} has lost its wall")
        regenerate_wall(project, host)
    elif cat == "opening_profile":
        regenerate_opening_profile(project, oid)
        opening = str(m(meta, "opening"))
        if alive(project, opening):
            regenerate_wall(project, str(m(meta_of(project, opening), "host")))
    elif cat == "floor":
        regenerate_floor(project, oid)
    elif cat == "roof":
        regenerate_roof(project, oid)
        from . import gutters as GU
        GU.follow(project, oid)                                                        # the gutters hang on the roof's eaves: they follow it
    elif cat == "roof_window":
        if not alive(project, str(m(meta, "host", ""))):
            raise BadRequest("This roof window has lost its roof")
        regenerate_roof(project, str(m(meta, "host")))                                 # the opening is in the roof: it is rebuilt with the window
    elif cat == "gutter":
        from . import gutters as GU
        GU.regenerate(project, oid)
    elif cat == "downpipe":
        from . import gutters as GU
        GU.regenerate_downpipe(project, oid)
    elif cat == "drain":
        from . import gutters as GU
        GU.regenerate_drain(project, oid)
    elif cat == "flashing":
        regenerate_roof_accessory(project, oid)
    elif cat == "structural":
        if m(meta, "roof_host"):
            regenerate_roof_accessory(project, oid)
            if m(meta, "accessory_kind") == "roof_edge":
                from . import gutters as GU
                GU.follow(project, str(m(meta, "roof_host")))
                refresh_drip_edges(project, str(m(meta, "roof_host")))
        else:
            regenerate_column(project, oid) if is_column(meta) else regenerate_beam(project, oid)
    elif cat == "stair":
        from . import stairs as SR
        SR.regenerate(project, oid)
    elif cat == "generic":
        if project.model.get(oid).get("family_id") is None:                              # generated cladding: its procedural group places it
            return
        from . import families as FM
        FM.regenerate(project, oid)
    elif cat in FORMS:
        from . import forms as FX
        FX.regenerate(project, oid)
    elif cat == "foundation":
        from . import foundations as FD
        FD.regenerate(project, oid)
    elif cat == "curtainwall":
        from . import curtainwall as CW
        CW.regenerate(project, oid)
    elif cat == "room":
        from . import rooms as R
        R.check_boundary(meta)


def alive(project: Any, oid: str) -> bool:
    """Whether the model still holds this id. The one place that asks (a missing id raises the library's own error, nothing else is caught)."""
    try:
        return isinstance(oid, str) and oid in project.model                      # a membership test, not a copy of the object
    except SpatialFormatError:
        return False


def regenerate_all(project: Any) -> None:
    """Rebuild every element. Used after an undo-free structural change and by tests; walls first so their openings are placed."""
    ids = element_ids(project)
    for oid in ids:
        if m(project.model.get(oid)["metadata"], "category") == "wall":
            regenerate_wall(project, oid)
    for oid in ids:
        if m(project.model.get(oid)["metadata"], "category") in ("floor", "roof", "structural", "flashing", "stair", "generic", "gutter", "downpipe", "drain", "foundation", "curtainwall", *FORMS):
            regenerate(project, oid)


# ----------------------------------------------------------------------------------------------------------------- edit and move
def _mm(value: Any, label: str, lo: float, hi: float) -> float:
    return number(value, label, lo, hi) / 1000.0


def _beam_profile_values(meta: Mapping[str, Any], key: str, value: Any) -> dict[str, Any]:
    """The parameters a change of profile, size, one dimension or roll sets on a beam."""
    from . import profiles as PR
    family = str(m(meta, "profile", "rect"))
    if key == "profile":
        if value == "rect":
            return {"profile": "rect"}
        fam = PR.check_family(value)
        if m(meta, "material") != "Steel":
            raise BadRequest("Rolled and tube profiles are steel: make the material Steel first")
        size = PR.default_size(fam)
        return {"profile": fam, "size": size, "dims": PR.dims_of(fam, size), "roll": float(m(meta, "roll", 0.0))}
    if family == "rect":
        raise BadRequest("A rectangular beam has a width and a depth: choose a profile first to give it a size")
    if key == "roll":
        return {"roll": number(value, "roll", -360, 360)}
    current = dict(m(meta, "dims") or {})
    if key == "size":
        size = text(value, "size", 60)
        return {"size": size, "dims": PR.dims_of(family, size, current)}
    name = key[4:]
    if name not in {k for k, _ in PR.family_dims(family)}:
        raise BadRequest(f"A {family} has no dimension '{name}'")
    current[name] = number(value, name, 0.1, 3000)
    return {"size": PR.CUSTOM, "dims": PR.validate(family, current)}


def set_property(project: Any, oid: str, key: str, value: Any, *, from_formula: bool = False) -> None:
    """Change one parameter, then rebuild. Raises ``BadRequest`` (and the caller rolls everything back) if the result does not fit."""
    meta = meta_of(project, oid)
    cat = m(meta, "category")
    values: dict[str, Any] = {}
    if cat in ("reference_line", "reference_arc", "reference_polyline") and key == "pinned":
        _attach(project, oid, {"pinned": _choice(value, ("pinned", "free"), "position") == "pinned"})
        return
    if not from_formula and isinstance(value, str):
        from . import parametric_properties as PP
        # Choice/text edits must not build a full Properties view merely to
        # discover that they are not formulas. Transitional assembly geometry
        # (e.g. a door being moved under a roof) may be invalid until the next
        # edit and its Properties preview is deliberately unavailable then.
        candidate = value.strip()
        if candidate.startswith("=") or (PP._UNIT_LITERAL.fullmatch(candidate) and key in ("height", "width", "length", "thickness", "pitch", "slope", "offset", "radius", "diameter", "spacing")):
            if key in PP._rows(project, oid):
                PP.set_formula(project, oid, key, value)
                return
    if not from_formula:
        from . import parametric_properties as PP
        PP.remove_formula(project, oid, key)
    if key.startswith(("lock:", "lock_offset:")):
        from . import wall_locks as WL
        WL.set_property(project, oid, key, value)
        return
    if key.startswith("profile:"):
        from . import profile_params as PR
        PR.set_value(project, oid, key, value)
        return
    if key.startswith("material_rule:"):
        from . import parametric_properties as PP
        PP.set_material_rule(project, oid, key.split(":", 1)[1], value)
        return
    if key.startswith(("material_layer:", "material_def:")):
        from . import parametric_properties as PP
        PP.set_scoped_material_rule(project, oid, key, value)
        return
    if key.startswith("corner_join:"):
        if cat != "wall":
            raise BadRequest("Corner join controls apply only to walls")
        _, other, endpoint = (key.split(":", 2) + [""])[:3]
        set_wall_corner_mode(project, oid, other, endpoint, value)
        return
    if key == "description":
        _attach(project, oid, {"description": text(value, "description", 2000, empty=True, multiline=True)})
        return
    if key == "base_offset" and cat in ("wall", "curtainwall") and isinstance(m(meta, "base_to"), Mapping):
        from . import attachments as AT                                            # standing on a floor: the offset is measured from the floor's top
        base_to = dict(m(meta, "base_to"))
        base_to["offset"] = number(value, "base offset", -100000, 100000) / 1000.0
        _attach(project, oid, {"base_to": base_to})
        AT.refresh_base(project, oid)
        AT.refresh(project, oid)
        regenerate(project, oid)
        return
    if key == "base_host" and cat in ("wall", "curtainwall"):
        from . import attachments as AT
        if value in (None, "", "none", "level"):
            AT.detach_base(project, [oid])
        else:
            AT.attach_base(project, [oid], None if value == "auto" else text(value, "floor", 80), 0)
        return
    if key == "color":
        if not m(meta, "material"):
            raise BadRequest("This element has no assignable material appearance")
        _attach(project, oid, {"color": color(value)})
        return
    if key == "material_color":
        material = m(meta, "material")
        if not material:
            raise BadRequest("This element has no assignable material appearance")
        chosen = color(value)
        palette = project.manifest.setdefault("material_colors", {})
        if chosen is None:
            palette.pop(material, None)
        else:
            palette[material] = chosen
        return
    if key.startswith("end:") and cat == "roof":                                      # end:<eave edge>:<parameter> of a roof end connection
        _, edge, field = key.split(":", 2)
        if field == "type" and value == "default":
            if str(edge) in (m(meta, "roof_ends") or {}):                              # already the default: nothing to clear
                clear_roof_end(project, oid, edge)
        else:
            set_roof_end(project, oid, edge, {field: value})
        return
    if key.startswith("customdef:"):
        from . import relations as RL
        RL.update_shared_custom(project, oid, key.split(":", 1)[1], value)
        return
    if key.startswith("custom:"):
        from . import relations as RL
        if isinstance(value, Mapping) and "rename" in value:
            RL.rename_custom(project, oid, key[7:], value["rename"])
        elif isinstance(value, Mapping) and value.get("scope", "instance") != "instance":
            RL.set_shared_custom(project, oid, key[7:], value.get("value"), str(value.get("type", "text")), str(value["scope"]))
        elif isinstance(value, Mapping) and "type" in value and "value" in value:
            RL.set_custom(project, oid, key[7:], value["value"], str(value["type"]))
        else:
            types = m(meta, "custom_types") or {}
            RL.set_custom(project, oid, key[7:], value if key[7:] in types else RL.parse_custom(value))
        return
    if key.startswith("layer:"):
        from . import layers as LY
        LY.set_field(project, oid, key, value)
        return
    if key in ("thickness", "material") and cat in ("wall", "floor", "roof") and m(meta, "layers"):
        from . import layers as LY
        rows_ = LY.stack(project, oid)
        if len(rows_) > 1:
            raise BadRequest(f"This {cat} has {len(rows_)} layers: its {key} comes from them", hint="Change the thickness or material of a layer in the Layers group")
        LY.set_field(project, oid, f"layer:{rows_[0]['id']}:{key}", value)
        return
    if key.startswith(("pset:", "psett:", "qto:")):                                  # IFC property and quantity sets are metadata, not geometry
        from . import bimdata as BD
        BD.set_property(project, oid, key, value)
        return
    if SF.is_field(key):                                                         # a classification code changes no geometry
        SF.set_code(project, oid, key, value)
        return
    if CL.is_field(key):                                                         # IFC/OmniClass classification is also metadata-only
        CL.set_field(project, oid, key, value)
        return
    old_host = m(meta, "host")
    if cat == "wall":
        if key == "height":
            from . import attachments as AT
            if AT.is_attached(project, oid):
                raise BadRequest("This wall's height follows what it is attached to", hint="Detach it from the roof or level first")
            values["height"] = number(value, "height", 0.01, 500)
        elif key == "lean_angle":
            values["lean_angle"] = number(value, "lean angle", -89, 89)
            values["lean_enabled"] = True
        elif key == "lean_enabled":
            values["lean_enabled"] = value in (True, 1, "true", "1", "on")
        elif key == "lean_direction":
            direction = _choice(value, ("left", "right"), "lean direction")
            values["lean_angle"] = abs(float(m(meta, "lean_angle", 0.0))) * (1 if direction == "left" else -1)
        elif key == "thickness":
            values["thickness"] = _mm(value, "thickness", 1, 5000)
        elif key == "base_offset":
            values["base_offset"] = _mm(value, "base_offset", -100000, 100000)
        elif key in ("reference", "reference_offset"):
            moved = set_wall_reference(project, oid, value if key == "reference" else None, value if key == "reference_offset" else None)
            regenerate_wall(project, oid)
            for wid in sorted(moved):
                regenerate_wall(project, wid)
            return
        elif key == "material":
            values["material"] = _choice(value, MATERIALS, "material")
        elif key == "level":
            values["level"] = project.level(text(value, "level", 80))["id"]
        elif key == "length":
            new_len = number(value, "length", 0.001, 100000)
            s, e = m(meta, "start"), m(meta, "end")
            d = math.dist(s, e)
            values["end"] = [s[0] + (e[0] - s[0]) / d * new_len, s[1] + (e[1] - s[1]) / d * new_len]
        elif key in ("start_x", "start_y", "end_x", "end_y"):
            end = key.split("_")[0]
            pt = list(m(meta, end))
            pt[0 if key.endswith("x") else 1] = number(value, key, -1e6, 1e6) / 1000.0
            values[end] = pt
        elif key == "angle":                                                       # turn the wall about its start, keeping its length
            s, e = m(meta, "start"), m(meta, "end")
            d, a = math.dist(s, e), math.radians(number(value, "angle", -360, 360))
            values["end"] = [s[0] + d * math.cos(a), s[1] + d * math.sin(a)]
        else:
            raise BadRequest(f"'{key}' is not an editable wall property")
    elif cat == "roof_window":
        numeric = {"width": ("width", 100, 5000), "height": ("height", 100, 5000), "x": ("x", 0, 1e6), "d": ("d", 0, 1e6), "kerb": ("kerb", -500, 1000),
                   "depth": ("depth", 20, 600), "frame_width": ("frame_width", 10, 500)}
        if key in numeric:
            name, lo, hi = numeric[key]
            values[name] = number(value, key, lo, hi) / 1000.0
        elif key == "edge":
            values["edge"] = int(number(value, "edge", 0, 1000))
        else:
            raise BadRequest(f"'{key}' is not an editable roof window property")
    elif cat in OPENINGS:
        if key.startswith("panel:"):
            _, pid, field = key.split(":", 2)
            set_panel_field(project, oid, pid, field, value)
            return
        if key in ("hinge", "swing") and has_panels(meta):
            raise BadRequest("This door has panels: set the hinge and the swing side on each panel")
        if key == "width":
            values["width"] = _mm(value, "width", 100, 20000)
            if has_panels(meta):                                                  # the panels keep their proportions
                old = float(m(meta, "width"))
                values["panels"] = [{**q, "width": q["width"] * values["width"] / old} for q in door_panels(meta)]
        elif key == "height":
            values["height"] = _mm(value, "height", 100, 20000)
        elif key in ("sill", "elevation"):
            host = wall_frame(project, str(m(meta, "host")))
            sill = _mm(value, "sill", 0, 20000) if key == "sill" else _mm(value, "elevation", -20000, 20000) - float(m(host["meta"], "base_offset", 0.0))
            if sill < -1e-9:
                raise BadRequest("The opening would start below the base of its wall", hint="Raise it, or lower the wall's base offset")
            if sill + float(m(meta, "height")) > host["height"] + 1e-9:
                raise BadRequest(f"Its head would stand {(sill + float(m(meta, 'height')) - host['height']) * 1000:.0f} mm above the top of the wall",
                                 hint="Lower it, make it shorter, or raise the wall")
            values["sill"] = sill                                                  # the opening's own height and width are untouched
        elif key == "offset":
            values["offset"] = number(value, "offset", 0, 100000)
        elif key == "depth_ref":
            values["depth_ref"] = _choice(value, DEPTH_REFS, "depth reference")
        elif key == "depth_offset":                                                # the older, single offset: it moves the frame and the leaf together
            values["depth_offset"] = values["frame_depth_offset"] = values["leaf_depth_offset"] = _mm(value, "depth offset", -5000, 5000)
        elif key in ("frame_depth_offset", "leaf_depth_offset"):                   # each moves on its own, whatever the other is
            values[key] = _mm(value, key.replace("_", " "), -5000, 5000)
        elif key == "opening_angle" and cat == "door":
            values["opening_angle"] = number(value, "opening angle", MIN_OPENING_ANGLE, MAX_OPENING_ANGLE)
        elif key == "show_open" and cat == "door":
            values["show_open"] = value in (True, "open", "true", "1", 1)
        elif key == "open_to" and cat == "door":                                  # dragged open in 3D: the angle, and the leaf shown at it
            values["opening_angle"] = number(value, "opening angle", MIN_OPENING_ANGLE, MAX_OPENING_ANGLE)
            values["show_open"] = True
        elif key == "door_type" and cat == "door":
            if _choice(value, ("hinged", "sliding"), "door type") == "sliding":
                make_sliding(project, oid)
            else:
                make_hinged(project, oid)
            return
        elif key in ("sliding_leaves", "sliding_direction", "sliding_mount", "sliding_face") and cat == "door":
            cur = sliding_of(meta) or {"leaves": 1, "direction": "right", "mount": "surface", "face": 1}
            cur[key.split("_", 1)[1]] = value
            make_sliding(project, oid, cur.get("leaves", 1), cur.get("direction", "right") if cur.get("direction") != "custom" else "right", cur.get("mount", "surface"), cur.get("face", 1))
            return
        elif key == "material":
            values["material"] = _choice(value, MATERIALS, "material")
        elif key in HW.KEYS:
            values[key] = HW.validate(key, value)
            if key == "handle_asset" and values[key]:
                if not HW.asset(project, values[key]):
                    raise NotFound("That handle file is not in this project")
                values["handle_type"] = "asset"
            if key == "handle_type" and values[key] != "none" and values[key] not in (HW.DOOR_TYPES if cat == "door" else HW.WINDOW_TYPES):
                raise BadRequest(f"A {cat} cannot have a '{values[key]}' handle")
        elif key == "host":
            new_host = text(value, "host", 80)
            wall_frame(project, new_host)                                           # raises unless it is a wall
            values["host"] = new_host
        elif key == "panel_asset" and cat in ("door", "window"):
            # The row is browsed through model.set_panel_asset; here its own value is accepted back (no change), an asset already in the project is assigned, "" removes the panel
            from . import panel_assets as PA
            want = value.get("id") if isinstance(value, dict) else value
            want = want or None
            if want != (m(meta, "panel_asset") or None):
                PA.assign(project, [oid], want)
            return
        elif key in PANEL_KEYS:
            values.update(_panel_values(key, value))
        elif key == "hinge" and cat in OPENINGS:
            values["hinge"] = _choice(value, ("start", "end"), "hinge")
        elif key == "swing" and cat in OPENINGS:
            values["swing"] = 1 if _choice(value, ("left", "right"), "swing") == "left" else -1
        elif cat == "window" and (key in WINDOW_KEYS or key.startswith("sash:")):
            values.update(_window_values(project, oid, meta, key, value))
        else:
            raise BadRequest(f"'{key}' is not an editable {cat} property")
    elif cat == "opening_profile":
        if key == "face_width":
            values[key] = _mm(value, "profile face width", 5, 250)
        elif key == "section":
            section, width, depth = _opening_section(value, 0.001)
            values.update({"section": section, "section_source": None, "face_width": width, "depth": depth, "depth_mode": "fixed"})
        elif key == "clearance":
            values[key] = _mm(value, "panel clearance", 0, 100)
        elif key == "depth":
            values.update({"depth": _mm(value, "profile depth", 5, 5000), "depth_mode": "fixed"})
        elif key == "depth_mode":
            values["depth_mode"] = _choice(value, ("host", "fixed"), "depth mode")
        elif key == "material":
            values["material"] = _choice(value, MATERIALS, "material")
        else:
            raise BadRequest(f"'{key}' is not an editable opening-profile property")
    elif cat in ("floor", "roof"):
        if key == "type" and cat == "floor":
            values["type"] = _choice(value, FLOOR_TYPES, "type")
        elif key == "thickness":
            values["thickness"] = _mm(value, "thickness", 10, 5000)
        elif key == "offset":
            values["offset"] = _mm(value, "offset", -100000, 100000)
        elif key == "level":
            values["level"] = project.level(text(value, "level", 80))["id"]
        elif key == "material":
            values["material"] = _choice(value, MATERIALS, "material")
        elif key == "roof" and cat == "roof":                                    # change the roof type; a pitched one needs a rectangular outline
            kind = _choice(value, tuple(ROOF_TYPES), "roof type")
            if kind != "flat":
                _rectangle([list(q) for q in m(meta, "boundary")])
            values.update({"roof": kind, "type": ROOF_TYPES[kind], "ridge_offset": float(m(meta, "ridge_offset", 0.0)) if kind == "gable" else 0.0})
        elif key == "ridge_offset" and cat == "roof" and m(meta, "roof") == "gable":
            half_width = _rectangle([list(q) for q in m(meta, "boundary")])[4] / 2
            shift = _mm(value, "ridge offset", -100000, 100000)
            if abs(shift) >= half_width - 0.05:
                raise BadRequest("The ridge must remain at least 50 mm inside both eaves")
            values["ridge_offset"] = shift
        elif key == "pitch" and cat == "roof" and m(meta, "roof") != "flat":
            values["pitch"] = number(value, "pitch", 1, 80)
        elif key == "slope" and cat == "roof" and m(meta, "roof") != "flat":      # the same pitch, as a percentage rise over run
            values["pitch"] = math.degrees(math.atan(number(value, "slope", 0.0, 1e6) / 100.0))
            if not 1.0 - 1e-9 <= values["pitch"] <= 80.0 + 1e-9:
                raise BadRequest("A roof slope must lie between 1.75 % (1°) and 567 % (80°)")
        else:
            raise BadRequest(f"'{key}' is not an editable {cat} property")
    elif cat == "room":
        from . import rooms as R
        values.update(R.set_property(project, oid, key, value))
    elif cat == "structural" and is_column(meta):
        if key in ("width", "depth"):
            values[key] = _mm(value, key, 10, 5000)
        elif key in ("base", "top"):
            values[key] = number(value, key, -100, 500)
        elif key == "rotation":
            values["rotation"] = math.radians(number(value, "rotation", -360, 360))
        elif key in ("x", "y"):
            pt = list(m(meta, "point"))
            pt[0 if key == "x" else 1] = number(value, key, -1e6, 1e6) / 1000.0
            values["point"] = pt
        elif key == "level":
            values["level"] = project.level(text(value, "level", 80))["id"]
        elif key == "material":
            values["material"] = _choice(value, BEAM_MATERIALS, "material")
        else:
            raise BadRequest(f"'{key}' is not an editable column property")
    elif cat == "flashing":
        values.update(set_drip_edge_property(meta, key, value))
    elif cat == "structural":
        if m(meta, "roof_host") and key in ("vertical_offset", "lateral_offset"):
            values[key] = _mm(value, key.replace("_", " "), -5000, 5000)
        elif m(meta, "roof_host") and key == "span" and m(meta, "accessory_kind") == "ridge_strap":
            values[key] = _mm(value, "strap span", 200, 3000)
        elif m(meta, "roof_host") and (key in ("top", "level", "start_x", "start_y", "end_x", "end_y", "profile", "size", "roll") or key.startswith("dim:")):
            raise BadRequest("This roof accessory follows its host geometry: adjust its offsets or edit the roof")
        elif key in ("profile", "size", "roll") or key.startswith("dim:"):
            values.update(_beam_profile_values(meta, key, value))
        elif key in ("width", "depth") and m(meta, "profile", "rect") != "rect":
            raise BadRequest("A profile beam takes its width and depth from the profile: change the size or the dimensions of the profile")
        elif key == "width":
            values["width"] = _mm(value, "width", 10, 5000)
        elif key == "depth":
            values["depth"] = _mm(value, "depth", 10, 5000)
        elif key == "top":
            values["top"] = number(value, "top", 0.1, 500)
        elif key in ("start_x", "start_y", "end_x", "end_y"):
            end = key.split("_")[0]
            pt = list(m(meta, end))
            pt[0 if key.endswith("x") else 1] = number(value, key, -1e6, 1e6) / 1000.0
            values[end] = pt
        elif key == "level":
            values["level"] = project.level(text(value, "level", 80))["id"]
        elif key == "material":
            values["material"] = _choice(value, BEAM_MATERIALS, "material")
            if values["material"] != "Steel" and m(meta, "profile", "rect") != "rect":
                raise BadRequest("Rolled and tube profiles are steel: make the beam rectangular first to give it another material")
        else:
            raise BadRequest(f"'{key}' is not an editable beam property")
    elif cat in ("gutter", "downpipe"):
        from . import gutters as GU
        values.update(GU.set_gutter_property(project, oid, meta, key, value) if cat == "gutter" else GU.set_downpipe_property(project, meta, key, value))
    elif cat == "drain":
        from . import gutters as GU
        values.update(GU.set_drain_property(project, meta, key, value))
    elif cat == "stair":
        from . import stairs as SR
        values.update(SR.set_property(project, meta, key, value))
    elif cat == "generic":
        if project.model.get(oid).get("family_id") is None:
            raise BadRequest("This element is generated by a procedural group; edit the group (procedural.update) instead of the element",
                             hint="A value set here would be overwritten the next time the group regenerates")
        from . import families as FM
        if key.startswith("param:"):
            FM.set_instance_parameter(project, oid, key[6:], value)
            return
        if key == "family_type":
            FM.assign_type(project, oid, value)
            return
        values.update(FM.set_property(project, oid, meta, key, value))
    elif cat in FORMS:
        from . import forms as FX
        changed = FX.set_property(project, oid, meta, key, value)
        if changed is None:                                                         # the solid/void switch rebuilt it already
            return
        values.update(changed)
    elif cat == "foundation":
        from . import foundations as FD
        values.update(FD.set_property(project, oid, meta, key, value))
    elif cat == "curtainwall":
        from . import curtainwall as CW
        values.update(CW.set_property(project, oid, meta, key, value))
        if not values:                                                              # a member, panel or spacing edit already wrote its own parameters
            regenerate(project, oid)
            return
    elif cat == "array":
        from . import arrays as AY
        AY.set_property(project, oid, key, value)
        return
    elif cat == "reference_polyline":
        from .reference_lines import polyline
        parts = key.split("_")
        points = [list(q) for q in m(meta, "points")]
        if len(parts) != 3 or parts[0] != "vertex" or not parts[1].isdigit() or int(parts[1]) >= len(points) or parts[2] not in ("x", "y", "z"):
            raise BadRequest("Choose a reference vertex coordinate")
        points[int(parts[1])]["xyz".index(parts[2])] = number(value, key, -1e9, 1e9) * .001
        polyline(project, {"points": points}, 1, oid)
        return
    elif cat == "reference_arc":
        from .reference_lines import arc
        if key not in ("radius", "bearing", "sweep"):
            raise BadRequest("Choose radius, bearing or sweep")
        arc(project, {key: value}, .001, oid)
        return
    elif cat == "reference_line":
        from .reference_lines import set_property as set_reference_property
        set_reference_property(project, oid, key, value)
        return
    elif cat == "grid":
        from . import datums as DT
        part = {"start_x": ("start", 0), "start_y": ("start", 1), "end_x": ("end", 0), "end_y": ("end", 1)}.get(key)
        if key in ("length", "angle", "bubble"):                                     # drawing units are millimetres' worth of metres here: the panel speaks mm
            DT.edit_grid(project, oid, {key: number(value, key, 0.0, 1e9) if key == "length" else value}, 0.001 if key == "length" else 1.0)
            return
        if part is None:
            raise BadRequest(f"'{key}' is not an editable grid property")
        pt = list(m(meta, part[0]))
        pt[part[1]] = number(value, key, -1e6, 1e6) / 1000.0
        DT.set_grid(project, oid, {part[0]: pt})
        return
    else:
        raise BadRequest(f"'{key}' cannot be edited on this element")
    _attach(project, oid, values)
    if cat == "gutter":
        from . import gutters as GU
        GU.share(project, oid, values)                                              # the run's settings are the whole run's
    regenerate(project, oid)
    if key == "host" and cat in OPENINGS and old_host and old_host != values["host"] and alive(project, old_host):
        regenerate_wall(project, old_host)                                         # the wall it left is whole again


def move(project: Any, oid: str, dx: float, dy: float, dz: float) -> None:
    """Move an element by changing its parameters (metres), so the move survives regeneration."""
    meta = meta_of(project, oid)
    cat = m(meta, "category")
    if cat == "wall":
        s, e = m(meta, "start"), m(meta, "end")
        _attach(project, oid, {"start": [s[0] + dx, s[1] + dy], "end": [e[0] + dx, e[1] + dy], "base_offset": float(m(meta, "base_offset", 0.0)) + dz})
    elif cat in OPENINGS:
        host = wall_frame(project, m(meta, "host"))
        along = dx * math.cos(host["angle"]) + dy * math.sin(host["angle"])
        values = {"offset": float(m(meta, "offset")) + along}
        values["sill"] = max(0.0, float(m(meta, "sill", 0.0)) + dz)
        if abs(dz) > 1e-9 and values["sill"] + float(m(meta, "height")) > host["height"] + 1e-9:
            raise BadRequest(f"Its head would stand {(values['sill'] + float(m(meta, 'height')) - host['height']) * 1000:.0f} mm above the top of the wall")
        _attach(project, oid, values)
    elif cat == "roof_window":
        if abs(dz) > 1e-9:
            raise BadRequest("A roof window sits in the roof's surface: raise it with its kerb height, or move the roof")
        roof = meta_of(project, str(m(meta, "host")))
        sec = _edge_section(roof, int(m(meta, "edge")))
        edge_dir = G.unit(G.sub(sec["b"], sec["a"]))
        _attach(project, oid, {"x": float(m(meta, "x")) + dx * edge_dir[0] + dy * edge_dir[1],
                               "d": float(m(meta, "d")) - (dx * sec["normal"][0] + dy * sec["normal"][1]) / math.cos(math.atan(sec["tan"]))})
    elif cat in ("floor", "roof"):
        _attach(project, oid, {"boundary": [[q[0] + dx, q[1] + dy] for q in m(meta, "boundary")], "offset": float(m(meta, "offset", 0.0)) + dz})
    elif cat == "room":
        from . import rooms as R
        R.move(project, oid, dx, dy)
    elif cat == "structural" and is_column(meta):
        x, y = m(meta, "point")
        _attach(project, oid, {"point": [x + dx, y + dy], "base": float(m(meta, "base", 0.0)) + dz, "top": float(m(meta, "top")) + dz})
    elif cat == "flashing":
        raise BadRequest("A drip edge lies on its roof's top face along its edge: change its offsets, or edit the roof")
    elif cat == "structural":
        if m(meta, "roof_host"):
            kind, roof = m(meta, "accessory_kind"), meta_of(project, m(meta, "roof_host"))
            if kind == "ridge_beam":
                axis = _rectangle([list(p) for p in m(roof, "boundary")])[2]
            elif kind == "ridge_strap":
                axis = _rectangle([list(p) for p in m(roof, "boundary")])[1]
            else:
                s, e = m(meta, "start"), m(meta, "end")
                vx, vy = e[0] - s[0], e[1] - s[1]
                length = math.hypot(vx, vy)
                axis = (vy / length, -vx / length)
            lateral = dx * axis[0] + dy * axis[1]
            if math.hypot(dx - lateral * axis[0], dy - lateral * axis[1]) > 1e-5:
                raise BadRequest("Move this roof accessory laterally or vertically; its other position follows the host roof")
            _attach(project, oid, {"lateral_offset": float(m(meta, "lateral_offset", 0.0)) + lateral,
                                   "vertical_offset": float(m(meta, "vertical_offset", 0.0)) + dz})
        else:
            s, e = m(meta, "start"), m(meta, "end")
            _attach(project, oid, {"start": [s[0] + dx, s[1] + dy], "end": [e[0] + dx, e[1] + dy], "top": float(m(meta, "top")) + dz})
    elif cat == "gutter":
        raise BadRequest("A gutter hangs on its roof's eave: move the roof and the gutter goes with it")
    elif cat == "downpipe":
        from . import gutters as GU
        GU.slide_downpipe(project, oid, dx, dy)
    elif cat == "drain":
        from . import gutters as GU
        GU.move_drain(project, oid, dx, dy)
        if abs(dz) > 1e-12:
            _attach(project, oid, {"offset": float(m(meta, "offset", 0.0)) + dz})
    elif cat == "stair":
        s = m(meta, "start")
        _attach(project, oid, {"start": [s[0] + dx, s[1] + dy], "base_offset": float(m(meta, "base_offset", 0.0)) + dz, "top_offset": float(m(meta, "top_offset", 0.0)) + dz})
    elif cat == "generic":
        from .modeller import transfer as MT
        if MT.is_modeller_object(meta):
            MT.move(project, oid, dx, dy, dz)                    # a shape sent from the Modeller moves as a whole and keeps its place when sent again
            return
        if project.model.get(oid).get("family_id") is None:
            raise BadRequest("This element is generated by a procedural group and follows its wall; move the wall, or delete the group to edit the panels by hand")
        from . import families as FM
        FM.move(project, oid, meta, dx, dy, dz)
    elif cat in FORMS:
        from . import forms as FX
        FX.move(project, oid, meta, dx, dy, dz)
    elif cat == "foundation":
        from . import foundations as FD
        FD.move(project, oid, meta, dx, dy, dz)
    elif cat == "curtainwall":
        from . import curtainwall as CW
        CW.move(project, oid, meta, dx, dy, dz)
    elif cat == "reference_polyline":
        from .reference_lines import polyline
        points = [[v+d for v, d in zip(q, (dx, dy, dz))] for q in m(meta, "points")]
        polyline(project, {"points": points}, 1, oid)
        return
    elif cat == "reference_arc":
        from .reference_lines import arc
        arc(project, {"centre": [v+d for v, d in zip(m(meta, "centre"), (dx, dy, dz))]}, 1, oid)
        return
    elif cat == "reference_line":
        from .reference_lines import update
        update(project, {key: [v+d for v, d in zip(m(meta, key), (dx, dy, dz))] for key in ("start", "end")}, 1, oid)
        return
    elif cat == "grid":
        s, e = m(meta, "start"), m(meta, "end")
        _attach(project, oid, {"start": [s[0] + dx, s[1] + dy], "end": [e[0] + dx, e[1] + dy]})
        return
    elif cat == "array":
        raise BadRequest("An array has no place of its own: move its source and the array follows (or release the array first)")
    else:
        project.model.move(oid, dx, dy, dz)
        return
    regenerate(project, oid)


def stretch_wall(project: Any, oid: str, start: tuple[float, float] | None, end: tuple[float, float] | None) -> None:
    """Move one or both ends of a wall to new places (metres), as one change: its joints with the walls it meets, and the doors and windows
    it hosts, are re-derived once the ends are final. Anything that would not fit afterwards (a door left past the end) refuses the whole edit."""
    meta = meta_of(project, oid)
    if m(meta, "category") != "wall":
        raise BadRequest("Only a wall has ends to stretch")
    values: dict[str, Any] = {}
    if start is not None:
        values["start"] = [start[0], start[1]]
    if end is not None:
        values["end"] = [end[0], end[1]]
    if not values:
        raise BadRequest("Give the new start, the new end, or both")
    _attach(project, oid, values)
    regenerate_wall(project, oid)


def _turn(point: Any, angle: float, centre: tuple[float, float]) -> list[float]:
    c, s = math.cos(angle), math.sin(angle)
    dx, dy = point[0] - centre[0], point[1] - centre[1]
    return [centre[0] + dx * c - dy * s, centre[1] + dx * s + dy * c]


def rotate(project: Any, oid: str, angle: float, centre: tuple[float, float], rebuild: bool = True) -> None:
    """Turn an element about a point in plan (``angle`` in radians, counter-clockwise; ``centre`` in metres) by changing its parameters, so the
    turn survives regeneration. A door or window turns with its wall, so it is refused on its own."""
    meta = meta_of(project, oid)
    cat = m(meta, "category")
    if m(meta, "roof_host"):
        raise BadRequest("This accessory's orientation follows its roof boundary: rotate the roof or edit its offsets")
    if cat in OPENINGS:
        raise BadRequest(f"A {cat} turns with its wall: select the wall to rotate it")
    if cat == "roof_window":
        raise BadRequest("A roof window turns with its roof: select the roof to rotate it")
    if cat in ("gutter", "downpipe"):
        raise BadRequest(f"A {cat} turns with its roof: select the roof to rotate it")
    if cat == "array":
        raise BadRequest("An array has no place of its own: turn its source and the array follows (or release the array first)")
    if cat == "reference_polyline":
        from .reference_lines import polyline
        points = [[*_turn(q, angle, centre), q[2]] for q in m(meta, "points")]
        polyline(project, {"points": points}, 1, oid)
        return
    if cat == "reference_arc":
        from .reference_lines import arc
        c = m(meta, "centre")
        arc(project, {"centre": [*_turn(c, angle, centre), c[2]], "bearing": (m(meta, "bearing") + math.degrees(angle)) % 360}, 1, oid)
        return
    if cat == "reference_line":
        from .reference_lines import update
        normal = m(meta, "orientation")
        values = {key: [*_turn(m(meta, key), angle, centre), m(meta, key)[2]] for key in ("start", "end")}
        update(project, {**values, "orientation": [*_turn(normal, angle, (0, 0)), normal[2]]}, 1, oid)
        return
    if cat in ("wall", "grid") or (cat == "structural" and not is_column(meta)):
        _attach(project, oid, {"start": _turn(m(meta, "start"), angle, centre), "end": _turn(m(meta, "end"), angle, centre)})
    elif cat in ("floor", "roof", "room"):
        _attach(project, oid, {"boundary": [_turn(q, angle, centre) for q in m(meta, "boundary")]})
    elif cat == "drain":
        if m(meta, "downpipe"):
            raise BadRequest("This inlet stands under its downpipe: it turns with nothing of its own")
        if m(meta, "drain_kind") == "channel":
            _attach(project, oid, {"start": _turn(m(meta, "start"), angle, centre), "end": _turn(m(meta, "end"), angle, centre)})
        else:
            _attach(project, oid, {"point": _turn(m(meta, "point"), angle, centre), "rotation": float(m(meta, "rotation", 0.0)) + angle,
                                   "outlet_direction": float(m(meta, "outlet_direction", 0.0)) + (math.degrees(angle) if m(meta, "drain_kind") == "inlet" else 0.0)})
    elif cat == "structural":
        _attach(project, oid, {"point": _turn(m(meta, "point"), angle, centre), "rotation": float(m(meta, "rotation", 0.0)) + angle})
    elif cat == "stair":
        _attach(project, oid, {"start": _turn(m(meta, "start"), angle, centre), "angle": float(m(meta, "angle")) + angle})
    elif cat == "generic":
        if project.model.get(oid).get("family_id") is None:
            raise BadRequest("This element is generated by a procedural group and follows its wall; rotate the wall, or delete the group to edit the panels by hand")
        _attach(project, oid, {"point": _turn(m(meta, "point"), angle, centre), "rotation": float(m(meta, "rotation", 0.0)) + angle})
    elif cat in FORMS:
        from . import forms as FX
        FX.rotate(project, oid, meta, angle, centre)
    elif cat == "foundation":
        from . import foundations as FD
        FD.rotate(project, oid, meta, angle, centre)
    elif cat == "curtainwall":
        from . import curtainwall as CW
        CW.rotate(project, oid, meta, angle, centre)
    else:
        raise BadRequest(f"A {cat} cannot be rotated in plan")
    if rebuild and cat != "grid":
        regenerate(project, oid)


def rotate_many(project: Any, ids: list[str], angle: float, centre: tuple[float, float]) -> None:
    """Turn several elements together: every parameter is changed first and the elements are rebuilt after, so walls that turn together are
    joined as they end up, not as they pass through."""
    from . import gutters as GU
    chosen = set(ids)
    ids = [oid for oid in ids if not (m(meta_of(project, oid), "category") in ("gutter", "downpipe") and chosen & set(GU.hosts_of(project, oid)))]     # they turn with their roof
    for oid in ids:
        rotate(project, oid, angle, centre, rebuild=False)
    for oid in ids:
        if m(meta_of(project, oid), "category") != "grid":
            regenerate(project, oid)


def remove(project: Any, oid: str) -> None:
    """Delete an element. A wall takes its doors and windows with it; a door or window leaves its wall whole again."""
    meta = meta_of(project, oid)
    cat = m(meta, "category")
    if cat == "void" or m(meta, "void_mode"):
        from . import forms as FX
        FX.detach_boolean_void(project, oid)
    if cat == "array":
        from . import arrays as AY
        AY.remove(project, oid)
        return
    if cat == "wall":
        f = wall_frame(project, oid)
        affected = set(m(meta, "joins") or ()) | (_touching(_wall_table(project), oid, str(m(meta, "level")), f["start"], f["end"], f["thickness"])
                                                   if f["length"] > 1e-6 else set())
        for hid in hosted(project, oid):
            profile = opening_profile(project, hid)
            if profile:
                project.model.remove(profile)
            project.model.remove(hid)
        project.model.remove(oid)
        corners = project.manifest.get("wall_corners", {})
        if isinstance(corners, dict):
            # A saved corner override references both participants. Once one
            # wall is deleted, no stale preference should affect a later join.
            for key in list(corners):
                if oid in [side.split(":", 1)[0] for side in str(key).split("|")]:
                    del corners[key]
        _refresh_walls(project, affected - {oid})                                   # the walls it joined are square-ended again
        _refresh_roof_ends(project)
    elif cat == "roof_window":
        host = str(m(meta, "host", ""))
        project.model.remove(oid)
        if alive(project, host):
            regenerate_roof(project, host)                                              # the opening closes
            from . import gutters as GU
            GU.follow(project, host)
    elif cat in OPENINGS:
        host = m(meta, "host")
        profile = opening_profile(project, oid)
        if profile:
            project.model.remove(profile)
        project.model.remove(oid)
        if host and alive(project, host):
            regenerate_wall(project, host)
    elif cat == "opening_profile":
        opening = str(m(meta, "opening", ""))
        project.model.remove(oid)
        if alive(project, opening):
            host = str(m(meta_of(project, opening), "host", ""))
            if alive(project, host):
                regenerate_wall(project, host)
    else:
        from . import gutters as GU
        run = (m(meta, "roof"), GU.run_key(project, oid, meta)) if cat == "gutter" and alive(project, m(meta, "roof")) else None
        for did in GU.dependents(project, oid):                                    # a roof takes its gutters and their downpipes, a gutter its downpipes
            project.model.remove(did)
        if cat == "roof":
            for did in element_ids(project):
                if m(meta_of(project, did), "roof_host") == oid or (m(meta_of(project, did), "category") == "roof_window" and m(meta_of(project, did), "host") == oid):
                    project.model.remove(did)
        project.model.remove(oid)
        if cat == "downpipe" and m(meta, "gutter") and alive(project, m(meta, "gutter")):
            GU._build(project, str(m(meta, "gutter")))                              # its outlet hole closes again
        if m(meta, "accessory_kind") in ("roof_edge", "drip_edge") and alive(project, m(meta, "roof_host")):
            GU.follow(project, str(m(meta, "roof_host")))
            refresh_drip_edges(project, str(m(meta, "roof_host")))
        if run:
            GU.settle_after_delete(project, *run)                                   # its neighbours lose the mitre and get a stop end


# ------------------------------------------------------------------------------------------------------------------------ plan
def _rect(a: tuple[float, float], angle: float, x0: float, x1: float, half: float, f: float) -> list[list[float]]:
    """The footprint of the stretch x0..x1 along a wall that starts at ``a``, ``half`` either side of its axis, in drawing units."""
    c, s = math.cos(angle), math.sin(angle)
    nx, ny = -s * half, c * half
    p0, p1 = (a[0] + c * x0, a[1] + s * x0), (a[0] + c * x1, a[1] + s * x1)
    return [[(p0[0] + nx) * f, (p0[1] + ny) * f], [(p1[0] + nx) * f, (p1[1] + ny) * f], [(p1[0] - nx) * f, (p1[1] - ny) * f], [(p0[0] - nx) * f, (p0[1] - ny) * f]]


def _wall_piece(fr: Mapping[str, Any], x0: float, x1: float, f: float, cut_height: float = 0.0) -> list[list[float]]:
    """The wall's actual horizontal cross section at a cut height above its base."""
    (sl, sr), (el, er) = fr["ends"]
    half, length = fr["thickness"] / 2, fr["length"]
    c, s = math.cos(fr["angle"]), math.sin(fr["angle"])
    at_start, at_end = x0 <= 1e-9, x1 >= length - 1e-9
    corners = [(x0 - sl if at_start else x0, half), (x1 + el if at_end else x1, half),             # +y face: start, end
               (x1 + er if at_end else x1, -half), (x0 - sr if at_start else x0, -half)]             # -y face: end, start
    theta = math.radians(float(fr.get("lean_angle", 0.0)))
    return [[(fr["start"][0] + c * x - s * (y / math.cos(theta) + cut_height * math.tan(theta))) * f,
             (fr["start"][1] + s * x + c * (y / math.cos(theta) + cut_height * math.tan(theta))) * f] for x, y in corners]


# What a lower storey may contribute to a plan as halftone context: the physical, solid categories. Rooms, grids, openings (they follow their host wall),
# construction cutters and the rest are not geometry a plan should show from another level.
CONTEXT_CATEGORIES = ("wall", "floor", "roof", "foundation", "structural", "stair", "curtainwall", "generic", "extrusion", "sweep")


def plan_items(project: Any, level_id: str, f: float, *, cut_elevation: float | None = None, show_opening: bool = True, show_hatching: bool = True,
               top_elevation: float | None = None, bottom_elevation: float | None = None, depth_elevation: float | None = None,
               context: list[dict[str, Any]] | None = None, depth_enabled: bool = True) -> list[dict[str, Any]]:
    """What the model shows on the plan of a level, in drawing units (``f`` converts metres). Read from parameters on every call, so it
    can never disagree with the 3D model.

    The view range (``viewrange.py``) decides what is drawn: elements on the level, within the range, are drawn normally (cut where the cut plane passes
    through them, otherwise as seen beyond it); an element of any level through which the cut plane passes is cut; and an element of *another* level that
    lies in the range without being cut is not an item of this plan at all: with ``context`` given (a list), its clipped plan footprint is appended to it
    as halftone reference geometry, kept apart from the returned items so nothing that selects, snaps or edits ever sees it."""
    out: list[dict[str, Any]] = []
    walls: dict[str, dict[str, Any]] = {}
    corner_table: dict[str, _WallRow] | None = None
    level_z = level_elevation(project, level_id)
    cut_z = level_z + CUT_HEIGHT if cut_elevation is None else float(cut_elevation)
    top_z = cut_z + VR.DEFAULT_RANGE_TOP if top_elevation is None else float(top_elevation)
    bottom_z = level_z + VR.DEFAULT_RANGE_BOTTOM if bottom_elevation is None else float(bottom_elevation)
    depth_z = level_z + VR.DEFAULT_RANGE_DEPTH if depth_elevation is None else float(depth_elevation)
    rng = VR.ViewRange(level_z, 0.0, cut_z, top_z - cut_z, bottom_z - level_z, depth_z - level_z, depth_enabled=depth_enabled)       # the offsets here are from zero: cut_z is absolute
    depth_z = rng.depth_z                                                                                  # the bottom of the range when the view depth is off
    if (problem := rng.problem()):
        raise BadRequest(problem, hint="Change the view height, depth, top or bottom so that depth ≤ bottom ≤ cut plane ≤ top")
    # The single world transform map is reused for every relevant host. Model
    # elevation, not the level name, determines whether a cut intersects it.
    matrices = None

    def mesh_of(oid: str) -> tuple[list[Any], list[Any], float, float] | None:
        nonlocal matrices
        from . import documentation as DOC
        if matrices is None:
            matrices = project.model._model.world_transforms()
        verts, faces = DOC.world_mesh(project, oid, matrices)
        if not verts:
            return None
        return verts, faces, min(v[2] for v in verts), max(v[2] for v in verts)

    def add_context(oid: str, obj: Mapping[str, Any], cat: str, meta: Mapping[str, Any], verts: list[Any], faces: list[Any]) -> None:
        """Another level's geometry that lies in this plan's range without being cut: its footprint within the range, as halftone reference geometry."""
        if context is None or cat not in CONTEXT_CATEGORIES:
            return
        if cat == "generic" and obj.get("family_id") is None:                         # generated cladding is drawn with its wall
            return
        low, high = VR.extent(verts) or (0.0, 0.0)
        shape = VR.footprint(verts, faces, depth_z, top_z)
        if shape:
            context.append({"id": oid, "category": cat, "name": obj["name"], "level": m(meta, "level"), "z": [round(low, 6), round(high, 6)], **shape.payload(f)})

    def visible_geometry(oid: str, on_level: bool, obj: Mapping[str, Any] | None = None, cat: str = "", meta: Mapping[str, Any] | None = None) -> tuple[bool, list[list[list[float]]]]:
        found = mesh_of(oid)
        if found is None:
            return False, []
        verts, faces, low, high = found
        kind = rng.classify(low, high, on_level=on_level)
        if kind == VR.CONTEXT and obj is not None and meta is not None:
            add_context(oid, obj, cat, meta, verts, faces)
        if kind not in (VR.CUT, VR.PROJECTED):
            return False, []
        from . import documentation as DOC
        cuts = DOC.horizontal_cut_loops(verts, faces, cut_z) if kind == VR.CUT else []
        return True, [[[x * f, y * f] for x, y in loop] for loop in cuts]

    def projected_wall(oid: str, obj: Mapping[str, Any], meta: Mapping[str, Any], fr: Mapping[str, Any]) -> dict[str, Any] | None:
        """A wall of this level that is in the range but not cut: seen beyond the cut plane, not hatched, still the wall to select and edit."""
        found = mesh_of(oid)
        if found is None or fr["length"] < 1e-9 or rng.classify(found[2], found[3], on_level=True) == VR.HIDDEN:
            return None
        ref_a, ref_b = wall_reference_line(meta)
        return {"id": oid, "category": "wall", "name": obj["name"], "polygon": _wall_piece(fr, 0.0, fr["length"], f, 0.0), "cut": False, "overhead": found[2] >= cut_z,
                "axis": {"a": [fr["start"][0] * f, fr["start"][1] * f], "b": [fr["end"][0] * f, fr["end"][1] * f], "thickness": fr["thickness"] * f},
                "reference": {"a": [ref_a[0] * f, ref_a[1] * f], "b": [ref_b[0] * f, ref_b[1] * f], "kind": str(m(meta, "reference", "centre")), "offset": float(m(meta, "reference_offset", 0.0)) * 1000},
                "joins": list(m(meta, "joins") or ())}

    wall_cuts: dict[str, float] = {}
    auto_room_spaces: list[dict[str, Any]] | None = None
    for oid in element_ids(project):
        obj = project.model.get(oid)
        meta = obj["metadata"]
        cat = m(meta, "category")
        cut_polygons: list[list[list[float]]] = []
        if cat == "downpipe":
            from . import gutters as GU
            try:
                pipe = GU.pipe_frame(project, oid)
                cut = pipe["bottom"] - 1e-9 <= cut_z <= pipe["top"] + 1e-9
                projected = (m(meta, "level") == level_id and
                             pipe["top"] >= depth_z - 1e-9 and
                             pipe["bottom"] <= top_z + 1e-9)
                if cut or projected:
                    item = GU.pipe_plan_item(project, oid, f)
                    item["cut"] = cut
                    item["overhead"] = not cut and pipe["bottom"] > cut_z
                    out.append(item)
            except BadRequest:
                pass  # Missing gutter: model checking reports the broken association.
            continue
        if cat == "drain":
            from . import gutters as GU
            try:
                dr = GU.drain_frame(project, oid)
            except BadRequest:
                continue
            cut = dr["bottom"] - 1e-9 <= cut_z <= dr["top"] + 1e-9
            if m(meta, "level") == level_id or cut:
                item = GU.drain_plan_item(project, oid, f)
                item["cut"] = cut
                out.append(item)
            continue
        if cat in ("grid", "array") or cat in OPENINGS:
            # Grids are level-independent, openings are emitted with their
            # host wall, and an array controller has no mesh of its own.
            # Its individual geometric members are processed separately.
            continue
        if cat == "wall":
            frame = wall_frame(project, oid)
            relative_cut = cut_z - frame["base"]
            if not 0.0 <= relative_cut < frame["height"]:
                if m(meta, "level") == level_id:                                   # its own level's wall, in range but below or above the cut: seen beyond it
                    item = projected_wall(oid, obj, meta, frame)
                    if item:
                        out.append(item)
                elif context is not None and (found := mesh_of(oid)) is not None and rng.classify(found[2], found[3], on_level=False) == VR.CONTEXT:
                    add_context(oid, obj, cat, meta, found[0], found[1])         # another level's wall in the range: halftone, never an item of this plan
                continue
            wall_cuts[oid] = relative_cut
        elif cat != "room":
            # Imported/legacy metadata groups can also be non-geometric.
            # They are not drawable, but must not make a sheet digest or the
            # entire Project Browser fail. Geometry validation is separate.
            if obj.get("geometry") is None:
                continue
            visible, cut_polygons = visible_geometry(oid, m(meta, "level") == level_id, obj, cat, meta)
            if not visible:
                continue
        elif m(meta, "level") != level_id:
            continue
        if cat == "gutter":
            from . import gutters as GU
            try:
                out.append(GU.plan_item(project, oid, f))
            except BadRequest:
                pass
        elif cat == "wall":
            fr = wall_frame(project, oid)
            if fr["length"] < 1e-9:
                continue
            walls[oid] = fr
            axis = {"a": [fr["start"][0] * f, fr["start"][1] * f], "b": [fr["end"][0] * f, fr["end"][1] * f], "thickness": fr["thickness"] * f}
            ref_a, ref_b = wall_reference_line(meta)
            reference = {"a": [ref_a[0] * f, ref_a[1] * f], "b": [ref_b[0] * f, ref_b[1] * f], "kind": str(m(meta, "reference", "centre")),
                         "offset": float(m(meta, "reference_offset", 0.0)) * 1000}
            local_height = wall_cuts[oid]
            cuts = sorted(opening_span(project.model.get(h)["metadata"])[:2] for h in hosted(project, oid)
                          if opening_span(project.model.get(h)["metadata"])[2] <= local_height < opening_span(project.model.get(h)["metadata"])[3])
            cursor = 0.0
            from . import layers as LY
            layered = LY.is_layered(meta)
            if corner_table is None:
                corner_table = _wall_table(project)
            corner_joins = wall_corner_controls(project, oid, f, corner_table)
            first = True
            for x0, x1 in cuts + [(fr["length"], fr["length"])]:
                if x0 - cursor > 1e-9:
                    piece = {"id": oid, "category": "wall", "name": obj["name"], "polygon": _wall_piece(fr, cursor, x0, f, local_height), "axis": axis,
                             "reference": reference, "joins": list(m(meta, "joins") or ())}
                    if corner_joins:
                        piece["corner_joins"] = corner_joins
                    if show_hatching and not layered:
                        from . import documentation as DOC
                        piece["hatch"] = DOC.hatch_pattern(project, m(meta, "material"))
                    if layered and first:                                                                  # every layer's band, once for the whole wall
                        piece["bands"] = LY.plan_bands(project, oid, fr, [{"id": h, "x0": opening_span(project.model.get(h)["metadata"])[0], "x1": opening_span(project.model.get(h)["metadata"])[1]}
                                                                          for h in hosted(project, oid) if opening_span(project.model.get(h)["metadata"])[2] <= local_height < opening_span(project.model.get(h)["metadata"])[3]], f)
                        if show_hatching:
                            from . import documentation as DOC
                            for band in piece["bands"]:
                                band["hatch"] = DOC.hatch_pattern(project, band["material"])
                        first = False
                    out.append(piece)
                cursor = max(cursor, x1)
        elif cat == "opening_profile":
            # Frame profiles are independently modelled SGEO solids. Draw
            # their true horizontal intersection loops, not a symbolic proxy.
            if cut_polygons:
                out.append({"id": oid, "category": "opening_profile",
                            "name": obj["name"], "polygon": cut_polygons[0],
                            "cut_polygons": cut_polygons})
        elif cat == "floor":
            item = {"id": oid, "category": "floor", "name": obj["name"], "polygon": [[q[0] * f, q[1] * f] for q in (m(meta, "cut_outline") or m(meta, "boundary"))],
                    "outline": [[q[0] * f, q[1] * f] for q in m(meta, "boundary")]}
            if cut_polygons:
                item["cut_polygons"] = cut_polygons
                if show_hatching:
                    from . import documentation as DOC
                    item["hatch"] = DOC.hatch_pattern(project, m(meta, "material"))
            if m(meta, "cut"):
                item["holes"] = [[[q[0] * f, q[1] * f] for q in h] for h in m(meta, "cut")]
            out.append(item)
        elif cat == "roof":
            # Roof plans show the roof's projected footprint below the cut
            # plane, including its editable boundary. Sections retain the
            # actual pitched surfaces and material cut geometry.
            boundary = [[q[0] * f, q[1] * f] for q in m(meta, "boundary")]
            item = {"id": oid, "category": "roof", "name": obj["name"], "polygon": boundary, "outline": boundary,
                    **({"cut_polygons": cut_polygons} if cut_polygons else {})}
            ridge = roof_ridge(meta)
            if ridge:
                item["ridge"] = [[p[0] * f, p[1] * f] for p in ridge]
                item["ridge_offset"] = float(m(meta, "ridge_offset", 0.0)) * f
                item["ridge_across"] = list(_rectangle([list(q) for q in m(meta, "boundary")])[2])
            if cut_polygons and show_hatching:
                from . import documentation as DOC
                item["hatch"] = DOC.hatch_pattern(project, m(meta, "material"))
            out.append(item)
        elif cat == "roof_window":
            outline = [[q[0] * f, q[1] * f] for q in (m(meta, "plan") or ())]
            if len(outline) == 4:
                out.append({"id": oid, "category": "roof_window", "name": obj["name"], "polygon": outline, "outline": outline,
                            **({"cut_polygons": cut_polygons} if cut_polygons else {})})
        elif cat in FORMS:
            from . import forms as FX
            item = FX.plan_item(project, oid, f)
            if cut_polygons:
                item["cut_polygons"] = cut_polygons
            out.append(item)
        elif cat == "foundation":
            from . import foundations as FD
            out.append(FD.plan_item(project, oid, f))
        elif cat == "curtainwall":
            from . import curtainwall as CW
            item = CW.plan_item(project, oid, f, cut_z, show_hatching, show_opening)
            if item:
                out.append(item)
        elif cat == "structural" and is_column(meta):
            x, y = m(meta, "point")
            ang = float(m(meta, "rotation", 0.0))
            out.append({"id": oid, "category": "column", "name": obj["name"],
                        "polygon": cut_polygons[0] if cut_polygons else _column_outline((x, y), ang, float(m(meta, "width")), float(m(meta, "depth")), f),
                        **({"cut_polygons": cut_polygons} if cut_polygons else {})})
        elif cat == "structural":
            s, e = m(meta, "start"), m(meta, "end")
            ang = math.atan2(e[1] - s[1], e[0] - s[0])
            out.append({"id": oid, "category": "structural", "name": obj["name"],
                        "polygon": cut_polygons[0] if cut_polygons else _rect(tuple(s), ang, 0.0, math.dist(s, e), float(m(meta, "width")) / 2, f),
                        **({"cut_polygons": cut_polygons} if cut_polygons else {})})
        elif cat == "stair":
            from . import stairs as SR
            item = SR.plan_item(project, oid, f)
            if cut_polygons:
                item["cut_polygons"] = cut_polygons
            out.append(item)
        elif cat == "generic":
            if project.model.get(oid).get("family_id") is None:                          # generated cladding is not drawn in plan: its wall is
                if isinstance(m(meta, "modeller"), Mapping):                              # an object sent from Modeller is a mesh: seen from above, each solid piece outlined
                    seen, cuts = visible_geometry(oid, m(meta, "level") == level_id, obj, cat, meta)
                    found = mesh_of(oid) if seen else None
                    if found is not None:
                        from .modeller import transfer as MT
                        whole, parts = MT.plan_outline(found[0], found[1], f)
                        if len(whole) >= 3:
                            out.append({"id": oid, "category": "generic", "name": obj["name"], "polygon": whole, "parts": parts, "cut": bool(cuts),
                                        **({"cut_polygons": cuts} if cuts else {})})
                continue
            from . import families as FM
            item = FM.plan_item(project, oid, f)
            if cut_polygons:
                item["cut_polygons"] = cut_polygons
            out.append(item)
        elif cat == "room":
            from . import rooms as R
            poly = R.boundary_of(meta)
            met = R.metrics(poly)
            valid, warning = True, ""
            if m(meta, "auto"):
                from . import autorooms as AR
                if auto_room_spaces is None:
                    auto_room_spaces = AR.spaces(AR._walls_on(project, level_id), project=project)
                state = R.enclosure_status(project, oid, found=auto_room_spaces)
                valid, warning = bool(state["valid"]), str(state["message"])
            out.append({"id": oid, "category": "room", "name": obj["name"], "polygon": [[q[0] * f, q[1] * f] for q in poly],
                        "label": {"name": obj["name"], "number": str(m(meta, "number", "")),
                                  "area_m2": met["area"] if valid else None,
                                  "volume_m3": R.enclosure(project, oid)["volume"] if valid else None,
                                  "valid": valid, "warning": warning,
                                  "at": [met["centre"][0] * f, met["centre"][1] * f]}})
    from . import datums as DT
    from .reference_lines import display_items
    for datum in display_items(project):
        polygon = [[x*f, y*f] for x, y, z in datum["points"]]
        item = {"id": datum["id"], "category": datum["category"], "name": datum["name"], "polygon": polygon}
        if datum["category"] == "reference_line":
            item["axis"] = {"a": polygon[0], "b": polygon[-1], "thickness": 0}
        out.append(item)
    out.extend(DT.grid_item(project, oid, f) for oid in DT.grids(project))                    # grids belong to no level: every plan shows them
    for oid in element_ids(project):
        obj = project.model.get(oid)
        meta = obj["metadata"]
        cat = m(meta, "category")
        if cat not in OPENINGS or m(meta, "host") not in walls:
            continue
        fr = walls[m(meta, "host")]
        x0, x1, sill, head = opening_span(meta)
        if fr["base"] + head < depth_z - 1e-9 or fr["base"] + sill > top_z + 1e-9:
            continue  # Opening entirely outside the plan's real view range.
        cut = sill <= wall_cuts[m(meta, "host")] < head
        item: dict[str, Any] = {"id": oid, "category": cat, "name": obj["name"], "polygon": _rect(fr["start"], fr["angle"], x0, x1, fr["thickness"] / 2, f),
                                "cut": cut, "overhead": not cut and fr["base"] + sill >= cut_z}
        lay = leaf_layout(project, oid, fr["thickness"], meta)
        item["symbol"] = _symbol(cat, meta, fr, lay["x0"], lay["x1"], f, show_opening=show_opening and cut, yd=lay["y_leaf"], shapes=cut, lay=lay,
                                 thick=sash_thickness(project, meta, lay) if cat == "window" else None)
        out.append(item)
    return out


def _column_outline(centre: tuple[float, float], angle: float, width: float, depth: float, f: float) -> list[list[float]]:
    c, s = math.cos(angle), math.sin(angle)
    return [[(centre[0] + c * dx - s * dy) * f, (centre[1] + s * dx + c * dy) * f]
            for dx, dy in ((-width / 2, -depth / 2), (width / 2, -depth / 2), (width / 2, depth / 2), (-width / 2, depth / 2))]


def door_handles(project: Any, oid: str) -> list[dict[str, Any]]:
    """For the 3D view: the drag handle of a hinged single-leaf door in a wall (at the leaf's free edge, with its hinge axis), as a curtain wall's door
    leaves have (``curtainwall.door_handles``). A door of several panels has none here: its panels are edited in Properties."""
    meta = meta_of(project, oid)
    if m(meta, "category") != "door" or has_panels(meta) or not opens(meta) or not alive(project, m(meta, "host")):
        return []
    from .door_swing import turn_sign
    fr = wall_frame(project, str(m(meta, "host")))
    lay = leaf_layout(project, oid, fr["thickness"], meta)
    c, s = math.cos(fr["angle"]), math.sin(fr["angle"])
    hinge_side = str(m(meta, "hinge", "start"))
    sign = turn_sign(hinge_side, int(m(meta, "swing", 1)))
    hx, hy = lay["hinge_x"], lay["y_hinge"]
    free = lay["x1"] if hinge_side == "start" else lay["x0"]
    shown = bool(m(meta, "show_open", False))
    ang = math.radians(float(m(meta, "opening_angle", DEFAULT_OPENING_ANGLE)) if shown else 0.0) * sign
    zc = fr["base"] + (lay["z0"] + lay["z1"]) / 2
    world = lambda x, y: [fr["start"][0] + c * x - s * y, fr["start"][1] + s * x + c * y, zc]           # noqa: E731
    fx, fy = hx + (free - hx) * math.cos(ang), hy + (free - hx) * math.sin(ang)
    return [{"part": None, "key": None, "hinge": world(hx, hy), "free": world(fx, fy), "closed": world(free, hy), "sign": sign,
             "angle": float(m(meta, "opening_angle", DEFAULT_OPENING_ANGLE)), "open": shown}]


def opens(meta: Mapping[str, Any]) -> bool:
    """True when a door has a leaf that swings, or a window has a sash that can move (any family but fixed, unless every sash is overridden to fixed)."""
    cat = m(meta, "category")
    if cat == "door":
        return any(q["operation"] == "swing" for q in door_panels(meta))
    if cat != "window":
        return False
    try:
        return WO.is_operable(meta)                                               # derived from the type and the sash overrides: never a separate flag
    except BadRequest:
        return False


def _leaf_symbol(cat: str, fr: Mapping[str, Any], f: float, x0: float, x1: float, swing: int, hinge_side: str, yd: float = 0.0,
                 degrees: float = DEFAULT_OPENING_ANGLE, th: float | None = None) -> dict[str, Any]:
    """One leaf's swing in plan: the hinge, the open leaf's end, and the arc between the closed leaf and the leaf opened by ``degrees`` (angles counter-clockwise).
    ``x0 .. x1`` is the *effective* leaf (the opening less its frame, ``leaf_layout``), so the radius is the real leaf width; ``yd`` is where the leaf stands across the
    wall. The hinge is the leaf's own hinge axis, ``(hinge edge, yd + swing * thickness / 2)``, which is where the 3D object's origin is: the arc starts at the leaf, not at the wall face.
    ``poly`` is the open leaf as the thin rectangle it is: its thickness is drawn, turned about the hinge exactly as the 3D leaf turns."""
    c, s = math.cos(fr["angle"]), math.sin(fr["angle"])
    at = lambda x, y: ((fr["start"][0] + c * x - s * y) * f, (fr["start"][1] + s * x + c * y) * f)       # noqa: E731
    hinge_x, free_x = (x0, x1) if hinge_side == "start" else (x1, x0)
    width = x1 - x0
    along = 1.0 if hinge_side == "start" else -1.0                                # the closed leaf runs from its hinge toward +x (start hinge) or -x (end hinge)
    a = math.radians(degrees)
    open_dx, open_dy = along * math.cos(a), swing * math.sin(a)                   # the open leaf's direction in the wall's own frame
    th = th if th is not None else (DOOR_LEAF if cat == "door" else GLASS)
    yh = yd + swing * th / 2                                                      # the hinge pin: on the leaf's swing-side face, as in 3D (leaf_layout)
    hinge, jamb = at(hinge_x, yh), at(free_x, yh)
    leaf_end = at(hinge_x + width * open_dx, yh + width * open_dy)
    radius = width * f
    a_leaf = math.atan2(leaf_end[1] - hinge[1], leaf_end[0] - hinge[0])
    a_jamb = math.atan2(jamb[1] - hinge[1], jamb[0] - hinge[0])
    start, end = (a_jamb, a_leaf) if G.cross((math.cos(a_jamb), math.sin(a_jamb)), (math.cos(a_leaf), math.sin(a_leaf))) > 0 else (a_leaf, a_jamb)
    while end <= start:
        end += 2 * math.pi
    turn = a if along * swing > 0 else -a                                         # the leaf's thickness lies on the far side of the hinge face from the swing, and turns with it
    t0x, t0y = 0.0, -swing * th
    tx, ty = t0x * math.cos(turn) - t0y * math.sin(turn), t0x * math.sin(turn) + t0y * math.cos(turn)
    ex, ey = hinge_x + width * open_dx, yh + width * open_dy
    poly = [list(at(hinge_x, yh)), list(at(ex, ey)), list(at(ex + tx, ey + ty)), list(at(hinge_x + tx, yh + ty))]
    return {"hinge": list(hinge), "leaf_end": list(leaf_end), "radius": radius, "start_angle": start, "end_angle": end, "poly": poly, "opening_angle": degrees}


def _slide_shapes(meta: Mapping[str, Any], fr: Mapping[str, Any], f: float, yd: float, lay: Mapping[str, Any] | None = None) -> list[dict[str, Any]]:
    """The plan notation of a door's leaves: each leaf as the thin rectangle it is in its closed position; a sliding leaf also dashed where it stands when
    the door is open, its track (dash-dot, a dashed cavity for a pocket door) and an arrow that points the way it slides.

    This is the common drawing practice for sliding doors (ISO 7519 shows sliding doors with and without a recess among its large-scale examples and
    leaves the artwork to the draughtsperson); it is not claimed as a symbol that any standard prescribes."""
    c, s = math.cos(fr["angle"]), math.sin(fr["angle"])
    at = lambda x, y: [(fr["start"][0] + c * x - s * y) * f, (fr["start"][1] + s * x + c * y) * f]      # noqa: E731
    th, t = DOOR_LEAF, fr["thickness"]
    rect = lambda a, b, y: [at(a, y - th / 2), at(b, y - th / 2), at(b, y + th / 2), at(a, y + th / 2)]   # noqa: E731
    out: list[dict[str, Any]] = []
    sl = sliding_of(meta)
    for q, px0, px1 in panel_spans(meta):
        if lay is not None:
            px0, px1 = map_span(lay, px0, px1)                                     # the leaf is what the frame leaves of the opening, in 2D as in 3D
        sliding = q["operation"] == "slide"
        y = _slide_y(meta, q, t, th) if sliding else yd
        out.append({"t": "poly", "p": rect(px0, px1, y), "dash": False, "role": "leaf"})
        if not sliding:
            continue
        sign = 1 if q["slide"] == "end" else -1
        o0, o1 = px0 + sign * q["width"], px1 + sign * q["width"]
        out.append({"t": "poly", "p": rect(o0, o1, y), "dash": True, "role": "open"})
        if sl.get("mount", "surface") == "pocket":                                                     # the cavity the leaf runs into
            half = (int(sl.get("layers", 1)) * (th + SLIDE_GAP) + SLIDE_GAP) / 2
            mid = depth_shift(meta, t, th)
            lo, hi = min(px0, o0), max(px1, o1)
            out.append({"t": "poly", "p": [at(min(o0, o1), mid - half), at(max(o0, o1), mid - half), at(max(o0, o1), mid + half), at(min(o0, o1), mid + half)], "dash": True, "role": "pocket"})
            ya = int(q.get("swing", 1)) * (t / 2 + 0.12)
        else:
            lo, hi = min(px0, o0), max(px1, o1)
            out.append({"t": "line", "p": [at(lo, y), at(hi, y)], "dash": True, "role": "track"})
            ya = y + int(q.get("swing", 1)) * (th / 2 + 0.10)
        cx = (px0 + px1) / 2
        out.append({"t": "arrow", "p": [at(cx, ya), at(cx + sign * min(0.6 * q["width"], 0.5), ya)], "dash": False, "role": "direction"})
    return out


def _symbol(cat: str, meta: Mapping[str, Any], fr: Mapping[str, Any], x0: float, x1: float, f: float, *, show_opening: bool = True, yd: float = 0.0,
            shapes: bool = True, lay: Mapping[str, Any] | None = None, thick: Mapping[str, float] | None = None) -> dict[str, Any]:
    """The plan symbol of a door or window. The swing arc and open leaf are the opening direction: ``show_opening=False`` leaves them out.
    A door of several panels draws each swinging panel's own leaf: the first in the symbol itself, the others in ``more``. ``shapes`` lists the door's
    leaves drawn as what they are (closed leaf rectangles, an open sliding leaf dashed, a track and an arrow): they come from the door object itself,
    one drawing for every view that shows it; ``yd`` is where the leaf stands across the wall, and ``x0 .. x1`` the effective leaf (``lay``, from
    ``leaf_layout``, also maps a panelled door's spans into it). ``leaf`` reports the leaf's width and where the leaf and the frame stand across the wall."""
    c, s = math.cos(fr["angle"]), math.sin(fr["angle"])
    at = lambda x, y: ((fr["start"][0] + c * x - s * y) * f, (fr["start"][1] + s * x + c * y) * f)       # noqa: E731
    out: dict[str, Any] = {"kind": cat}
    if lay is not None:
        out["leaf"] = {"width": (x1 - x0) * f, "y": yd * f, "frame_y": None if lay["y_frame"] is None else lay["y_frame"] * f}
    if cat == "window":
        out.update({"a": list(at(x0, yd)), "b": list(at(x1, yd))})
        if lay is not None and not simple_window(meta):
            return _window_symbol(meta, fr, f, out, lay, show_opening, shapes, thick)
    if cat == "door" and shapes:
        out["shapes"] = _slide_shapes(meta, fr, f, yd, lay)
    if not show_opening or not opens(meta):
        return out
    degrees = float(m(meta, "opening_angle", DEFAULT_OPENING_ANGLE))
    if cat == "door" and has_panels(meta):
        leaves = [_leaf_symbol(cat, fr, f, *(map_span(lay, px0, px1) if lay is not None else (px0, px1)), q["swing"], q["hinge"], yd, degrees)
                  for q, px0, px1 in panel_spans(meta) if q["operation"] == "swing"]
        out.update(leaves[0])
        if len(leaves) > 1:
            out["more"] = leaves[1:]
        return out
    out.update(_leaf_symbol(cat, fr, f, x0, x1, int(m(meta, "swing", 1)), str(m(meta, "hinge", "start")), yd, degrees,
                            lay["thickness"] if lay is not None and cat == "door" and m(meta, "panel_asset") else None))      # a custom door leaf is as deep as it is fitted
    return out


def _elevation_leaf(fr: Mapping[str, Any], look: tuple[float, float], x0: float, x1: float, sill: float, head: float, swing: int, hinge_side: str, kind: str) -> dict[str, Any] | None:
    c, s = math.cos(fr["angle"]), math.sin(fr["angle"])
    normal = (-s * swing, c * swing)                                              # the way the leaf opens, in plan
    facing = normal[0] * look[0] + normal[1] * look[1]
    if abs(facing) < 1e-6:
        return None
    hinge_x, free_x = (x0, x1) if hinge_side == "start" else (x1, x0)
    pt = lambda x, z: [fr["start"][0] + c * x, fr["start"][1] + s * x, fr["base"] + z]                      # noqa: E731
    return {"kind": kind, "apex": pt(hinge_x, (sill + head) / 2), "head": pt(free_x, head), "sill": pt(free_x, sill), "toward": facing < 0}


def elevation_symbol(project: Any, oid: str, look: tuple[float, float]) -> dict[str, Any] | None:
    """The opening-direction symbol of a door or window in a section or elevation that looks along ``look`` (a unit vector in plan).

    Two lines run from the hinge edge, at mid height, to the head and the sill of the free edge: the apex is on the hinge side. The symbol
    is *solid* when the leaf opens toward the viewer and *dashed* when it opens away. It returns the three points in world metres
    (``apex``, ``head``, ``sill``, each ``[x, y, z]``) and ``toward``; None for a leaf that does not swing, or a wall seen edge-on (the
    opening is then neither toward nor away).  A door of several panels gives one symbol per swinging panel: the first as the result, the
    others in ``more``.  The caller projects the points onto its own picture."""
    meta = project.model.get(oid)["metadata"]
    if not opens(meta) or not alive(project, m(meta, "host", "")):
        return None
    fr = wall_frame(project, m(meta, "host"))
    lay = leaf_layout(project, oid, fr["thickness"], meta)                         # the leaf the frame leaves, as in 3D and in plan
    if m(meta, "category") == "window":
        return _window_elevation(project, meta, fr, lay, look)
    x0, x1, sill, head = lay["x0"], lay["x1"], lay["z0"], lay["z1"]
    kind = str(m(meta, "category"))
    if has_panels(meta):
        found = [sym for q, px0, px1 in panel_spans(meta) if q["operation"] == "swing"
                 if (sym := _elevation_leaf(fr, look, *map_span(lay, px0, px1), sill, head, q["swing"], q["hinge"], kind)) is not None]
        if not found:
            return None
        return {**found[0], **({"more": found[1:]} if len(found) > 1 else {})}
    return _elevation_leaf(fr, look, x0, x1, sill, head, int(m(meta, "swing", 1)), str(m(meta, "hinge", "start")), kind)


# -------------------------------------------------------------------------------------------------------------------- properties
def _levels(project: Any) -> list[dict[str, str]]:
    return [{"value": l["id"], "label": l["name"]} for l in project.manifest["levels"]]


def _roof_end_group(project: Any, oid: str, meta: Mapping[str, Any]) -> dict[str, Any]:
    """Properties of a roof's eaves: the end connection of each (or "Default": cut plumb on the outline), with its parameters and what it found."""
    rows: list[dict[str, Any]] = []
    try:
        cuts = roof_end_cuts(project, meta)
    except BadRequest:
        cuts = {}
    type_choices = [{"value": "default", "label": "Default (plumb on the outline)"}] + [{"value": k, "label": f"{k} {v[0]}"} for k, v in ROOF_END_TYPES.items()] + [{"value": "custom", "label": "Custom"}]
    for edge in roof_eave_edges(meta):
        cfg, n = roof_end_config(meta, edge), f"Eave {edge + 1}"
        rows.append({"key": f"end:{edge}:type", "label": f"{n}: connection", "type": "choice", "value": cfg["type"] if cfg else "default", "choices": type_choices})
        if cfg is None:
            continue
        key = lambda field: f"end:{edge}:{field}"                                     # noqa: E731
        rows += [{"key": key("cut"), "label": f"{n}: cut", "type": "choice", "value": cfg["cut"], "choices": _choices(ROOF_CUTS)},
                 {"key": key("ref"), "label": f"{n}: wall alignment", "type": "choice", "value": cfg["ref"], "choices": _choices(WALL_REFS)},
                 {"key": key("anchor"), "label": f"{n}: cut point on the wall line", "type": "choice", "value": cfg["anchor"], "choices": _choices(tuple(ROOF_ANCHORS))},
                 {"key": key("offset"), "label": f"{n}: cut position offset", "type": "number", "unit": "mm", "value": round(cfg["offset"] * 1000, 6)},
                 {"key": key("heel"), "label": f"{n}: heel height above wall top", "type": "number", "unit": "mm", "value": round(cfg["heel"] * 1000, 6)},
                 {"key": key("layers"), "label": f"{n}: layers", "type": "choice", "value": cfg["layers"], "choices": _choices(ROOF_END_LAYERS)}]
        cut = cuts.get(edge)
        if cut is not None:
            rows.append({"label": f"{n}: carried by", "type": "readonly", "value": project.model.get(cut["wall"]["id"])["name"] if cut["wall"] else "no wall (roof outline)"})
            for note in cut["notes"]:
                rows.append({"label": f"{n}: {note['severity']}", "type": "readonly", "value": note["message"]})
    return {"title": "End connections", "rows": rows, "action": {"label": "End connections…", "dialog": "roof_end"}}


def _choices(values: tuple[str, ...]) -> list[dict[str, str]]:
    return [{"value": v, "label": v} for v in values]


def part_properties(project: Any, oid: str, part: str) -> dict[str, Any]:
    """The Properties panel of one component of an element that is an assembly: a downpipe's fittings and sections, a curtain wall's panels and members.
    Its rows edit the element with keys that name the component, so every change is an ordinary, undoable edit of the element."""
    cat = category(project, oid)
    if cat == "downpipe":
        from . import gutters as GU
        out = GU.component_properties(project, oid, part)
    elif cat == "curtainwall":
        from . import curtainwall as CW
        out = CW.component_properties(project, oid, part)
    else:
        raise BadRequest(f"A {cat} has no components to select")
    # A picked assembly component still belongs to its parent BIM element. Keep
    # custom properties visible and editable without creating an unrelated
    # component-level store or severing the ordinary model.set_property route.
    from . import relations as RL
    out.setdefault("groups", []).append(RL.custom_group(project, oid))
    return _annotate_formulas(out, meta_of(project, oid))


def _annotate_formulas(out: dict[str, Any], meta: Mapping[str, Any]) -> dict[str, Any]:
    formulas = m(meta, "formulas") or {}
    if formulas:
        for row in out["top"] + [r for group in out["groups"] for r in group["rows"]]:
            if row.get("key") in formulas and row.get("type") == "number":
                row["expression"] = formulas[row["key"]]
    return out


def properties(project: Any, oid: str, relations: bool = False) -> dict[str, Any]:
    """The Properties panel for any element: its editable parameters first, then read-only figures, then what every element shares
    (identification and custom properties; with ``relations`` also the links to what it is connected to, which costs a little more)."""
    from . import layers as LY
    from . import relations as RL
    out = _properties(project, oid)
    meta = meta_of(project, oid)
    material = m(meta, "material")
    if out.get("kind") == "model" and material:
        shared = project.manifest.get("material_colors", {}).get(material) or MATERIAL_COLORS.get(material, "#BFBFC7")
        at = next((i for i, g in enumerate(out["groups"]) if g["title"] == "Identity"), len(out["groups"]))
        out["groups"].insert(at, {"title": "Appearance", "rows": [
            {"key": "color", "label": "Element color override", "type": "color", "value": m(meta, "color") or "", "text": shared},
            {"key": "material_color", "label": f"Shared {material} color", "type": "color", "value": shared},
        ]})
    if out.get("kind") == "model":
        from . import profile_params as PR
        pg = PR.group(project, oid)
        if pg:
            at = next((i for i, g in enumerate(out["groups"]) if g["title"] == "Appearance"), len(out["groups"]))
            out["groups"].insert(at, pg)
    if out.get("kind") == "model" and (material or m(meta, "category") == "curtainwall"):
        from . import parametric_properties as PP
        out["groups"].append(PP.material_rule_group(project, meta))
        out["groups"].extend(PP.scoped_material_groups(project, oid))
    group = LY.rows(project, oid) if out.get("kind") == "model" else None
    if group and len(LY.stack(project, oid)) > 1:                               # with several layers the totals are derived: shown, not edited
        for row in out["top"] + [r for g in out["groups"] for r in g["rows"]]:
            if row.get("key") in ("thickness", "material"):
                row["type"] = "readonly"
                row["value"] = f"{row['value']:g} mm" if row["key"] == "thickness" and isinstance(row["value"], (int, float)) else row["value"]
                row.pop("key", None)
                row.pop("unit", None)
                row.pop("choices", None)
    if group:
        at = next((i for i, g in enumerate(out["groups"]) if g["title"] == "Identity"), len(out["groups"]))
        out["groups"].insert(at, group)
    if out.get("kind") == "model" and m(meta_of(project, oid), "category") == "door":
        meta = meta_of(project, oid)
        panels = door_panels(meta)
        if has_panels(meta):                                                      # the hinge and swing belong to the panels now
            for g in out["groups"]:
                g["rows"] = [r for r in g["rows"] if r.get("key") not in ("hinge", "swing")]
        rows: list[dict[str, Any]] = []
        for n, q in enumerate(panels, 1):
            key = lambda field: f"panel:{q['id']}:{field}"                       # noqa: E731
            rows += [{"key": key("name"), "label": f"{n}. Name", "type": "text", "value": q["name"] or f"Panel {n}", "removable": len(panels) > 1},
                     {"key": key("operation"), "label": f"{n}. Operation", "type": "choice", "value": q["operation"], "choices": _choices(PANEL_OPERATIONS)},
                     {"key": key("hinge"), "label": f"{n}. Hinge", "type": "choice", "value": q["hinge"], "choices": _choices(("start", "end"))},
                     {"key": key("swing"), "label": f"{n}. Swing side", "type": "choice", "value": "left" if q["swing"] > 0 else "right", "choices": _choices(("left", "right"))}]
            if len(panels) > 1:
                rows.append({"key": key("width"), "label": f"{n}. Width", "type": "number", "unit": "mm", "value": round(q["width"] * 1000, 6)})
        rows.append({"label": "Total width", "type": "readonly", "value": f"{sum(q['width'] for q in panels) * 1000:g} mm"})
        at = next((i for i, g in enumerate(out["groups"]) if g["title"] == "Identity"), len(out["groups"]))
        out["groups"].insert(at, {"title": f"Panels ({len(panels)})", "rows": rows, "add": "panel"})
    if out.get("kind") == "model" and m(meta_of(project, oid), "category") == "wall":
        from . import attachments as AT
        meta = meta_of(project, oid)
        rows = [{"label": "Top", "type": "readonly", "value": AT.describe(project, meta)}]
        if AT.attachment(meta):
            for row in out["top"]:
                if row.get("key") == "height":                                    # derived while attached: shown, not edited
                    row["type"] = "readonly"
                    row["value"] = f"{row['value']:.3f} m"
                    row.pop("key", None)
                    row.pop("unit", None)
            if m(meta, "top_profile"):
                prof = m(meta, "top_profile")
                rows.append({"label": "Lowest / highest", "type": "readonly", "value": f"{min(h for _, h in prof):.3f} / {max(h for _, h in prof):.3f} m"})
        at = next((i for i, g in enumerate(out["groups"]) if g["title"] == "Identity"), len(out["groups"]))
        out["groups"].insert(at, {"title": "Top constraint", "rows": rows})
    out = RL.augment(project, oid, out, relations)
    return _annotate_formulas(out, meta_of(project, oid))


# ---------------------------------------------------------------------------------------------------------------------- solid status
class Solid(NamedTuple):
    """What can honestly be said about an element's volume. ``state`` is one of ``solid`` (a valid closed solid, ``volume`` in m³), ``surface`` (a valid open
    surface or shell: no volume), ``none`` (an element with no geometry of its own: a grid, a group), ``unresolved`` (an instance whose geometry has not been
    built yet) or ``invalid`` (geometry that SGEO refuses to measure; ``message`` says why). A missing volume is never reported as zero."""
    state: str
    volume: float | None
    message: str


def solid_status(project: Any, oid: str) -> Solid:
    """Classify an element's geometry and measure its volume once per model revision (the answer is cached until the revision moves)."""
    key = ("solid-status", oid)
    cached = project._cache.get(key)
    if cached is not None:
        return cached
    obj = project.model.get(oid)
    geometry = obj.get("geometry")
    cat = str(m(obj["metadata"], "category", "generic"))
    if geometry is None:
        if obj.get("family_id"):
            result = Solid("unresolved", None, "The geometry of this family instance has not been built yet")
        elif cat == "grid":
            result = Solid("none", None, "Not applicable")
        else:
            result = Solid("none", None, "No volumetric geometry")
    else:
        kind = geometry.get("kind")
        try:
            from src.utils.spatial_formats.sgeo.analysis import analyze_mesh
            from . import documentation as D
            evaluated = D.evaluated_meshes(project).get(oid)
            if evaluated is not None:
                # Non-destructive SGEO modifiers must affect BIM quantities as
                # well as their 3D/section display meshes. The source item is
                # intentionally retained for editing and undo/redo.
                measured = analyze_mesh({"kind": "mesh", "vertices": evaluated["vertices"], "faces": evaluated["faces"]})
                if not measured.is_closed_oriented_surface or measured.signed_volume is None:
                    raise _OpenSurface()
                result = Solid("solid", abs(measured.signed_volume), "")
            else:
                if kind == "mesh" and not analyze_mesh(geometry).is_closed_oriented_surface:
                    raise _OpenSurface()
                result = Solid("solid", float(project.model.volume(oid, unit="m")), "")
        except _OpenSurface:
            result = Solid("surface", None, "Open surface: it encloses no volume")
        except SpatialFormatError as exc:
            result = Solid("invalid", None, str(exc))
    project._cache[key] = result
    return result


class _OpenSurface(Exception):
    pass


def volume_row(project: Any, oid: str) -> dict[str, Any]:
    """The Properties row for an element's volume: the figure for a valid solid, otherwise the reason there is none."""
    st = solid_status(project, oid)
    if st.state == "solid":
        return {"label": "Volume", "type": "readonly", "value": f"{st.volume:.3f} m³"}
    row: dict[str, Any] = {"label": "Volume", "type": "readonly", "value": st.message if st.state != "invalid" else f"Invalid geometry: {st.message}"}
    if st.state == "invalid":
        row["error"] = st.message
    return row


def _properties(project: Any, oid: str) -> dict[str, Any]:
    obj = project.model.get(oid) if alive(project, oid) else None
    if obj is None:
        raise NotFound(f"Element {oid} does not exist")
    meta = obj["metadata"]
    cat = str(m(meta, "category", "generic"))
    out: dict[str, Any] = {"ref": {"model": oid}, "title": obj["name"] or cat.title(), "category": cat, "kind": "model", "groups": [], "top": []}
    name_row = {"key": "name", "label": "Name", "type": "text", "value": obj["name"]}
    mm = lambda v: f"{v * 1000:,.0f} mm"                                                    # noqa: E731
    volume = volume_row(project, oid) if cat not in ("room", "void") and not m(meta, "void_mode") else {}  # cutters are not billable solids
    if cat in ("reference_arc", "reference_polyline"):
        from .reference_lines import curve_properties
        return curve_properties(project, oid, out)
    if cat == "reference_line":
        from .reference_lines import properties
        return properties(project, oid, out)
    if cat in ("stair", "generic", "grid", "gutter", "downpipe", "drain", "flashing", "foundation", "curtainwall", "array", *FORMS):
        if cat == "array":
            from . import arrays as AY
            return AY.properties(project, oid, out)
        if cat in ("gutter", "downpipe"):
            from . import gutters as GU
            GU.properties(project, oid, out, volume)
        elif cat == "drain":
            from . import gutters as GU
            GU.drain_properties(project, oid, out, volume)
        elif cat == "flashing":
            drip_edge_properties(project, oid, out, volume)
        elif cat == "foundation":
            from . import foundations as FD
            FD.properties(project, oid, out, volume)
        elif cat == "curtainwall":
            from . import curtainwall as CW
            CW.properties(project, oid, out, volume)
            return out
        elif cat in FORMS:
            from . import forms as FX
            FX.properties(project, oid, out, {} if cat == "void" else volume)
        elif cat == "stair":
            from . import stairs as SR
            SR.properties(project, oid, out, volume)
        elif cat == "generic" and obj.get("family_id"):
            from . import families as FM
            FM.properties(project, oid, out, volume)
        elif cat == "generic":                                                      # an object that is not a family instance (a group, an imported object)
            out["top"] = [{"label": "Type", "type": "readonly", "value": m(meta, "type", "Generic Model")}, name_row]
            out["groups"] = [{"title": "Geometry", "rows": [volume]}]
        else:
            from . import datums as DT
            DT.grid_properties(project, oid, out, volume)
            out["top"][1] = name_row | {"label": "Label"}
        out["groups"].append({"title": "Identity", "rows": [name_row]})
        return out
    if cat == "wall":
        from . import wall_locks as WL
        fr = wall_frame(project, oid)
        start, end = fr["start"], fr["end"]
        top = [{"label": "Type", "type": "readonly", "value": m(meta, "type", "Basic Wall")},
               {"key": "level", "label": "Level", "type": "choice", "value": m(meta, "level"), "choices": _levels(project)},
               {"key": "height", "label": "Height", "type": "number", "unit": "m", "value": fr["height"]},
               {"key": "thickness", "label": "Thickness", "type": "number", "unit": "mm", "value": round(fr["thickness"] * 1000, 6)},
               {"key": "material", "label": "Material", "type": "choice", "value": m(meta, "material", "Concrete"), "choices": _choices(MATERIALS)}]
        open_area = sum((s[1] - s[0]) * (s[3] - s[2]) for s in (opening_span(project.model.get(h)["metadata"]) for h in hosted(project, oid)))
        out["top"] = top
        out["groups"] = [
            {"title": "Geometry", "rows": [
                {"key": "length", "label": "Length", "type": "number", "unit": "m", "value": fr["length"]},
                {"key": "start_x", "label": "Start X", "type": "number", "unit": "mm", "value": round(start[0] * 1000, 6)},
                {"key": "start_y", "label": "Start Y", "type": "number", "unit": "mm", "value": round(start[1] * 1000, 6)},
                {"key": "end_x", "label": "End X", "type": "number", "unit": "mm", "value": round(end[0] * 1000, 6)},
                {"key": "end_y", "label": "End Y", "type": "number", "unit": "mm", "value": round(end[1] * 1000, 6)},
                {"key": "angle", "label": "Angle", "type": "number", "unit": "°", "value": round(math.degrees(fr["angle"]), 6)},
                {"key": "lean_enabled", "label": "Lean", "type": "choice", "value": bool(m(meta, "lean_enabled", False)),
                 "choices": [{"value": False, "label": "Off"}, {"value": True, "label": "On"}]},
                {"key": "lean_angle", "label": "Lean angle (+ left / − right)", "type": "number", "unit": "°", "value": float(m(meta, "lean_angle", 0.0))},
                {"key": "lean_direction", "label": "Lean direction", "type": "choice", "value": "left" if float(m(meta, "lean_angle", 0.0)) >= 0 else "right",
                 "choices": [{"value": "left", "label": "Left of path"}, {"value": "right", "label": "Right of path"}]},
                {"label": "Area", "type": "readonly", "value": f"{(sum((b[0] - a[0]) * (a[1] + b[1]) / 2 for a, b in zip(fr['top'], fr['top'][1:])) if fr['top'] else fr['length'] * fr['height']) - open_area:.3f} m²"},
                volume]},
            {"title": "Placement", "rows": [
                {"key": "reference", "label": "Reference line", "type": "choice", "value": str(m(meta, "reference", "centre")),
                 "choices": [{"value": "near", "label": "Near face (right of the path)"}, {"value": "centre", "label": "Centre"}, {"value": "far", "label": "Far face (left of the path)"}]},
                {"key": "reference_offset", "label": "Offset from reference", "type": "number", "unit": "mm", "value": round(float(m(meta, "reference_offset", 0.0)) * 1000, 6)},
                {"label": "Path", "type": "readonly", "value": f"start → end, near face on the right, {fr['length']:.3f} m"}],
             "action": {"label": "Flip wall (reverse path, keep position)", "command": "model.flip_wall", "params": {"id": oid}}},
            {"title": "Constraints", "rows": [
                {"label": "Base Constraint", "type": "readonly", "value": project.level(m(meta, "level"))["name"]},
                {"key": "base_offset", "label": "Base Offset", "type": "number", "unit": "mm", "value": float(m(meta, "base_offset", 0.0)) * 1000}]},
            {"title": "Locks (grid, reference line, wall)", "rows": WL.wall_rows(project, oid)},
            {"title": "Identity", "rows": [name_row]}]
        return out
    out["top"] = [{"label": "Type", "type": "readonly", "value": m(meta, "type", cat.title())}]
    if cat == "roof_window":
        host = str(m(meta, "host", ""))
        roof_name = project.model.get(host)["name"] if alive(project, host) else "(missing)"
        mm = lambda key: round(float(m(meta, key)) * 1000, 6)                         # noqa: E731
        out["top"] += [{"key": "width", "label": "Width", "type": "number", "unit": "mm", "value": mm("width")},
                       {"key": "height", "label": "Height (along the slope)", "type": "number", "unit": "mm", "value": mm("height")}]
        out["groups"] = [
            {"title": "Position on the roof", "rows": [
                {"label": "Roof", "type": "readonly", "value": roof_name},
                {"key": "edge", "label": "Eave (edge number, from 0)", "type": "number", "value": int(m(meta, "edge"))},
                {"key": "x", "label": "Along the eave, from its start corner", "type": "number", "unit": "mm", "value": mm("x")},
                {"key": "d", "label": "Up the slope from the eave, to its centre", "type": "number", "unit": "mm", "value": mm("d")},
                {"key": "kerb", "label": "Raised above the roof surface", "type": "number", "unit": "mm", "value": mm("kerb")}]},
            {"title": "Frame", "rows": [
                {"key": "depth", "label": "Frame depth", "type": "number", "unit": "mm", "value": mm("depth")},
                {"key": "frame_width", "label": "Frame width", "type": "number", "unit": "mm", "value": mm("frame_width")}]},
            {"title": "Identity", "rows": [name_row]}]
        return out
    if cat in OPENINGS:
        host = project.model.get(m(meta, "host"))["name"] if alive(project, m(meta, "host", "")) else "(missing)"
        w, h = float(m(meta, "width")), float(m(meta, "height"))
        rows: list[dict[str, Any]] = [{"key": "width", "label": "Width", "type": "number", "unit": "mm", "value": round(w * 1000, 6)},
                                      {"key": "height", "label": "Height", "type": "number", "unit": "mm", "value": round(h * 1000, 6)}]
        sill_mm = round(float(m(meta, "sill", 0.0)) * 1000, 6)
        rows.append({"key": "sill", "label": "Sill Height" if cat == "window" else "Base Height (above wall base)", "type": "number", "unit": "mm", "value": sill_mm})
        if alive(project, m(meta, "host", "")):
            hw = meta_of(project, str(m(meta, "host")))
            lift = float(m(hw, "base_offset", 0.0))
            rows.append({"key": "elevation", "label": "Base Elevation (above level)", "type": "number", "unit": "mm", "value": round((lift + float(m(meta, "sill", 0.0))) * 1000, 6)})
            rows.append({"label": "Head Elevation (above level)", "type": "readonly", "value": f"{(lift + float(m(meta, 'sill', 0.0)) + h) * 1000:.0f} mm"})
        rows.append({"key": "material", "label": "Material", "type": "choice", "value": m(meta, "material"), "choices": _choices(MATERIALS)})
        out["top"] += rows
        walls = [{"value": w, "label": f"{project.model.get(w)['name']} ({project.level(m(project.model.get(w)['metadata'], 'level'))['name']})"}
                 for w in element_ids(project) if m(project.model.get(w)["metadata"], "category") == "wall"]
        placement = [{"key": "host", "label": "Host wall", "type": "choice", "value": m(meta, "host"), "choices": walls} if alive(project, m(meta, "host", "")) else {"label": "Host", "type": "readonly", "value": host},
                     {"key": "offset", "label": "Offset along wall", "type": "number", "unit": "m", "value": float(m(meta, "offset"))},
                     {"key": "depth_ref", "label": "Depth reference", "type": "choice", "value": m(meta, "depth_ref", "centre"),
                      "choices": [{"value": "centre", "label": "Centre line"}, {"value": "near", "label": "Near face (right of the wall's path)"},
                                  {"value": "far", "label": "Far face (left of the wall's path)"}, {"value": "custom", "label": "Custom offset from the centre line"}]},
                     {"key": "frame_depth_offset", "label": "Frame depth offset (+ toward far face)", "type": "number", "unit": "mm", "value": round(frame_depth_offset(meta) * 1000, 6)},
                     {"key": "leaf_depth_offset", "label": "Leaf depth offset (+ toward far face)", "type": "number", "unit": "mm", "value": round(leaf_depth_offset(meta) * 1000, 6)},
                     {"label": "Area", "type": "readonly", "value": f"{w * h:.3f} m²"}]
        if cat == "door":
            sl = sliding_of(meta)
            placement.append({"key": "door_type", "label": "Door type", "type": "choice", "value": "sliding" if sl else "hinged", "choices": [{"value": "hinged", "label": "Hinged"}, {"value": "sliding", "label": "Sliding (schuifdeur)"}]})
            if sl:
                placement += [{"key": "sliding_leaves", "label": "Leaves", "type": "choice", "value": str(sl.get("leaves", 1)), "choices": [{"value": "1", "label": "One leaf"}, {"value": "2", "label": "Two leaves"}]},
                              {"key": "sliding_direction", "label": "Opens", "type": "choice", "value": sl.get("direction", "right"), "choices": [{"value": "left", "label": "Left"}, {"value": "right", "label": "Right"}, {"value": "both", "label": "Both ways (bi-parting)"}]},
                              {"key": "sliding_mount", "label": "Mounting", "type": "choice", "value": sl.get("mount", "surface"), "choices": [{"value": "surface", "label": "Surface-mounted on a track"}, {"value": "pocket", "label": "In a wall pocket (cavity)"}]},
                              {"key": "sliding_face", "label": "Runs on", "type": "choice", "value": str(sl.get("face", 1)), "choices": [{"value": "1", "label": "Far face (left of the wall's path)"}, {"value": "-1", "label": "Near face (right of the wall's path)"}]}]
        if cat == "window":                                                         # a window's hinge, swing and motion are the Operation group (window_ops)
            out["groups"] = [{"title": "Host / Placement", "rows": placement}] + _window_groups(project, oid, meta) + [{"title": "Handle", "rows": HW.rows(project, oid, meta, False)}, {"title": "Identity", "rows": [name_row]}]
            return out
        placement.append({"key": "hinge", "label": "Hinge", "type": "choice", "value": m(meta, "hinge", "start"), "choices": _choices(("start", "end"))})
        if opens(meta):
            placement += [{"key": "swing", "label": "Swing side", "type": "choice", "value": "left" if int(m(meta, "swing", 1)) > 0 else "right", "choices": _choices(("left", "right"))}]
            if cat == "door":
                placement += [{"key": "opening_angle", "label": "Opening angle (plan)", "type": "number", "unit": "°", "value": float(m(meta, "opening_angle", DEFAULT_OPENING_ANGLE))}]
        out["groups"] = [{"title": "Placement", "rows": placement}, {"title": "Handle", "rows": HW.rows(project, oid, meta, True)}, {"title": "Identity", "rows": [name_row]}]
        if cat == "door" and not has_panels(meta):
            from . import panel_assets as PA
            out["groups"].insert(1, {"title": "Panel / Leaf", "rows": PA.rows(project, oid, meta)})
        return out
    if cat == "opening_profile":
        opening = str(m(meta, "opening", ""))
        host_name = project.model.get(opening)["name"] if alive(project, opening) else "(missing opening)"
        rows = [{"key": "face_width", "label": "Face width", "type": "number", "unit": "mm", "value": round(float(m(meta, "face_width")) * 1000, 6)},
                {"key": "clearance", "label": "Panel clearance", "type": "number", "unit": "mm", "value": round(float(m(meta, "clearance", 0.003)) * 1000, 6)},
                {"key": "depth_mode", "label": "Profile depth follows", "type": "choice", "value": m(meta, "depth_mode", "host"), "choices": _choices(("host", "fixed"))},
                {"key": "depth", "label": "Depth", "type": "number", "unit": "mm", "value": round(float(m(meta, "depth")) * 1000, 6)},
                {"key": "material", "label": "Material", "type": "choice", "value": m(meta, "material"), "choices": _choices(MATERIALS)}]
        out["groups"] = [{"title": "Opening profile", "rows": [
            {"label": "Host opening", "type": "readonly", "value": host_name},
            {"label": "Sides", "type": "readonly", "value": "3 (jambs/head)" if alive(project, opening) and category(project, opening) == "door" else "4 (jambs/head/sill)"},
            *rows, volume]},
            {"title": "Identity", "rows": [name_row]}]
        return out
    if cat in ("floor", "roof"):
        boundary = [tuple(q) for q in m(meta, "boundary")]
        area = abs(G.signed_area(boundary))
        perimeter = sum(math.dist(a, b) for a, b in zip(boundary, boundary[1:] + boundary[:1]))
        if cat == "floor":
            out["top"] = [{"key": "type", "label": "Type", "type": "choice", "value": m(meta, "type", "Generic Floor"), "choices": _choices(FLOOR_TYPES)}]
        out["top"] += [{"key": "level", "label": "Level", "type": "choice", "value": m(meta, "level"), "choices": _levels(project)},
                       {"key": "thickness", "label": "Thickness", "type": "number", "unit": "mm", "value": round(float(m(meta, "thickness")) * 1000, 6)},
                       {"key": "material", "label": "Material", "type": "choice", "value": m(meta, "material"), "choices": _choices(MATERIALS)}]
        if cat == "roof":
            out["top"].insert(0, {"key": "roof", "label": "Roof type", "type": "choice", "value": m(meta, "roof"), "choices": [{"value": k, "label": v} for k, v in ROOF_TYPES.items()]})
        if cat == "roof" and m(meta, "roof") != "flat":
            pitch = float(m(meta, "pitch"))
            out["top"] += [{"key": "pitch", "label": "Pitch", "type": "number", "unit": "°", "value": round(pitch, 6)},
                           {"key": "slope", "label": "Slope", "type": "number", "unit": "%", "value": round(math.tan(math.radians(pitch)) * 100, 6)}]
            if m(meta, "roof") == "gable":
                out["top"].append({"key": "ridge_offset", "label": "Ridge offset", "type": "number", "unit": "mm", "value": round(float(m(meta, "ridge_offset", 0.0)) * 1000, 6)})
        extra = []
        if cat == "roof" and m(meta, "roof") != "flat":
            extra = [{"label": "Rise to ridge", "type": "readonly", "value": f"{roof_rise(meta):.3f} m"}]
        out["groups"] = [{"title": "Geometry", "rows": [{"label": "Plan area", "type": "readonly", "value": f"{area:.3f} m²"},
                                                        {"label": "Perimeter", "type": "readonly", "value": f"{perimeter:.3f} m"}, *extra, volume]},
                         {"title": "Constraints", "rows": [{"key": "offset", "label": "Level Offset", "type": "number", "unit": "mm", "value": float(m(meta, "offset", 0.0)) * 1000}]},
                         {"title": "Identity", "rows": [name_row]}]
        if cat == "roof" and m(meta, "roof") in ("gable", "shed"):
            out["groups"].insert(1, _roof_end_group(project, oid, meta))
            wins = roof_windows(project, oid)
            out["groups"].insert(2, {"title": f"Roof windows ({len(wins)})", "rows": [{"label": project.model.get(w)["name"], "type": "link", "value": f"{float(m(meta_of(project, w), 'width')) * 1000:.0f} × {float(m(meta_of(project, w), 'height')) * 1000:.0f} mm",
                                                                                         "ref": {"model": w}} for w in wins],
                                     "action": {"label": "Add roof window", "command": "model.add_roof_window", "params": {"roof": oid}}})
        return out
    if cat == "room":
        from . import rooms as R
        d = R.data(project, oid)
        enclosure = R.enclosure_status(project, oid) if m(meta, "auto") else {"valid": True, "message": ""}
        reliable = bool(enclosure["valid"])
        unknown = "Unavailable — check room boundary"
        out["top"] = [{"label": "Type", "type": "readonly", "value": "Room"},
                      {"key": "number", "label": "Number", "type": "text", "value": d["number"]},
                      {"key": "level", "label": "Level", "type": "choice", "value": m(meta, "level"), "choices": _levels(project)},
                      {"key": "height", "label": "Height", "type": "number", "unit": "m", "value": d["parameter_height"]}]
        out["groups"] = [{"title": "Geometry", "rows": [
                                                        *([{"label": "Boundary", "type": "readonly", "value": enclosure["message"]}] if not reliable else []),
                                                        {"label": "Area", "type": "readonly", "value": f"{d['area']:.3f} m²" if reliable else unknown},
                                                        {"label": "Perimeter", "type": "readonly", "value": f"{d['perimeter']:.3f} m" if reliable else unknown},
                                                        {"label": "Volume", "type": "readonly", "value": f"{d['volume']:.3f} m³ ({R.basis_text(d)})" if reliable else unknown},
                                                        {"label": "Mean height", "type": "readonly", "value": f"{d['height']:.3f} m" if reliable else unknown}]},
                         {"title": "Related elements", "rows": [{"label": "Bounding walls", "type": "readonly", "value": str(len(d["walls"]))},
                                                                {"label": "Doors", "type": "readonly", "value": str(len(d["doors"]))},
                                                                {"label": "Windows", "type": "readonly", "value": str(len(d["windows"]))},
                                                                {"label": "Columns inside", "type": "readonly", "value": str(len(d["columns"]))}]},
                         {"title": "Identity", "rows": [name_row]}]
        return out
    if cat == "structural" and is_column(meta):
        out["top"] += [{"key": "level", "label": "Level", "type": "choice", "value": m(meta, "level"), "choices": _levels(project)},
                       {"key": "width", "label": "Width", "type": "number", "unit": "mm", "value": round(float(m(meta, "width")) * 1000, 6)},
                       {"key": "depth", "label": "Depth", "type": "number", "unit": "mm", "value": round(float(m(meta, "depth")) * 1000, 6)},
                       {"key": "material", "label": "Material", "type": "choice", "value": m(meta, "material"), "choices": _choices(BEAM_MATERIALS)}]
        x, y = m(meta, "point")
        out["groups"] = [{"title": "Geometry", "rows": [{"key": "x", "label": "Position X", "type": "number", "unit": "mm", "value": round(x * 1000, 6)},
                                                        {"key": "y", "label": "Position Y", "type": "number", "unit": "mm", "value": round(y * 1000, 6)},
                                                        {"key": "rotation", "label": "Rotation", "type": "number", "unit": "°", "value": round(math.degrees(float(m(meta, "rotation", 0.0))), 6)},
                                                        volume]},
                         {"title": "Constraints", "rows": [{"key": "base", "label": "Base above level", "type": "number", "unit": "m", "value": float(m(meta, "base", 0.0))},
                                                            {"key": "top", "label": "Top above level", "type": "number", "unit": "m", "value": float(m(meta, "top"))}]},
                         {"title": "Identity", "rows": [name_row]}]
        return out
    if cat == "structural":
        from . import profiles as PR
        s, e = m(meta, "start"), m(meta, "end")
        sec = beam_section(meta)
        out["top"] += [{"key": "level", "label": "Level", "type": "choice", "value": m(meta, "level"), "choices": _choices_levels(project)},
                       {"key": "profile", "label": "Profile", "type": "choice", "value": sec["family"],
                        "choices": [{"value": "rect", "label": "Rectangular"}] + [{"value": k, "label": v["label"]} for k, v in PR.FAMILIES.items()]}]
        section_rows: list[dict[str, Any]] = []
        if sec["family"] == "rect":
            out["top"] += [{"key": "width", "label": "Width", "type": "number", "unit": "mm", "value": round(float(m(meta, "width")) * 1000, 6)},
                           {"key": "depth", "label": "Depth", "type": "number", "unit": "mm", "value": round(float(m(meta, "depth")) * 1000, 6)}]
        else:
            sizes = [{"value": n, "label": n} for n in PR.FAMILIES[sec["family"]]["sizes"]] + [{"value": PR.CUSTOM, "label": "Custom"}]
            out["top"] += [{"key": "size", "label": "Size", "type": "choice", "value": sec["size"], "choices": sizes}]
            out["top"] += [{"key": f"dim:{k}", "label": label, "type": "number", "unit": "mm", "value": float(sec["dims"].get(k, 0.0))} for k, label in PR.family_dims(sec["family"])]
            out["top"] += [{"key": "roll", "label": "Roll", "type": "number", "unit": "°", "value": round(sec["roll"], 6)}]
            props = PR.properties(PR.rolled(PR.rings(sec["family"], sec["dims"]), sec["roll"]))
            section_rows = [{"label": "Section area", "type": "readonly", "value": f"{props['area_mm2'] / 100:,.2f} cm²"},
                            {"label": "Second moment (horizontal axis)", "type": "readonly", "value": f"{props['ix_mm4'] / 1e4:,.1f} cm⁴"},
                            {"label": "Overall size", "type": "readonly", "value": "{:.1f} × {:.1f} mm".format(*PR.bounds(PR.rolled(PR.rings(sec["family"], sec["dims"]), sec["roll"])))},
                            {"label": "Section data", "type": "readonly", "value": "nominal table size; radii not modelled"}]
        out["top"] += [{"key": "material", "label": "Material", "type": "choice", "value": m(meta, "material"), "choices": _choices(BEAM_MATERIALS)}]
        out["groups"] = [{"title": "Geometry", "rows": [{"key": "start_x", "label": "Start X", "type": "number", "unit": "mm", "value": round(s[0] * 1000, 6)},
                                                        {"key": "start_y", "label": "Start Y", "type": "number", "unit": "mm", "value": round(s[1] * 1000, 6)},
                                                        {"key": "end_x", "label": "End X", "type": "number", "unit": "mm", "value": round(e[0] * 1000, 6)},
                                                        {"key": "end_y", "label": "End Y", "type": "number", "unit": "mm", "value": round(e[1] * 1000, 6)},
                                                        {"label": "Length", "type": "readonly", "value": f"{math.dist(s, e):.3f} m"}, *section_rows, volume]},
                         {"title": "Constraints", "rows": [{"key": "top", "label": "Top above level", "type": "number", "unit": "m", "value": float(m(meta, "top"))}]},
                         {"title": "Identity", "rows": [name_row]}]
        roof_host = m(meta, "roof_host")
        if roof_host:
            roof_name = project.model.get(roof_host)["name"] if alive(project, roof_host) else "(missing roof)"
            for row in [*out["top"], *out["groups"][0]["rows"]]:
                if row.get("key") in ("level", "profile", "start_x", "start_y", "end_x", "end_y"):
                    row["type"] = "readonly"
                    row.pop("key", None)
            controls = [{"label": "Host roof", "type": "readonly", "value": roof_name},
                        {"key": "vertical_offset", "label": "Vertical offset", "type": "number", "unit": "mm", "value": float(m(meta, "vertical_offset", 0.0)) * 1000},
                        {"key": "lateral_offset", "label": "Lateral offset", "type": "number", "unit": "mm", "value": float(m(meta, "lateral_offset", 0.0)) * 1000}]
            if m(meta, "accessory_kind") == "ridge_strap":
                controls.append({"key": "span", "label": "Strap span", "type": "number", "unit": "mm", "value": float(m(meta, "span", 0.8)) * 1000})
            if m(meta, "accessory_kind") == "roof_edge":
                controls.append({"label": "Host boundary edge", "type": "readonly", "value": int(m(meta, "edge", 0)) + 1})
            out["groups"][1]["rows"] = controls
        return out
    out["top"] = [name_row]
    out["groups"] = [{"title": "Geometry", "rows": [volume]}]
    return out


def _choices_levels(project: Any) -> list[dict[str, str]]:
    return _levels(project)


# ---------------------------------------------------------------------------------------------------------------------- checks
def issue(severity: str, ref: str, message: str, category: str) -> dict[str, str]:
    """One finding of a model check. ``category`` says what kind of problem it is: references, hosting, parameters, consistency, geometry,
    associations or documentation."""
    return {"severity": severity, "ref": ref, "message": message, "category": category}


def check(project: Any) -> list[dict[str, str]]:
    """Consistency problems in the parameters (not regulatory checks)."""
    issues: list[dict[str, str]] = []
    level_ids = {l["id"] for l in project.manifest["levels"]}
    room_spaces: dict[str, list[dict[str, Any]]] = {}
    for oid in element_ids(project):
        obj = project.model.get(oid)
        meta = obj["metadata"]
        cat = m(meta, "category")
        label = obj["name"] or str(cat).title()
        if cat == "roof" and m(meta, "roof_ends"):
            issues += roof_end_issues(project, oid, meta, label)
        if cat == "roof_window":
            if not alive(project, str(m(meta, "host", ""))) or category(project, str(m(meta, "host"))) != "roof":
                issues.append(issue("error", oid, f"{label} has lost its roof", "hosting"))
            else:
                try:
                    roof_window_frame(project, meta_of(project, str(m(meta, "host"))), meta, roof_end_cuts(project, meta_of(project, str(m(meta, "host")))))
                except BadRequest as exc:
                    issues.append(issue("error", oid, f"{label}: {exc}", "consistency"))
        if cat in SPECIAL and m(meta, "level") not in level_ids:
            issues.append(issue("error", oid, f"{label} refers to a level that no longer exists", "references"))
        if cat not in ("room", "void", "grid") and obj.get("geometry") is not None:
            st = solid_status(project, oid)
            if st.state == "invalid":
                issues.append(issue("error", oid, f"{label} has invalid solid geometry: {st.message}", "geometry"))
        if cat == "wall":
            s, e = m(meta, "start"), m(meta, "end")
            if s and e and math.dist(s, e) < 1e-6:
                issues.append(issue("error", oid, "Wall has zero length", "parameters"))
        elif cat in OPENINGS:
            host = str(m(meta, "host", ""))
            if not alive(project, host):
                issues.append(issue("error", oid, f"{label} has lost its wall", "hosting"))
            else:
                hm = project.model.get(host)["metadata"]
                if m(hm, "category") != "wall":
                    issues.append(issue("error", oid, f"{label} is hosted by something that is not a wall", "hosting"))
                elif m(hm, "level") != m(meta, "level"):
                    issues.append(issue("error", oid, f"{label} is on a different level from its wall", "consistency"))
                else:
                    x0, x1, z0, z1 = opening_span(meta)
                    length, height = wall_frame(project, host)["length"], float(m(hm, "height"))
                    if x0 < -1e-9 or x1 > length + 1e-9 or z1 > height + 1e-9 or z0 < -1e-9:
                        issues.append(issue("error", oid, f"{label} does not fit inside its wall", "hosting"))
                    elif cat == "door" and sliding_of(meta):
                        for q, px0, px1 in panel_spans(meta):
                            room = px0 if q["slide"] == "start" else length - px1
                            if q["operation"] == "slide" and room < q["width"] - 1e-6:
                                issues.append(issue("warning", oid, f"{label}: a sliding leaf needs {q['width'] * 1000:.0f} mm of wall beside the opening to open fully; "
                                                                    f"there is {max(room, 0.0) * 1000:.0f} mm", "geometry"))
                    else:
                        th = DOOR_LEAF if cat == "door" else GLASS
                        out_by = abs(opening_depth_y(project, oid, meta, float(m(hm, "thickness")))) + th / 2 - float(m(hm, "thickness")) / 2
                        if out_by > 1e-6:
                            issues.append(issue("warning", oid, f"{label}: its leaf stands {out_by * 1000:.0f} mm outside the faces of its wall (depth offset)", "geometry"))
                        lay = leaf_layout(project, oid, float(m(hm, "thickness")), meta)
                        if lay["y_frame"] is not None:
                            fdepth = _profile_depth(meta_of(project, lay["frame"]), float(m(hm, "thickness")))
                            f_out = abs(lay["y_frame"]) + fdepth / 2 - float(m(hm, "thickness")) / 2
                            if f_out > 1e-6:
                                issues.append(issue("warning", oid, f"{label}: its frame stands {f_out * 1000:.0f} mm outside the faces of its wall (frame depth offset)", "geometry"))
        elif cat == "opening_profile":
            opening = str(m(meta, "opening", ""))
            if not alive(project, opening) or category(project, opening) not in OPENINGS:
                issues.append(issue("error", oid, f"{label} has lost its door/window opening", "hosting"))
            elif str(m(meta, "wall", "")) != str(m(meta_of(project, opening), "host", "")):
                issues.append(issue("error", oid, f"{label} no longer references its opening's wall", "consistency"))
        elif cat in ("floor", "roof"):
            if not G.is_simple_polygon([tuple(q) for q in m(meta, "boundary", [])]):
                issues.append(issue("error", oid, f"{label} has an invalid outline", "parameters"))
        elif cat == "structural" and is_column(meta):
            if float(m(meta, "top")) - float(m(meta, "base", 0.0)) < 0.01:
                issues.append(issue("error", oid, f"{label} has its top at or below its base", "parameters"))
        elif cat == "structural":
            s, e = m(meta, "start"), m(meta, "end")
            if s and e and math.dist(s, e) < 1e-6:
                issues.append(issue("error", oid, "Beam has zero length", "parameters"))
        elif cat in ("gutter", "downpipe"):
            from . import gutters as GU
            issues.extend(GU.issues(project, oid, label, issue))
        elif cat == "drain":
            from . import gutters as GU
            issues.extend(GU.drain_issues(project, oid, label, issue))
        elif cat == "foundation":
            from . import foundations as FD
            issues.extend(FD.issues(project, oid, label, issue))
        elif cat == "curtainwall":
            from . import curtainwall as CW
            issues.extend(CW.issues(project, oid, label, issue))
        elif cat == "stair":
            from . import stairs as SR
            if m(meta, "top_level") not in level_ids:
                issues.append(issue("error", oid, f"{label} refers to a top level that no longer exists", "references"))
            else:
                try:
                    SR._validate(SR.frame(project, oid))
                except BadRequest as exc:
                    issues.append(issue("error", oid, f"{label}: {exc.message}", "parameters"))
        elif cat == "generic" and obj.get("family_id") is not None:
            from . import families as FM
            try:
                FM.family(project, obj.get("family_id"))
            except NotFound:
                issues.append(issue("error", oid, f"{label} refers to a family that no longer exists", "references"))
        elif cat in FORMS:
            from . import forms as FX
            issues.extend(FX.check(project, oid, label))
        elif cat == "room":
            from . import rooms as R
            try:
                R.check_boundary(meta)
            except BadRequest as exc:
                issues.append(issue("error", oid, f"{label}: {exc.message}", "parameters"))
            else:
                from . import autorooms as AR
                room_level = str(m(meta, "level"))
                if room_level not in room_spaces:
                    room_spaces[room_level] = AR.spaces(AR._walls_on(project, room_level), project=project)
                enclosure = R.enclosure_status(project, oid, found=room_spaces[room_level])
                if not enclosure["valid"]:
                    issues.append(issue("warning", oid, f"{label}: {enclosure['message']}", "consistency"))
    # The third illustrated corner is deliberately point-contact, unlike a
    # watertight miter or either face-to-face through/butt termination. Keep
    # it available as an explicit design choice and report that consequence.
    for key, mode in (project.manifest.get("wall_corners") or {}).items():
        if mode != "stepped_open":
            continue
        oid = None
        try:
            a, b = key.split("|", 1)
            oid, endpoint = a.rsplit(":", 1)
            other, _ = b.rsplit(":", 1)
            active = alive(project, oid) and any(c["endpoint"] == endpoint and c["other"] == other and c["mode"] == "stepped_open"
                                                for c in wall_corner_controls(project, oid))
        except (ValueError, BadRequest):
            active = False
        if active and oid is not None:
            issues.append(issue("warning", oid, "The stepped/open wall corner intentionally meets at a single point, not a continuous joint; choose a through or miter connection for a watertight corner", "geometry"))
    return issues


def _issues_for(project: Any, ids: set[str]) -> list[dict[str, str]]:
    """Scope the authoritative whole-project consistency check to selected model elements."""
    return [finding for finding in check(project) if finding["ref"] in ids]


def check_level(project: Any, level_id: str) -> list[dict[str, str]]:
    """Consistency findings for model elements assigned to a level."""
    ids = {oid for oid in element_ids(project) if m(meta_of(project, oid), "level") == level_id}
    return _issues_for(project, ids)


def check_roof(project: Any, roof_id: str) -> list[dict[str, str]]:
    """Consistency findings for a roof and its hosted roof windows."""
    ids = {roof_id}
    ids.update(oid for oid in element_ids(project) if
               m(meta_of(project, oid), "category") == "roof_window" and m(meta_of(project, oid), "host") == roof_id)
    return _issues_for(project, ids)


def check_wall(project: Any, wall_id: str) -> list[dict[str, str]]:
    """Consistency findings for a wall and its hosted doors and windows."""
    ids = {wall_id}
    ids.update(oid for oid in element_ids(project) if
               m(meta_of(project, oid), "category") in OPENINGS and m(meta_of(project, oid), "host") == wall_id)
    return _issues_for(project, ids)


def check_opening(project: Any, opening_id: str) -> list[dict[str, str]]:
    meta_of(project, opening_id)
    return _issues_for(project, {opening_id})


def check_opening_profile(project: Any, profile_id: str) -> list[dict[str, str]]:
    meta_of(project, profile_id)
    return _issues_for(project, {profile_id})


def check_room(project: Any, room_id: str) -> list[dict[str, str]]:
    """Find room boundary and enclosure findings using the existing validation rules."""
    meta_of(project, room_id)
    return _issues_for(project, {room_id})


def check_structural(project: Any, structural_id: str) -> list[dict[str, str]]:
    meta_of(project, structural_id)
    return _issues_for(project, {structural_id})


def check_gutter(project: Any, gutter_id: str) -> list[dict[str, str]]:
    meta_of(project, gutter_id)
    return _issues_for(project, {gutter_id})


def check_drain(project: Any, drain_id: str) -> list[dict[str, str]]:
    meta_of(project, drain_id)
    return _issues_for(project, {drain_id})


def check_foundation(project: Any, foundation_id: str) -> list[dict[str, str]]:
    meta_of(project, foundation_id)
    return _issues_for(project, {foundation_id})


def check_curtainwall(project: Any, curtainwall_id: str) -> list[dict[str, str]]:
    meta_of(project, curtainwall_id)
    return _issues_for(project, {curtainwall_id})


def check_stair(project: Any, stair_id: str) -> list[dict[str, str]]:
    meta_of(project, stair_id)
    return _issues_for(project, {stair_id})


def check_generic(project: Any, generic_id: str) -> list[dict[str, str]]:
    meta_of(project, generic_id)
    return _issues_for(project, {generic_id})


# ================================================================================================================== windows: families, sashes, panels, grids
# The seven operation families, their sashes and their motion are described once (``window_ops``); this section builds the baked mesh, the plan symbol, the
# elevation symbol and the Properties groups from those descriptors. A window that is only fixed or a single casement, with no custom panel and no grid, keeps
# the original single-leaf solid whose origin is its hinge (``simple_window``): such windows look and behave exactly as before.
WINDOW_KEYS = ("operation", "interior", "leaves", "hand", "open_direction", "opening_mode", "opening_angle", "tilt_angle", "turn_max", "tilt_max", "pivot_max",
               "opening_travel", "travel_limit", "overlap", "active", "hung", "show_open", "open_to",
               "panel_fit", "panel_rotation", "panel_mirror", "panel_dx", "panel_dy", "panel_dz",
               "grid_enabled", "grid_h", "grid_v", "grid_width", "grid_depth", "grid_profile", "grid_profile_source", "grid_offset", "grid_clearance", "panel_glazing")
PANEL_KEYS = ("panel_fit", "panel_rotation", "panel_mirror", "panel_dx", "panel_dy", "panel_dz")


def simple_window(meta: Mapping[str, Any]) -> bool:
    """True for the windows that keep the original single leaf: a fixed window or one casement, no custom panel, no grid, no per-sash settings."""
    try:
        return (WO.window_type(meta) in ("fixed", "casement") and int(m(meta, "leaves", 1)) == 1 and not m(meta, "sash_overrides")
                and not m(meta, "panel_asset") and not m(meta, "grid_enabled") and not HW.active(HW.settings(meta, False)))
    except (BadRequest, TypeError, ValueError):
        return False


def sash_thickness(project: Any, meta: Mapping[str, Any], lay: Mapping[str, Any]) -> dict[str, float]:
    """The depth of each sash that has a custom panel (its asset's fitted depth); every other sash keeps the generated panel's thickness."""
    if not m(meta, "panel_asset") and not any(o.get("asset") for o in WO.overrides_of(meta).values()):
        return {}
    from . import panel_assets as PA
    return PA.sash_depths(project, meta, lay)


def _sash_parts(project: Any, meta: Mapping[str, Any], d: Mapping[str, Any], lay: Mapping[str, Any]) -> list[G.Mesh]:
    """One sash's closed geometry in the wall's frame: its panel (the generated glass, or the fitted custom panel) and its glazing bars. Everything that belongs to
    the sash is here, so everything moves with it."""
    parts: list[G.Mesh] = []
    mesh = None
    if m(meta, "panel_asset") or d["overrides"].get("asset"):
        from . import panel_assets as PA
        mesh = PA.sash_mesh(project, meta, d, lay)
    parts.append(mesh if mesh is not None else _box(d["x0"], d["x1"], d["y"] - d["thickness"] / 2, d["y"] + d["thickness"] / 2, d["z0"], d["z1"]))
    if m(meta, "grid_enabled"):
        from . import glazing_grid as GG
        parts += GG.sash_bars(project, meta, d, lay)
    return parts


def window_descriptors(project: Any, oid: str, meta: Mapping[str, Any] | None = None) -> list[dict[str, Any]]:
    """The operation descriptors of a hosted window, built from its own leaf layout (the same one the solid and the symbols use)."""
    meta = meta if meta is not None else meta_of(project, oid)
    host = str(m(meta, "host", ""))
    if not alive(project, host):
        raise BadRequest("This window has lost its wall")
    lay = leaf_layout(project, oid, wall_frame(project, host)["thickness"], meta)
    return WO.descriptors(meta, lay, sash_thickness(project, meta, lay))


def _place_window(project: Any, oid: str, meta: Mapping[str, Any], frame: Mapping[str, Any], lay: Mapping[str, Any]) -> None:
    """Bake a window: each sash's panel and glazing bars, moved by that sash's own transform (identity when it is shown closed), in one mesh whose origin is the
    clear opening's start edge at mid height. The transform is ``window_ops.motion_matrix``, the same one the plan and elevation symbols use."""
    descs = WO.descriptors(meta, lay, sash_thickness(project, meta, lay))
    WO.validate_state(meta, descs)
    shown = bool(m(meta, "show_open", False))
    x0, zc = lay["x0"], (lay["z0"] + lay["z1"]) / 2
    verts: list[list[float]] = []
    faces: list[list[int]] = []
    hw_st = HW.settings(meta, False)
    handles: list[tuple[Any, list[Any]]] = []
    if HW.active(hw_st):
        HW.check_asset(project, hw_st)
    for d in descs:
        mat = WO.current_matrix(d, shown_open=shown)
        for pv, pf in _sash_parts(project, meta, d, lay):
            base = len(verts)
            for p in pv:
                q = WO.apply(mat, p)
                verts.append([q[0] - x0, q[1], q[2] - zc])
            faces += [[a + base, b + base, c_ + base] for a, b, c_ in pf]
        if HW.active(hw_st):                                                      # the sash's handles move with the sash, by its own transform
            handles.append((mat, HW.sash_parts(project, hw_st, d, WO.interior_of(meta), x0)))
    n_handle = 0
    for mat, parts in handles:                                                    # last in the mesh, so their faces can be coloured as a run
        for pv, pf in parts:
            base = len(verts)
            for p in pv:
                q = WO.apply(mat, p)
                verts.append([q[0] - x0, q[1], q[2] - zc])
            faces += [[a + base, b + base, c_ + base] for a, b, c_ in pf]
            n_handle += len(pf)
    _refresh_meta(project, oid, {"handle_faces": n_handle})
    c, s = math.cos(frame["angle"]), math.sin(frame["angle"])
    _set_mesh(project, oid, (verts, faces), _rot(frame["angle"], frame["start"][0] + c * x0, frame["start"][1] + s * x0, frame["base"] + zc))
    _refresh_meta(project, oid, {"level": m(frame["meta"], "level")})


def _window_symbol(meta: Mapping[str, Any], fr: Mapping[str, Any], f: float, out: dict[str, Any], lay: Mapping[str, Any], show_opening: bool, shapes: bool,
                   thick: Mapping[str, float] | None) -> dict[str, Any]:
    """The plan symbol of a window with sashes: the swing arc of each vertically hinged sash (in the symbol itself, and ``more``), and ``shapes`` for the rest (the open
    footprint of a tilt, awning or hopper, a sliding leaf with its track and arrow). Both come from the descriptors, so they move as the 3D sash moves."""
    try:
        descs = WO.descriptors(meta, lay, thick or {})
    except BadRequest as exc:
        return {**out, "invalid": str(exc)}
    if not show_opening:
        return out
    c, s = math.cos(fr["angle"]), math.sin(fr["angle"])
    at = lambda x, y: [(fr["start"][0] + c * x - s * y) * f, (fr["start"][1] + s * x + c * y) * f]      # noqa: E731
    try:
        degrees = float(m(meta, "opening_angle", DEFAULT_OPENING_ANGLE))
    except (TypeError, ValueError):
        degrees = DEFAULT_OPENING_ANGLE
    if not math.isfinite(degrees):
        degrees = DEFAULT_OPENING_ANGLE
    leaves = [_leaf_symbol("window", fr, f, d["x0"], d["x1"], int(mo["toward"]), mo["hinge"], d["y"], degrees, d["thickness"])
              for d in descs if d["role"] == "operable" for mo in d["motions"] if mo["mode"] == "turn"]
    if leaves:
        out.update(leaves[0])
        if len(leaves) > 1:
            out["more"] = leaves[1:]
    if shapes:
        found = WO.plan_shapes(descs, at)
        if found:
            out["shapes"] = found
    return out


def _window_elevation(project: Any, meta: Mapping[str, Any], fr: Mapping[str, Any], lay: Mapping[str, Any], look: tuple[float, float]) -> dict[str, Any] | None:
    """The opening indication of a window for a view looking along ``look``: the line segments of every moving sash (``window_ops.elevation_parts``), the first as the
    result and the rest in ``more``, like a door of several panels. ``segments`` are 3D world points; the caller projects them."""
    try:
        descs = WO.descriptors(meta, lay, sash_thickness(project, meta, lay))
    except BadRequest:
        return None
    c, s = math.cos(fr["angle"]), math.sin(fr["angle"])
    to_world = lambda p: [fr["start"][0] + c * p[0] - s * p[1], fr["start"][1] + s * p[0] + c * p[1], fr["base"] + p[2]]      # noqa: E731
    parts = WO.elevation_parts(descs, to_world, look, fr["angle"])
    if not parts:
        return None
    one = lambda p: {"kind": "window", "toward": p["toward"], "segments": p["segments"], "form": p["form"], "sash": p["sash"]}      # noqa: E731
    return {**one(parts[0]), **({"more": [one(p) for p in parts[1:]]} if len(parts) > 1 else {})}


def _panel_compatibility(project: Any, oid: str, meta: Mapping[str, Any], values: dict[str, Any]) -> list[str]:
    """After a type or leaf-count change: a custom panel (or per-sash panel) that does not fit the new sashes is removed with a note (everything that does fit is kept),
    so a type change is never refused for a panel and never leaves one that cannot be built."""
    from . import panel_assets as PA
    if not alive(project, str(m(meta, "host", ""))):                                  # a window field of a curtain wall has no host wall: its fit is checked when it is built
        return []
    probe = {**meta, **{f"{NS}:{k}": v for k, v in values.items()}}
    notes: list[str] = []
    try:
        lay = leaf_layout(project, oid, wall_frame(project, str(m(meta, "host")))["thickness"], probe)
        PA.sash_depths(project, probe, lay)
        for d in WO.descriptors(probe, lay, None):
            rec = PA._asset_for(project, probe, d)
            if rec is not None:
                PA.place(rec, (d["x0"], d["x1"], d["z0"], d["z1"]), d["y"], lay["wall_thickness"], PA.options_of(probe), f"The panel of sash {d['id']}")
    except BadRequest as exc:
        values["panel_asset"] = None
        values["sash_overrides"] = {sid: {k: v for k, v in o.items() if k != "asset"} for sid, o in (values.get("sash_overrides") or {}).items()} or None
        values["sash_overrides"] = {k: v for k, v in (values["sash_overrides"] or {}).items() if v} or None
        notes.append(f"The custom panel was removed because it does not fit the new sashes: {exc}")
    return notes


def _panel_values(key: str, value: Any) -> dict[str, Any]:
    """The panel placement controls (``panel_assets``). The UI sends choice values as text; a script may send the number or the boolean."""
    from . import panel_assets as PA
    if key == "panel_rotation" and isinstance(value, str):
        try:
            value = int(value)
        except ValueError:
            raise BadRequest("panel_rotation must be 0, 90, 180 or 270") from None
    if key == "panel_mirror" and isinstance(value, str):
        value = {"yes": True, "no": False, "true": True, "false": False}.get(value.lower(), value)
    return PA._clean_options({key: value})


def _window_values(project: Any, oid: str, meta: Mapping[str, Any], key: str, value: Any) -> dict[str, Any]:
    """The parameters one Operation control writes. Nothing is clamped: a value outside what the type allows is refused when the window is rebuilt, with the limit named."""
    if key.startswith("grid_") or key == "panel_glazing":
        from . import glazing_grid as GG
        from .utils.spadra_helpers import MM_PER
        return GG.values(project, meta, key, value, MM_PER[project.manifest["unit"]] / 1000.0)     # a .sdrw profile is in the drawing's unit
    if key in WO.MOTION_KEYS and WO.window_type(meta) == "fixed":
        raise BadRequest("A fixed window has no moving sash", hint="Change the window's type to casement, tilt-and-turn, awning, hopper or sliding first")
    t = WO.window_type(meta)
    interior = WO.interior_of(meta)
    if key == "operation":
        new = _choice(value, WINDOW_OPERATIONS, "operation")
        values, notes = WO.apply_type(meta, new)
        kept, more = WO.clean_overrides(meta, values)
        values["sash_overrides"] = kept or None
        values["type_notes"] = ((notes + more) + _panel_compatibility(project, oid, meta, values)) or None
        if m(meta, "type") in (None, *WO.TYPE_NAMES.values()):                       # a name the person gave is theirs; only the default follows the family
            values["type"] = WO.TYPE_NAMES[new]
        return values
    if key.startswith("sash:"):
        _, sid, field = key.split(":", 2)
        if sid not in WO.sash_ids(meta):
            raise BadRequest(f"This window has no sash '{sid}'", details={"sashes": WO.sash_ids(meta)})
        if field not in ("operation", "hinge", "swing", "grid_h", "grid_v"):
            raise BadRequest(f"'{field}' is not a setting of a sash (operation, hinge, swing, grid_h, grid_v)")
        if field in ("grid_h", "grid_v"):
            from . import glazing_grid as GG
            value = None if value in (None, "") else GG.count(value, "Horizontal bars" if field == "grid_h" else "Vertical bars")
        elif field == "hinge":
            value = _choice(value, ("start", "end"), "hinge")
        elif field == "swing":
            value = 1 if _choice(value, ("left", "right"), "swing") == "left" else -1
        elif value is not None:
            value = _choice(value, tuple(WO.TYPES), "operation")
        over = {k: dict(v) for k, v in WO.overrides_of(meta).items()}
        over.setdefault(sid, {})[field] = value if value != "inherit" else None
        over[sid] = {k: v for k, v in over[sid].items() if v is not None}
        return {"sash_overrides": {k: v for k, v in over.items() if v} or None}
    if key == "interior":
        return {"interior": 1 if _choice(value, ("far", "near"), "interior side") == "far" else -1}
    if key == "hand":
        return {"hinge": WO.hinge_for_hand(_choice(value, ("left", "right"), "hand"), interior)}
    if key == "open_direction":
        return {"swing": WO.swing_for(_choice(value, ("inward", "outward"), "opening direction"), interior)}
    if key == "leaves":
        try:
            n = int(str(value).strip()) if isinstance(value, str) else int(number(value, "leaves", 1, 3))
        except ValueError:
            raise BadRequest("leaves must be a whole number from 1 to 3") from None
        if not 1 <= n <= 3:
            raise BadRequest("leaves must be a whole number from 1 to 3")
        cap = WO.MAX_LEAVES.get(t, 1)
        if n > cap:
            raise BadRequest(f"A {WO.LABELS[t].lower()} window takes at most {cap} leaves" if cap > 1 else f"A {WO.LABELS[t].lower()} window has one sash",
                             hint="Use a different family for more moving leaves")
        values = {"leaves": n}
        kept, notes = WO.clean_overrides(meta, values)
        values["sash_overrides"] = kept or None
        notes = notes + _panel_compatibility(project, oid, meta, values)
        if notes:
            values["type_notes"] = notes
        return values
    if key in ("opening_angle", "tilt_angle"):
        return {key: number(value, key.replace("_", " "), 0.5, 170)}
    if key == "opening_mode":
        if t != "tilt_turn":
            raise BadRequest("Only a tilt-and-turn sash has a turn and a tilt mode")
        return {"opening_mode": _choice(value, ("turn", "tilt"), "mode")}
    if key in ("turn_max", "tilt_max", "pivot_max"):
        lo, hi = {"turn_max": WO.TURN_RANGE, "tilt_max": WO.TILT_RANGE, "pivot_max": WO.PIVOT_RANGE}[key]
        return {key: number(value, key.replace("_", " "), lo, hi)}
    if key in ("opening_travel", "travel_limit"):
        return {key: None if value in (None, "") else _mm(value, key.replace("_", " "), 0, 20000)}
    if key == "overlap":
        return {"overlap": _mm(value, "overlap", 0, 1000)}
    if key == "active":
        return {"active": _choice(value, ("left", "right", "both"), "active leaf")}
    if key == "hung":
        return {"hung": _choice(value, ("single", "double"), "hung")}
    if key == "show_open":
        return {"show_open": value in (True, "open", "true", "1", 1)}
    if key == "open_to":
        return {"opening_angle": number(value, "opening angle", 0.5, 170), "show_open": True}
    raise BadRequest(f"'{key}' is not an editable window property")


def _window_groups(project: Any, oid: str, meta: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The window's own Properties groups: Panel / Leaf, Operation and Glazing grid. Only the controls that apply to the window's family are listed."""
    t = WO.window_type(meta)
    interior = WO.interior_of(meta)
    choice = lambda key, label, value, options: {"key": key, "label": label, "type": "choice", "value": value, "choices": [{"value": a, "label": b} for a, b in options]}      # noqa: E731
    deg = lambda key, label, value: {"key": key, "label": label, "type": "number", "unit": "°", "value": round(float(value), 6)}                                       # noqa: E731
    mm = lambda key, label, value: {"key": key, "label": label, "type": "number", "unit": "mm", "value": round(float(value) * 1000, 6)}                                   # noqa: E731
    rows: list[dict[str, Any]] = [{"key": "operation", "label": "Window type", "type": "choice", "value": t,
                                   "choices": [{"value": k, "label": WO.LABELS[k], "icon": f"window-{k}"} for k in WO.TYPES]}]
    problem = None
    descs: list[dict[str, Any]] = []
    try:
        descs = window_descriptors(project, oid, meta)
        WO.validate_state(meta, descs)
    except BadRequest as exc:
        problem = str(exc)
    operable = [d for d in descs if d["role"] == "operable"]
    rows.append({"label": "Operability", "type": "readonly", "value": "Fixed: no moving sash" if not WO.is_operable(meta) else f"Openable: {len(operable)} of {len(descs)} sashes move"})
    if problem:
        rows.append({"label": "Problem", "type": "readonly", "value": problem})
    wanted = WO.operation_rows(meta)
    first = operable[0] if operable else None
    if "interior" in wanted:
        rows.append(choice("interior", "Interior side", "far" if interior > 0 else "near", [("far", "Far face (left of the wall's path)"), ("near", "Near face (right of the wall's path)")]))
        rows.append({"label": "Reference", "type": "readonly", "value": WO.reference_note(meta)})
    if "leaves" in wanted:
        rows.append(choice("leaves", "Leaves", str(int(WO.m(meta, "leaves", 1))), [(str(i), f"{i} leaf" if i == 1 else f"{i} leaves") for i in range(1, WO.MAX_LEAVES.get(t, 1) + 1)]))
    if "hand" in wanted and int(WO.m(meta, "leaves", 1)) == 1:
        rows.append(choice("hand", "Hinge side (seen from the interior)", WO.hand_of(meta), [("left", "Left"), ("right", "Right")]))
    if t == "casement" and int(WO.m(meta, "leaves", 1)) == 1:                      # the wall-frame values the hand and direction above write (kept for scripts and older panels)
        rows.append(choice("hinge", "Hinge end (start or end of the wall)", str(WO.m(meta, "hinge", "start")), [("start", "Start"), ("end", "End")]))
        rows.append(choice("swing", "Swing side (of the wall's path)", "left" if int(WO.m(meta, "swing", 1)) > 0 else "right", [("left", "Left"), ("right", "Right")]))
    if "open_direction" in wanted:
        rows.append(choice("open_direction", "Opens", "inward" if WO.opens_inward(meta) else "outward", [("inward", "Inward (into the interior)"), ("outward", "Outward")]))
    if "opening_mode" in wanted:
        rows.append(choice("opening_mode", "Mode now (turn and tilt are exclusive)", str(WO.m(meta, "opening_mode", "turn")), [("turn", "Turn (side hinge)"), ("tilt", "Tilt (bottom hinge)")]))
    if "turn_max" in wanted:
        rows.append(deg("turn_max", "Turn limit", WO.angle_max(meta, t, "turn")))
    if "tilt_max" in wanted:
        rows.append(deg("tilt_max", "Tilt limit", WO.angle_max(meta, t, "tilt")))
    if "pivot_max" in wanted:
        rows.append(deg("pivot_max", "Opening limit", WO.angle_max(meta, t, "turn")))
    if "opening_angle" in wanted:
        rows.append(deg("opening_angle", "Opening angle" if t != "tilt_turn" else "Turn angle", float(WO.m(meta, "opening_angle", WO.default_angle(t)))))
    if "tilt_angle" in wanted:
        rows.append(deg("tilt_angle", "Tilt angle", float(WO.m(meta, "tilt_angle", WO.DEFAULT_TILT))))
    if "active" in wanted:
        rows.append(choice("active", "Moving leaf (seen from the interior)", str(WO.m(meta, "active", "right")), [("left", "Left"), ("right", "Right"), ("both", "Both")]))
    if "hung" in wanted:
        rows.append(choice("hung", "Hung", str(WO.m(meta, "hung", "single")), [("single", "Single-hung (lower sash moves)"), ("double", "Double-hung (both move)")]))
    if "overlap" in wanted:
        rows.append(mm("overlap", "Overlap of the sashes", float(WO.m(meta, "overlap", WO.DEFAULT_OVERLAP))))
    if first is not None and first["motions"] and first["motions"][0]["mode"] == "slide":
        mo = first["motions"][0]
        rows.append(mm("travel_limit", "Travel limit (most the frame allows: %.0f mm)" % (mo["max"] * 1000), float(mo["max"])))
        rows.append(mm("opening_travel", "Opening travel", float(WO.m(meta, "opening_travel", mo["max"]))))
    if "show_open" in wanted:
        rows.append(choice("show_open", "Shown in 3D", "open" if bool(WO.m(meta, "show_open", False)) else "closed", [("closed", "Closed"), ("open", "At the opening state above")]))
    if len(descs) > 1:                                                           # per-sash settings of a compound window
        for d in descs:
            fam = WO.window_type(meta)
            rows.append(choice(f"sash:{d['id']}:operation", f"Sash {d['id']} ({d['x1'] - d['x0']:.2f} × {d['z1'] - d['z0']:.2f} m)", d["operation"],
                               [("fixed", "Fixed")] + [(k, WO.LABELS[k]) for k in ((fam,) if fam not in WO.HINGED else WO.HINGED)]))
    for note in (WO.m(meta, "type_notes") or ()):
        rows.append({"label": "Changed", "type": "readonly", "value": str(note)})
    groups = [{"title": "Operation", "rows": rows}]
    from . import panel_assets as PA
    from . import glazing_grid as GG
    groups.insert(0, {"title": "Panel / Leaf", "rows": PA.rows(project, oid, meta)})
    groups.append({"title": "Glazing grid", "rows": GG.rows(project, oid, meta, descs)})
    return groups
