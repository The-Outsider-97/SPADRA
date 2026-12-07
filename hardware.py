"""Door, window and curtain-wall handles: hardware that is part of the leaf it is fitted to.

A handle is not a separate element. It is a few closed solids added to the mesh of the door, window sash or curtain-wall field that carries it, so it moves, turns
with the leaf (a door shown open, a sash tilted), is copied, mirrored, rotated, deleted and undone with its host, and needs no second thing to keep in step. The
faces it adds are the last faces of the host's mesh and their count is stored (``handle_faces``), so the 3D view can colour them in the handle's material.

Settings (on the host, ``spadra:handle_*``; a curtain wall also keeps them per field, see ``curtainwall``)

    handle_type       none (no handle), lever, knob, window_lever, cockspur, or asset (a file chosen by the person)
    handle_asset      the id of the asset in ``manifest["handle_assets"]`` when the type is asset
    handle_sides      both, interior or exterior: which face of the leaf carries a handle (a door: both by default, a window: interior)
    handle_height     height of the handle's mounting point above the bottom of the leaf, m (empty: 1.05 m on a door, the middle of the sash on a window)
    handle_edge       distance of the mounting point from the leaf's free edge, m (empty: a sensible value for the type)
    handle_direction  hinge or free: which way a lever or grip points
    handle_scale      size of the handle in percent of its drawn size (50 to 200)
    handle_material   Steel, Aluminium, Timber, Concrete (any colour the project already knows)

Handle frame (the frame a custom file is authored in, and what the generated handles use): the origin is the mounting point on the leaf's face, ``+z`` is out of the
face (the direction the handle projects), ``+x`` is the way a lever or grip points, ``y`` is up. The Modeller library in ``applications/SPADRA/library`` follows it.
A custom file keeps its own origin (it is *not* centred like a panel), and has to be closed solids; parts that touch each other are allowed, as a plate and its grip do.
"""
from __future__ import annotations

import math
from typing import Any, Mapping, Sequence

from ..tools.errors import BadRequest, NotFound
from ..tools.validation import number, text

TYPES = ("none", "lever", "knob", "window_lever", "cockspur", "asset")
LABELS = {"none": "No handle", "lever": "Lever handle", "knob": "Knob", "window_lever": "Window lever (tilt and turn)", "cockspur": "Cockspur", "asset": "Custom file"}
DOOR_TYPES = ("none", "lever", "knob", "asset")
WINDOW_TYPES = ("none", "window_lever", "cockspur", "lever", "knob", "asset")
SIDES = ("both", "interior", "exterior")
DIRECTIONS = ("hinge", "free")
MATERIALS = ("Steel", "Aluminium", "Timber", "Concrete")
KEYS = ("handle_type", "handle_asset", "handle_sides", "handle_height", "handle_edge", "handle_direction", "handle_scale", "handle_material")
DEFAULT_COLOR = "#B9C0C8"
KEY = "handle_assets"
MAX_ASSETS = 50
DOOR_HEIGHT = 1.05
DOOR_EDGE = 0.055
WINDOW_EDGE = 0.04
MIN_EDGE = 0.02
SCALE = (50.0, 200.0)

# ------------------------------------------------------------------------------------------------------------------- generated handles
Mesh = tuple[list[list[float]], list[list[int]]]


def _cyl(r: float, z0: float, z1: float, n: int = 16, cx: float = 0.0, cy: float = 0.0) -> Mesh:
    """A closed cylinder along z."""
    v = [[cx + r * math.cos(2 * math.pi * i / n), cy + r * math.sin(2 * math.pi * i / n), z] for z in (z0, z1) for i in range(n)]
    v += [[cx, cy, z0], [cx, cy, z1]]
    f: list[list[int]] = []
    for i in range(n):
        j = (i + 1) % n
        f += [[i, j, n + j], [i, n + j, n + i], [2 * n, j, i], [2 * n + 1, n + i, n + j]]
    return v, f


def _box(x0: float, x1: float, y0: float, y1: float, z0: float, z1: float) -> Mesh:
    v = [[x0, y0, z0], [x1, y0, z0], [x1, y1, z0], [x0, y1, z0], [x0, y0, z1], [x1, y0, z1], [x1, y1, z1], [x0, y1, z1]]
    f = [[0, 3, 2], [0, 2, 1], [4, 5, 6], [4, 6, 7], [0, 1, 5], [0, 5, 4], [2, 3, 7], [2, 7, 6], [0, 4, 7], [0, 7, 3], [1, 2, 6], [1, 6, 5]]
    return v, f


def _lathe(profile: Sequence[tuple[float, float]], n: int = 16) -> Mesh:
    """A solid turned about the z axis from ``(radius, z)`` points listed from the bottom to the top; the first and last may have radius 0 to close the ends."""
    v: list[list[float]] = []
    rings: list[list[int]] = []
    for r, z in profile:
        if r <= 1e-12:
            rings.append([len(v)])
            v.append([0.0, 0.0, z])
        else:
            rings.append(list(range(len(v), len(v) + n)))
            v += [[r * math.cos(2 * math.pi * i / n), r * math.sin(2 * math.pi * i / n), z] for i in range(n)]
    f: list[list[int]] = []
    for a, b in zip(rings, rings[1:]):
        for i in range(n):
            j = (i + 1) % n
            if len(a) == 1:
                f.append([a[0], b[j], b[i]])
            elif len(b) == 1:
                f.append([a[i], a[j], b[0]])
            else:
                f += [[a[i], a[j], b[j]], [a[i], b[j], b[i]]]
    for ring, up in ((rings[0], False), (rings[-1], True)):
        if len(ring) > 1:
            c = len(v)
            v.append([0.0, 0.0, v[ring[0]][2]])
            for i in range(n):
                j = (i + 1) % n
                f.append([c, ring[i], ring[j]] if up else [c, ring[j], ring[i]])
    return v, f


def _join(parts: Sequence[Mesh]) -> Mesh:
    verts: list[list[float]] = []
    faces: list[list[int]] = []
    for pv, pf in parts:
        base = len(verts)
        verts += pv
        faces += [[a + base, b + base, c + base] for a, b, c in pf]
    return verts, faces


def generated(kind: str) -> Mesh:
    """The drawn handles in the handle frame (metres): origin on the leaf face at the mounting point, +z out of the face, +x the way it points."""
    if kind == "lever":                                                       # round rose, a neck and a flat lever 140 mm long
        return _join([_cyl(0.027, 0.0, 0.008, 24), _cyl(0.009, 0.008, 0.046, 12), _box(-0.027, 0.121, -0.009, 0.009, 0.046, 0.064)])
    if kind == "knob":                                                        # rose, neck and a turned ball 56 mm across, in one turned solid
        r, z0 = 0.028, 0.0462
        ball = [(r * math.cos(math.radians(a)), z0 + r + r * math.sin(math.radians(a))) for a in range(-70, 71, 20)]
        return _lathe([(0.0, 0.0), (0.032, 0.0), (0.032, 0.007), (0.009, 0.007), (0.009, z0), *ball, (0.0, z0 + 2 * r)], 20)
    if kind == "window_lever":                                                # a plate, a hub and a flat grip 110 mm long
        return _join([_box(-0.07, 0.07, -0.018, 0.018, 0.0, 0.005), _cyl(0.014, 0.005, 0.036, 16), _box(-0.014, 0.095, -0.0085, 0.0085, 0.036, 0.053)])
    if kind == "cockspur":                                                    # a back plate with a lifted thumb piece
        return _join([_box(-0.066, 0.054, -0.012, 0.012, 0.0, 0.005), _box(-0.012, 0.012, -0.012, 0.012, 0.005, 0.035), _box(-0.012, 0.044, -0.007, 0.007, 0.035, 0.043)])
    raise BadRequest(f"There is no drawn handle of type '{kind}'")


# ------------------------------------------------------------------------------------------------------------------------ the assets
def _store(project: Any) -> dict[str, dict[str, Any]]:
    return project.manifest.setdefault(KEY, {})


def asset(project: Any, aid: Any) -> dict[str, Any] | None:
    return _store(project).get(str(aid)) if aid else None


def add_asset(project: Any, raw: bytes, name: str) -> dict[str, Any]:
    """Validate and store a handle file (the same bytes reuse the asset they already are). A refused file changes nothing."""
    from . import panel_assets as PA
    rec = PA.read(raw, name, keep_origin=True)
    for existing in _store(project).values():
        if existing["source"]["sha256"] == rec["source"]["sha256"]:
            return existing
    if len(_store(project)) >= MAX_ASSETS:
        raise BadRequest(f"A project holds at most {MAX_ASSETS} handle files", hint="Remove the ones that are not used")
    aid = "ha-" + rec["source"]["sha256"][:12]
    label = str(name).replace("\\", "/").rsplit("/", 1)[-1].rsplit(".", 1)[0][:80] or "Handle"
    rec = {**rec, "id": aid, "revision": 1, "name": label}
    _store(project)[aid] = rec
    return rec


def inspect(raw: bytes, name: str) -> dict[str, Any]:
    """What a handle file is, without storing it: size, triangles, warnings. Raises ``BadRequest`` when it cannot be used."""
    from . import panel_assets as PA
    rec = PA.read(raw, name, keep_origin=True)
    lo, hi = rec["lo"], rec["hi"]
    notes = list(rec["warnings"])
    if lo[2] < -1e-4 or hi[2] <= 1e-4:
        notes.append("The handle should stand on the plane z = 0 and project toward +z (out of the leaf's face); this one does not, so it may sit inside the leaf or point inward")
    return {"valid": True, "size_mm": [round(c * 1000, 1) for c in rec["size"]], "triangles": rec["counts"]["triangles"], "warnings": notes, "origin_mm": [0, 0, 0]}


def prune(project: Any, used: set[str]) -> list[str]:
    gone = [a for a in _store(project) if a not in used]
    for a in gone:
        del _store(project)[a]
    return gone


# --------------------------------------------------------------------------------------------------------------------------- settings
def _k(key: str) -> str:
    return f"spadra:{key}"


def settings(meta: Mapping[str, Any], door: bool, source: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """The handle settings of a host, with the defaults filled in. ``source`` is a dict of bare keys (a curtain wall's field), else the metadata is read."""
    get = (lambda k: source.get(k)) if source is not None else (lambda k: meta.get(_k(k)))
    kind = str(get("handle_type") or "none")
    if kind not in TYPES:
        kind = "none"
    h = get("handle_height")
    e = get("handle_edge")
    return {"type": kind, "asset": get("handle_asset") or None, "sides": str(get("handle_sides") or ("both" if door else "interior")), "height": float(h) if h not in (None, "") else None,
            "edge": float(e) if e not in (None, "") else None, "direction": str(get("handle_direction") or "hinge"), "scale": float(get("handle_scale") or 100.0) / 100.0,
            "material": str(get("handle_material") or "Steel")}


def active(st: Mapping[str, Any]) -> bool:
    return st["type"] != "none"


def default_type(door: bool) -> str:
    return "lever" if door else "window_lever"


def validate(key: str, value: Any) -> Any:
    """The stored value of one handle setting; raises ``BadRequest`` with what is allowed. Lengths come in mm and are stored in metres."""
    if key == "handle_type":
        v = str(value or "none")
        if v not in TYPES:
            raise BadRequest(f"A handle is one of: {', '.join(TYPES)}")
        return v
    if key == "handle_sides":
        v = str(value)
        if v not in SIDES:
            raise BadRequest(f"handle_sides is one of: {', '.join(SIDES)}")
        return v
    if key == "handle_direction":
        v = str(value)
        if v not in DIRECTIONS:
            raise BadRequest(f"handle_direction is one of: {', '.join(DIRECTIONS)}")
        return v
    if key == "handle_material":
        v = str(value)
        if v not in MATERIALS:
            raise BadRequest(f"handle_material is one of: {', '.join(MATERIALS)}")
        return v
    if key in ("handle_height", "handle_edge"):
        if value in (None, ""):
            return None
        mm = number(value, key.replace("_", " "), MIN_EDGE * 1000 if key == "handle_edge" else 0.0, 5000.0)
        return mm / 1000.0
    if key == "handle_scale":
        return number(value, "handle size", SCALE[0], SCALE[1])
    if key == "handle_asset":
        return str(value) if value else None
    raise BadRequest(f"'{key}' is not a handle setting")


def check_asset(project: Any, st: Mapping[str, Any]) -> None:
    if st["type"] == "asset" and not asset(project, st["asset"]):
        raise BadRequest("Choose a handle file first", hint="Use Browse on the Handle group, or pick a handle type from the list")


def colour(project: Any, st: Mapping[str, Any]) -> str:
    from . import elements as E
    return project.manifest.get("material_colors", {}).get(st["material"]) or E.MATERIAL_COLORS.get(st["material"]) or DEFAULT_COLOR


# ---------------------------------------------------------------------------------------------------------------------------- geometry
def local_mesh(project: Any, st: Mapping[str, Any]) -> Mesh:
    """The handle in its own frame, scaled."""
    if st["type"] == "asset":
        from . import panel_assets as PA
        rec = asset(project, st["asset"])
        if rec is None:
            raise BadRequest("The handle file is missing from this project", hint="Choose the file again, or pick a handle type from the list")
        verts, faces = PA.mesh_of(rec)
        verts = [list(v) for v in verts]
        faces = [list(f) for f in faces]
    else:
        verts, faces = generated(st["type"])
    k = st["scale"]
    return [[c * k for c in v] for v in verts], faces


def mounted(local: Mesh, at: Sequence[float], normal: int, point: int, to_host: Any = None) -> Mesh:
    """The handle placed in the host's frame: mounting point ``at`` (x along the wall, y across it, z up), projecting along ``normal`` (+1 / -1 along y), its lever pointing
    along ``point`` (+1 / -1 along x). Winding is turned back when the placement is a mirror image, so faces still look out."""
    verts, faces = local
    sx = 1 if point > 0 else -1                                      # x_local -> X*sx, y_local -> Z, z_local -> Y*normal
    out = []
    for x, y, z in verts:
        p = [at[0] + sx * x, at[1] + normal * z, at[2] + y]
        out.append(to_host(p) if to_host else p)
    mirror = sx * normal > 0                                         # the determinant of [[sx,0,0],[0,0,n],[0,1,0]] is -sx*n: a mirror image turns the faces round
    return out, ([[a, c, b] for a, b, c in faces] if mirror else [list(f) for f in faces])


def point_sign(st: Mapping[str, Any], free_sign: int) -> int:
    """+1 / -1 along x for a lever: toward the hinge side (away from the free edge) or toward the free edge. ``free_sign`` is the direction from the hinge to the free edge."""
    return -free_sign if st["direction"] == "hinge" else free_sign


def faces_of(st: Mapping[str, Any], interior: int, thickness: float, y_leaf: float) -> list[tuple[float, int]]:
    """Which faces carry a handle: a list of (y of the face, outward direction along y). ``interior`` is +1 / -1 along y toward the room."""
    out = []
    if st["sides"] in ("both", "interior"):
        out.append((y_leaf + interior * thickness / 2, interior))
    if st["sides"] in ("both", "exterior"):
        out.append((y_leaf - interior * thickness / 2, -interior))
    return out


def door_parts(project: Any, meta: Mapping[str, Any], st: Mapping[str, Any], *, free_x: float, hinge_x: float, y_leaf: float, thickness: float, bottom: float,
               interior: int, to_host: Any = None) -> list[Mesh]:
    """The handles of one door leaf: the mesh of each face that carries one, in the host's frame (``to_host`` maps wall coordinates into the mesh's own frame)."""
    local = local_mesh(project, st)
    edge = st["edge"] if st["edge"] is not None else DOOR_EDGE * (st["scale"] if st["type"] != "asset" else 1.0)
    height = st["height"] if st["height"] is not None else DOOR_HEIGHT
    free_sign = 1 if free_x > hinge_x else -1
    x = free_x - free_sign * edge
    parts = []
    for y, normal in faces_of(st, interior, thickness, y_leaf):
        parts.append(mounted(local, (x, y, bottom + height), normal, point_sign(st, free_sign), to_host))
    return parts


def sash_parts(project: Any, st: Mapping[str, Any], d: Mapping[str, Any], interior: int, centre_x: float) -> list[Mesh]:
    """The handles of one window sash (a descriptor of ``window_ops``), in the wall's frame, to be moved with the sash by its own motion."""
    if d["role"] != "operable" or not d["motions"]:
        return []
    local = local_mesh(project, st)
    scale = st["scale"] if st["type"] != "asset" else 1.0
    edge = st["edge"] if st["edge"] is not None else WINDOW_EDGE * scale
    x0, x1, z0, z1, y, th = (d[k] for k in ("x0", "x1", "z0", "z1", "y", "thickness"))
    motion = d["motions"][0]
    op = d["operation"]
    if motion["mode"] == "slide":
        if op == "sliding_v":                                           # on the meeting rail: the lower sash's top edge, the upper sash's bottom edge
            low = motion.get("sign", 1) > 0
            at_x, at_z, free_sign = (x0 + x1) / 2, (z1 - edge if low else z0 + edge), 1
        else:
            toward_end = motion.get("toward_x", 1) > 0
            at_x, at_z, free_sign = (x1 - edge if toward_end else x0 + edge), (z0 + z1) / 2, 1 if toward_end else -1
    elif motion["mode"] == "turn" and "free_x" in motion:
        hinge_x = x0 if motion.get("hinge", "start") == "start" else x1
        free_sign = 1 if motion["free_x"] > hinge_x else -1
        at_x, at_z = motion["free_x"] - free_sign * edge, (z0 + z1) / 2
    else:                                                               # a tilting sash (awning, hopper): the handle is on its free horizontal edge
        top = motion.get("free_edge") == "top"
        at_x, at_z, free_sign = (x0 + x1) / 2, (z1 - edge if top else z0 + edge), 1
    if st["height"] is not None:
        at_z = z0 + st["height"]
    parts = []
    for yy, normal in faces_of(st, interior, th, y):
        parts.append(mounted(local, (at_x, yy, at_z), normal, point_sign(st, free_sign)))
    return parts


# ----------------------------------------------------------------------------------------------------------------------------- rows
def rows(project: Any, oid: str, meta: Mapping[str, Any], door: bool, *, prefix: str = "", source: Mapping[str, Any] | None = None) -> list[dict[str, Any]]:
    """The Properties of a handle. ``prefix`` and ``source`` serve a curtain wall's field (its keys are ``panel:col:row:handle_type``)."""
    st = settings(meta, door, source)
    choices = lambda values, labels: [{"value": v, "label": labels.get(v, v.capitalize())} for v in values]                          # noqa: E731
    types = DOOR_TYPES if door else WINDOW_TYPES
    out: list[dict[str, Any]] = [{"key": prefix + "handle_type", "label": "Handle", "type": "choice", "value": st["type"], "choices": choices(types, LABELS)}]
    if not active(st):
        return out
    if int(meta.get("spadra:handle_faces") or 0) == 0 and meta.get("spadra:category") in ("door", "window"):
        out.append({"label": "Note", "type": "readonly", "value": "Nothing carries this handle yet: a fixed window has no sash, and a sliding leaf takes no hinged handle. Change the window's type, or remove the handle."})
    if st["type"] == "asset":
        rec = asset(project, st["asset"])
        out.append({"key": prefix + "handle_asset", "label": "Handle file", "type": "handle_asset", "value": st["asset"] or "",
                    "panel": {"state": "asset" if rec else "generated", "id": st["asset"], "asset": ({"id": rec["id"], "name": rec["name"], "revision": rec["revision"], "size_mm": [round(c * 1000, 1) for c in rec["size"]], "warnings": rec["warnings"]} if rec else None)},
                    "text": f"{rec['name']} · {' × '.join(str(round(c * 1000)) for c in rec['size'])} mm" if rec else "No file chosen: choose a .sgeo handle", "actions": ["browse", "remove"] if rec else ["browse"]})
    out.append({"key": prefix + "handle_sides", "label": "Fitted on", "type": "choice", "value": st["sides"], "choices": choices(SIDES, {"both": "Both faces", "interior": "Interior face", "exterior": "Exterior face"})})
    out.append({"key": prefix + "handle_height", "label": "Height above the bottom of the leaf" + ("" if st["height"] is not None else " (automatic)"), "type": "number", "unit": "mm",
                "value": round((st["height"] if st["height"] is not None else (DOOR_HEIGHT if door else 0.0)) * 1000, 3) if (st["height"] is not None or door) else None})
    out.append({"key": prefix + "handle_edge", "label": "Distance from the free edge", "type": "number", "unit": "mm",
                "value": round((st["edge"] if st["edge"] is not None else (DOOR_EDGE if door else WINDOW_EDGE)) * 1000, 3)})
    out.append({"key": prefix + "handle_direction", "label": "Lever points toward", "type": "choice", "value": st["direction"], "choices": choices(DIRECTIONS, {"hinge": "The hinge side", "free": "The free edge"})})
    out.append({"key": prefix + "handle_scale", "label": "Size", "type": "number", "unit": "%", "value": round(st["scale"] * 100, 3)})
    out.append({"key": prefix + "handle_material", "label": "Handle material", "type": "choice", "value": st["material"], "choices": choices(MATERIALS, {})})
    return out


# --------------------------------------------------------------------------------------------------------------------------- commands
def _targets(project: Any, p: Mapping[str, Any]) -> list[str]:
    from . import elements as E
    ids = p.get("ids") if p.get("ids") is not None else [p.get("id")]
    if not isinstance(ids, list) or not ids:
        raise BadRequest("Name the doors, windows or curtain walls: ids must be a list of element ids")
    out = []
    for raw in ids:
        oid = text(raw, "id", 80)
        if not E.alive(project, oid):
            raise NotFound(f"Element {oid} does not exist")
        if E.category(project, oid) not in ("door", "window", "curtainwall"):
            raise BadRequest(f"{project.model.get(oid)['name']} is not a door, a window or a curtain wall", hint="A handle is fitted to a door, a window or a curtain wall")
        out.append(oid)
    return out


def _key(p: Mapping[str, Any], key: str) -> str:
    """The property key of a setting: a curtain wall's field (``col`` and ``row``) has it under ``panel:col:row:``, any other host under its own name."""
    if p.get("col") is not None or p.get("row") is not None:
        return f"panel:{int(p.get('col', -1))}:{int(p.get('row', -1))}:{key}"
    return key


def add(project: Any, p: Mapping[str, Any]) -> dict[str, Any]:
    """Fit a handle to ``ids`` (doors, windows or curtain walls; for a curtain wall ``col`` and ``row`` name one field, else every door and window field gets it). ``type`` (lever,
    knob, window_lever, cockspur, asset; a door gets a lever and a window a window lever when it is left out), ``sides``, ``height`` and ``edge`` (mm), ``direction``,
    ``scale`` (percent), ``material``; ``data`` (a base64 .sgeo) and ``name`` give a custom handle."""
    from . import elements as E
    from .interop import decode
    ids = _targets(project, p)
    asset_id = None
    if p.get("data"):
        asset_id = add_asset(project, decode(p["data"], label="handle file"), text(p.get("name") or "handle.sgeo", "name", 120))["id"]
    elif p.get("asset"):
        asset_id = text(p["asset"], "asset", 80)
        if not asset(project, asset_id):
            raise NotFound(f"There is no handle file {asset_id} in this project")
    done = []
    for oid in ids:
        cat = E.category(project, oid)
        if cat == "curtainwall":                                                  # a field's own type decides; the wall as a whole starts with a lever (a door takes it, a window takes it too)
            from . import curtainwall as CW
            is_door = p.get("col") is None or CW.cell_type(E.meta_of(project, oid), f"{int(p.get('col', -1))},{int(p.get('row', -1))}") == "Door"
        else:
            is_door = cat == "door"
        kind = "asset" if asset_id else str(p.get("type") or ("lever" if cat == "curtainwall" and p.get("col") is None else default_type(is_door)))
        if cat != "curtainwall" and kind != "none" and kind not in (DOOR_TYPES if cat == "door" else WINDOW_TYPES):
            raise BadRequest(f"A {cat} cannot have a '{kind}' handle", hint="Doors take " + ", ".join(DOOR_TYPES[1:]) + "; windows take " + ", ".join(WINDOW_TYPES[1:]))
        if asset_id:                                                              # choosing the file makes the type 'asset' (the type alone would be built before it has a file)
            E.set_property(project, oid, _key(p, "handle_asset"), asset_id)
        else:
            E.set_property(project, oid, _key(p, "handle_type"), kind)
        for given, key in (("sides", "handle_sides"), ("height", "handle_height"), ("edge", "handle_edge"), ("direction", "handle_direction"), ("scale", "handle_scale"), ("material", "handle_material")):
            if p.get(given) is not None:
                E.set_property(project, oid, _key(p, key), p[given])
        done.append(oid)
    bare = [oid for oid in done if E.category(project, oid) in ("door", "window") and kind != "none" and not int(E.m(E.meta_of(project, oid), "handle_faces", 0) or 0)]
    return {"ids": done, "type": "asset" if asset_id else str(p.get("type") or "default"),
            "not_drawn": bare, "note": ("No handle is drawn on " + ", ".join(project.model.get(o)["name"] for o in bare) + ": a fixed window has no sash to carry it.") if bare else ""}


def remove(project: Any, p: Mapping[str, Any]) -> dict[str, Any]:
    """Take the handle off ``ids`` (a curtain wall's field when ``col`` and ``row`` are given). Its size, height and the like stay, so fitting a handle again brings the same choices back;
    a handle file nothing else uses leaves the project."""
    from . import elements as E
    ids = _targets(project, p)
    for oid in ids:
        E.set_property(project, oid, _key(p, "handle_type"), "none")
        E.set_property(project, oid, _key(p, "handle_asset"), None)                 # the other settings stay (fitting a handle again brings them back); a file nobody uses does not
    prune(project, used_assets(project))
    return {"ids": ids}


def used_assets(project: Any) -> set[str]:
    """The handle files some element still uses."""
    from . import elements as E
    used: set[str] = set()
    for oid in E.element_ids(project):
        meta = E.meta_of(project, oid)
        for key, value in meta.items():
            if key.endswith("handle_asset") and value:
                used.add(str(value))
        panels = E.m(meta, "panels")
        if isinstance(panels, Mapping):                                    # a curtain wall's fields: "panel:col:row:handle_asset"
            used.update(str(v) for k, v in panels.items() if str(k).endswith("handle_asset") and v)
    return used
