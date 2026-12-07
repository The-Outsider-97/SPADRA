"""Window operation: the seven types, their sashes, and ONE canonical description of how each sash moves.

Every view of a window's opening behaviour is derived from the same *descriptors* made here, and from the same transform (``motion_matrix``):

* the 3D solid is baked from the sash geometry moved by that matrix (``elements._place_opening``),
* the plan symbol draws the sash's footprint moved by that matrix (``plan_shapes``),
* the section / elevation symbol is built from the hinge edge, the free edge and the matrix (``elevation_parts``).

Nothing here reads the viewer: a view only supplies ``to_world`` (wall-local -> world) and the direction it looks.

Frame of the descriptors (the wall's own frame, metres)
    x runs along the wall from its start, y across it (+ toward the *far / left-hand* face of the wall's directed path, the side ``swing = +1``
    opens to), z up from the wall's base. ``interior`` (+1 or -1) says which face is the room side; hand and in/out are always read from the interior:
    standing on the interior face and looking at the window, *left* and *right* are the viewer's. For ``interior = +1`` the viewer's right is toward the wall's start.
    Sashes in a row are numbered ``s1, s2 ...`` from the viewer's left to the viewer's right (so ids survive a flip of the wall); stacked sashes from the top.

Types (the seven families)
    fixed        no moving sash
    casement     vertical side hinge; ``swing`` inward / outward; one leaf, or a pair
    tilt_turn    one sash, two exclusive modes: turn (side hinge, inward) and tilt (bottom hinge, top falls inward)
    awning       top hinge, the bottom edge projects outward
    hopper       bottom hinge, the top edge falls inward
    sliding_h    leaves on parallel tracks, travel along x; one leaf or both active
    sliding_v    hung sashes on parallel tracks, travel along z; single- or double-hung

Defaults are modelling defaults, not certified product or regulatory values.
"""
from __future__ import annotations

import math
from typing import Any, Callable, Iterable, Mapping, Sequence

from ..tools.errors import BadRequest

NS = "spadra"
TYPES = ("fixed", "casement", "tilt_turn", "awning", "hopper", "sliding_h", "sliding_v")
TYPE_NAMES = {"fixed": "Fixed Window", "casement": "Casement Window", "tilt_turn": "Tilt-and-Turn Window", "awning": "Awning Window", "hopper": "Hopper Window",
              "sliding_h": "Horizontal Sliding Window", "sliding_v": "Vertical Sliding Window"}
LABELS = {"fixed": "Fixed / picture", "casement": "Casement (side-hung)", "tilt_turn": "Tilt-and-turn", "awning": "Awning (top-hung)", "hopper": "Hopper (bottom-hung)",
          "sliding_h": "Horizontal sliding", "sliding_v": "Vertical sliding (hung sash)"}
OPERABLE_ROLES = ("fixed", "operable")
MOTION_MODES = ("turn", "tilt", "slide")
TURN_RANGE = (5.0, 170.0)         # degrees: a leaf folded flat against the wall is not a swing (the door limits)
TILT_RANGE = (1.0, 45.0)
PIVOT_RANGE = (5.0, 85.0)         # awning and hopper
DEFAULT_TURN, DEFAULT_TILT, DEFAULT_PIVOT = 90.0, 15.0, 30.0
MIN_SASH = 0.05                   # m: a sash smaller than this is not a sash
DEFAULT_OVERLAP = 0.04            # m: where two sliding sashes pass each other / the meeting rails of a hung window
SLIDE_GAP = 0.02                  # m between two tracks (the same as a sliding door's)
MAX_LEAVES = {"casement": 2, "tilt_turn": 2, "awning": 3, "hopper": 3}
HINGED = ("casement", "tilt_turn", "awning", "hopper")
OVERRIDE_FIELDS = ("operation", "hinge", "swing", "asset", "grid")
IDENTITY = [1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0]


def m(meta: Mapping[str, Any], key: str, default: Any = None) -> Any:
    v = meta.get(f"{NS}:{key}")
    return default if v is None else v                                     # a cleared parameter is stored as null: it is the default again


def finite(value: Any, label: str) -> float:
    try:
        v = float(value)
    except (TypeError, ValueError):
        raise BadRequest(f"The window's {label} is not a number") from None
    if not math.isfinite(v):
        raise BadRequest(f"The window's {label} is not a finite number", hint="Set it again in the Operation group")
    return v


# ---------------------------------------------------------------------------------------------------------------------- types and hands
def window_type(meta: Mapping[str, Any]) -> str:
    """The operation family. A window saved before the seven families existed has ``fixed`` or ``casement``: both are families, so it reads unchanged."""
    t = str(m(meta, "operation", "fixed"))
    if t not in TYPES:
        raise BadRequest(f"'{t}' is not a window type", details={"types": list(TYPES)})
    return t


def interior_of(meta: Mapping[str, Any]) -> int:
    return -1 if int(m(meta, "interior", 1)) < 0 else 1


def side_to_end(side: str, interior: int) -> str:
    """The wall end ('start' / 'end') that the viewer's ``side`` ('left' / 'right') is on, standing on the interior face. For interior +1 the viewer faces -y, so right is -x."""
    right_is_start = interior > 0
    return "start" if (side == "right") == right_is_start else "end"


def end_to_side(end: str, interior: int) -> str:
    return "right" if side_to_end("right", interior) == end else "left"


def hand_of(meta: Mapping[str, Any]) -> str:
    """'left' or 'right': which jamb the (first) hinge is on, seen from the interior."""
    return end_to_side(str(m(meta, "hinge", "start")), interior_of(meta))


def opens_inward(meta: Mapping[str, Any]) -> bool:
    return int(m(meta, "swing", 1)) == interior_of(meta)


def hinge_for_hand(hand: str, interior: int) -> str:
    if hand not in ("left", "right"):
        raise BadRequest("The hand is 'left' or 'right', seen from the interior")
    return side_to_end(hand, interior)


def swing_for(direction: str, interior: int) -> int:
    if direction not in ("inward", "outward"):
        raise BadRequest("The opening direction is 'inward' or 'outward'")
    return interior if direction == "inward" else -interior


def turn_sign(hinge: str, swing: int) -> int:
    """+1 when a counter-clockwise turn (seen from above) opens a vertically hinged leaf toward its swing side (the same rule as a door, ``door_swing.turn_sign``)."""
    return (1 if swing >= 0 else -1) * (1 if hinge == "start" else -1)


# ---------------------------------------------------------------------------------------------------------------------- layout
def _row(ids_from_viewer_left: Sequence[str], interior: int) -> list[tuple[str, int]]:
    """(id, x-order index) with the viewer's left-most first; the x order runs from the wall's start."""
    n = len(ids_from_viewer_left)
    # viewer-left is toward +x when interior > 0 (the viewer's right is toward the start), toward -x otherwise
    return [(sid, (n - 1 - i) if interior > 0 else i) for i, sid in enumerate(ids_from_viewer_left)]


def layout(meta: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The sashes the type gives the window, before any per-sash override: id, rectangle as fractions of the clear opening (u along x, v up), role, operation."""
    t, interior = window_type(meta), interior_of(meta)
    hinge, swing = str(m(meta, "hinge", "start")), int(m(meta, "swing", 1))
    leaves = int(m(meta, "leaves", 1))
    out: list[dict[str, Any]] = []
    if t == "fixed":
        out.append({"id": "s1", "u": (0.0, 1.0), "v": (0.0, 1.0), "role": "fixed", "operation": "fixed"})
    elif t in ("casement", "tilt_turn", "awning", "hopper"):
        n = max(1, min(leaves, MAX_LEAVES[t]))
        ids = [f"s{i + 1}" for i in range(n)]
        for sid, k in _row(ids, interior):
            u = (k / n, (k + 1) / n)
            if t in ("casement", "tilt_turn") and n == 2:                 # a pair: each leaf hinged on its own outer jamb, seen from the interior
                h = side_to_end("left" if sid == "s1" else "right", interior)
            else:
                h = hinge
            out.append({"id": sid, "u": u, "v": (0.0, 1.0), "role": "operable", "operation": t, "hinge": h, "swing": interior if t == "tilt_turn" else swing})
    elif t == "sliding_h":
        o = max(0.0, finite(m(meta, "overlap", DEFAULT_OVERLAP), "overlap"))
        active = str(m(meta, "active", "right"))
        if active not in ("left", "right", "both"):
            raise BadRequest("Active leaf is 'left', 'right' or 'both'")
        half = 0.5                                                          # in u: the leaves share a stile of ``overlap`` (set in descriptors, which knows the width)
        for sid, k in _row(["s1", "s2"], interior):
            side = "left" if sid == "s1" else "right"
            out.append({"id": sid, "u": (0.0, half) if k == 0 else (half, 1.0), "v": (0.0, 1.0), "side": side,
                        "role": "operable" if active in (side, "both") else "fixed", "operation": "sliding_h" if active in (side, "both") else "fixed", "overlap": o})
    elif t == "sliding_v":
        o = max(0.0, finite(m(meta, "overlap", DEFAULT_OVERLAP), "overlap"))
        double = str(m(meta, "hung", "single")) == "double"
        out.append({"id": "s1", "u": (0.0, 1.0), "v": (0.5, 1.0), "role": "operable" if double else "fixed", "operation": "sliding_v" if double else "fixed", "overlap": o, "position": "upper"})
        out.append({"id": "s2", "u": (0.0, 1.0), "v": (0.0, 0.5), "role": "operable", "operation": "sliding_v", "overlap": o, "position": "lower"})
    return out


# the controls that only mean something when a sash can move
MOTION_KEYS = ("hand", "open_direction", "opening_angle", "tilt_angle", "opening_mode", "turn_max", "tilt_max", "pivot_max", "opening_travel", "travel_limit", "overlap", "active",
               "hung", "open_to")


def overrides_of(meta: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    raw = m(meta, "sash_overrides") or {}
    return {str(k): dict(v) for k, v in raw.items() if isinstance(v, Mapping)} if isinstance(raw, Mapping) else {}


def sash_ids(meta: Mapping[str, Any]) -> list[str]:
    return [s["id"] for s in layout(meta)]


def _apply_override(sash: dict[str, Any], ov: Mapping[str, Any], family: str) -> dict[str, Any]:
    out = dict(sash)
    op = ov.get("operation")
    if op is not None:
        allowed = {"fixed", family} | (set(HINGED) if family in HINGED else set())
        if op not in allowed:
            raise BadRequest(f"A sash of a {LABELS.get(family, family).lower()} window can be {', '.join(sorted(allowed))}, not '{op}'",
                             hint="Change the window's type to give it another kind of motion")
        out["operation"] = op
        out["role"] = "fixed" if op == "fixed" else "operable"
    for k in ("hinge", "swing"):
        if ov.get(k) is not None:
            out[k] = ov[k]
    return out


# ---------------------------------------------------------------------------------------------------------------------- limits and state
def default_angle(op: str) -> float:
    return {"awning": DEFAULT_PIVOT, "hopper": DEFAULT_PIVOT}.get(op, DEFAULT_TURN)


def angle_range(op: str, mode: str) -> tuple[float, float]:
    if mode == "tilt":
        return TILT_RANGE
    return PIVOT_RANGE if op in ("awning", "hopper") else TURN_RANGE


def angle_max(meta: Mapping[str, Any], op: str, mode: str) -> float:
    """The greatest angle this sash may be opened to: the type's range, lowered by the window's own limit (``turn_max``, ``tilt_max``, ``pivot_max``)."""
    lo, hi = angle_range(op, mode)
    key = "tilt_max" if mode == "tilt" else ("pivot_max" if op in ("awning", "hopper") else "turn_max")
    limit = m(meta, key)
    return hi if limit is None else min(hi, finite(limit, key.replace("_", " ")))


def rotation_matrix(origin: Sequence[float], axis: Sequence[float], radians: float) -> list[float]:
    """Row-major 4x4: a turn of ``radians`` about the line through ``origin`` along the unit ``axis`` (Rodrigues)."""
    ax, ay, az = axis
    n = math.sqrt(ax * ax + ay * ay + az * az)
    if n < 1e-12:
        raise BadRequest("A motion needs an axis")
    ax, ay, az = ax / n, ay / n, az / n
    c, s = math.cos(radians), math.sin(radians)
    k = 1 - c
    r = [[c + ax * ax * k, ax * ay * k - az * s, ax * az * k + ay * s],
         [ay * ax * k + az * s, c + ay * ay * k, ay * az * k - ax * s],
         [az * ax * k - ay * s, az * ay * k + ax * s, c + az * az * k]]
    t = [origin[i] - sum(r[i][j] * origin[j] for j in range(3)) for i in range(3)]
    return [r[0][0], r[0][1], r[0][2], t[0], r[1][0], r[1][1], r[1][2], t[1], r[2][0], r[2][1], r[2][2], t[2], 0.0, 0.0, 0.0, 1.0]


def translation_matrix(axis: Sequence[float], distance: float) -> list[float]:
    ax, ay, az = axis
    n = math.sqrt(ax * ax + ay * ay + az * az) or 1.0
    return [1.0, 0.0, 0.0, ax / n * distance, 0.0, 1.0, 0.0, ay / n * distance, 0.0, 0.0, 1.0, az / n * distance, 0.0, 0.0, 0.0, 1.0]


def motion_matrix(motion: Mapping[str, Any], value: float) -> list[float]:
    """The transform of a sash at ``value`` (degrees for a rotation, metres for a slide) along ``motion``. The one function every view uses."""
    if motion["kind"] == "rotate":
        return rotation_matrix(motion["origin"], motion["axis"], math.radians(motion["sign"] * value))
    return translation_matrix(motion["axis"], motion["sign"] * value)


def apply(matrix: Sequence[float], p: Sequence[float]) -> list[float]:
    return [matrix[4 * i] * p[0] + matrix[4 * i + 1] * p[1] + matrix[4 * i + 2] * p[2] + matrix[4 * i + 3] for i in range(3)]


def _free_motion(op: str, sash: Mapping[str, Any], mode: str, interior: int, y: float, t: float, x0: float, x1: float, z0: float, z1: float) -> dict[str, Any]:
    """One motion of a sash at its rectangle; the pivot lies on the sash's face toward the side it opens to, so the leaf turns away from the frame."""
    if mode == "turn":
        hinge, swing = str(sash.get("hinge", "start")), int(sash.get("swing", 1))
        hx = x0 if hinge == "start" else x1
        return {"mode": "turn", "kind": "rotate", "origin": [hx, y + swing * t / 2, 0.0], "axis": [0.0, 0.0, 1.0], "sign": turn_sign(hinge, swing), "unit": "deg",
                "hinge": hinge, "toward": swing, "free_x": x1 if hinge == "start" else x0}
    if mode == "tilt":
        top_free = op in ("tilt_turn", "hopper")                           # bottom hinge: the top edge is free and falls inward
        toward = interior if top_free else -interior                       # an awning's bottom edge goes outward
        sign = -toward if top_free else toward
        return {"mode": "tilt", "kind": "rotate", "origin": [(x0 + x1) / 2, y + toward * t / 2, z0 if top_free else z1], "axis": [1.0, 0.0, 0.0], "sign": sign, "unit": "deg",
                "free_edge": "top" if top_free else "bottom", "toward": toward}
    raise BadRequest(f"'{mode}' is not a rotation")


def descriptors(meta: Mapping[str, Any], lay: Mapping[str, Any], thickness: Mapping[str, float] | None = None) -> list[dict[str, Any]]:
    """The canonical operation descriptors, one per sash, in the wall's frame.

    ``lay`` is ``elements.leaf_layout``: the clear opening ``x0..x1 / z0..z1`` the frame leaves, and ``y_leaf``. A descriptor holds the sash's rectangle, its role
    (fixed or operable), its operation, its motions (axis, pivot, sign, limits, unit) and ``state`` (the mode and value the window is set to). Operability is
    the role; the opening state is ``state``: a closed operable window is still operable.
    Raises ``BadRequest`` with a hint for a window whose settings cannot be built (a sash too small, a travel too long, a value that is not finite)."""
    t = window_type(meta)
    interior = interior_of(meta)
    X0, X1, Z0, Z1 = (finite(lay[k], k) for k in ("x0", "x1", "z0", "z1"))
    y0 = finite(lay["y_leaf"], "leaf position")
    th0 = finite(lay["thickness"], "leaf thickness")
    W, H = X1 - X0, Z1 - Z0
    over = overrides_of(meta)
    out: list[dict[str, Any]] = []
    for sash in layout(meta):
        sid = sash["id"]
        s = _apply_override(sash, over.get(sid, {}), t)
        th = float((thickness or {}).get(sid, th0))
        if th <= 0 or not math.isfinite(th):
            raise BadRequest(f"Sash {sid} has no thickness")
        u0, u1 = s["u"]
        v0, v1 = s["v"]
        x0, x1, z0, z1 = X0 + u0 * W, X0 + u1 * W, Z0 + v0 * H, Z0 + v1 * H
        ov = float(s.get("overlap", 0.0))
        if t == "sliding_h":                                                # the two leaves share ``overlap`` where they meet
            if not 0.0 <= ov < W / 2 - MIN_SASH / 2:
                raise BadRequest(f"The overlap of {ov * 1000:.0f} mm is more than the leaves can share", hint="Use a smaller overlap or a wider window")
            x0, x1 = (x0 - ov / 2 if u0 > 0 else x0), (x1 + ov / 2 if u1 < 1 else x1)
        if t == "sliding_v":
            if not 0.0 <= ov < H / 2 - MIN_SASH / 2:
                raise BadRequest(f"The overlap of {ov * 1000:.0f} mm is more than the sashes can share", hint="Use a smaller overlap or a taller window")
            z0, z1 = (z0 - ov / 2 if v0 > 0 else z0), (z1 + ov / 2 if v1 < 1 else z1)
        if x1 - x0 < MIN_SASH or z1 - z0 < MIN_SASH:
            raise BadRequest(f"Sash {sid} would be only {max(0.0, x1 - x0) * 1000:.0f} × {max(0.0, z1 - z0) * 1000:.0f} mm", hint="Make the window larger, the frame narrower, or use fewer leaves")
        y = y0
        op = s["operation"]
        motions: list[dict[str, Any]] = []
        layer = 0
        if t in ("sliding_h", "sliding_v"):                                 # the leaf that moves first runs on the interior track, the other on the exterior one
            order = ["s1", "s2"] if t == "sliding_h" else ["s2", "s1"]
            movers = [i for i in order if next(q for q in layout(meta) if q["id"] == i)["role"] == "operable"]
            layer = order.index(sid) if not movers else (0 if sid == movers[0] else 1)
            y = y0 + interior * (th / 2 + SLIDE_GAP / 2) * (1 if layer == 0 else -1)
        if op in ("sliding_h",):
            toward_end = (x0 + x1) / 2 < (X0 + X1) / 2                      # the leaf on the start half runs toward the end, and the other way round
            room = (X1 - x1) if toward_end else (x0 - X0)
            limit = m(meta, "travel_limit")
            travel_max = min(room, finite(limit, "travel limit")) if limit is not None else room
            motions.append({"mode": "slide", "kind": "translate", "axis": [1.0, 0.0, 0.0], "sign": 1 if toward_end else -1, "unit": "m", "min": 0.0, "max": travel_max, "toward_x": 1 if toward_end else -1})
        elif op == "sliding_v":
            up = s.get("position") == "lower"
            room = (Z1 - z1) if up else (z0 - Z0)
            limit = m(meta, "travel_limit")
            travel_max = min(room, finite(limit, "travel limit")) if limit is not None else room
            motions.append({"mode": "slide", "kind": "translate", "axis": [0.0, 0.0, 1.0], "sign": 1 if up else -1, "unit": "m", "min": 0.0, "max": travel_max})
        elif op in ("casement", "awning", "hopper", "tilt_turn"):
            if op in ("casement", "tilt_turn"):
                mm = _free_motion(op, s, "turn", interior, y, th, x0, x1, z0, z1)
                mm["origin"][2] = 0.0
                lo, hi = angle_range(op, "turn")
                mm.update({"min": lo, "max": angle_max(meta, op, "turn")})
                motions.append(mm)
            if op in ("tilt_turn", "awning", "hopper"):
                mm = _free_motion(op, s, "tilt", interior, y, th, x0, x1, z0, z1)
                lo, hi = angle_range(op, "tilt" if op == "tilt_turn" else "turn")
                mm.update({"min": lo, "max": angle_max(meta, op, "tilt" if op == "tilt_turn" else "turn")})
                motions.append(mm)
        desc = {"id": sid, "name": f"Sash {sid[1:]}", "role": "fixed" if op == "fixed" else "operable", "operation": op, "x0": x0, "x1": x1, "z0": z0, "z1": z1, "y": y, "thickness": th,
                "layer": layer, "motions": motions, "state": None, "overrides": dict(over.get(sid, {}))}
        if t in ("casement", "tilt_turn") and op != "fixed":
            motions[0]["origin"][2] = 0.0
        desc["state"] = state_of(meta, desc)
        out.append(desc)
    return out


def state_of(meta: Mapping[str, Any], desc: Mapping[str, Any]) -> dict[str, Any] | None:
    """The mode and value a sash is set to: ``{"mode", "value", "unit", "active"}``. ``active`` is False when the motion is not the one the window is set to
    (the tilt of a tilt-and-turn sash that is set to turn): both modes are then present in ``motions`` but only one is ever applied, so they cannot both be on."""
    motions = desc["motions"]
    if not motions:
        return None
    op = desc["operation"]
    if op == "tilt_turn":
        mode = str(m(meta, "opening_mode", "turn"))
        if mode not in ("turn", "tilt"):
            raise BadRequest("A tilt-and-turn sash is set to 'turn' or 'tilt', never both")
        value = finite(m(meta, "tilt_angle", DEFAULT_TILT) if mode == "tilt" else m(meta, "opening_angle", DEFAULT_TURN), "opening angle")
        return {"mode": mode, "value": value, "unit": "deg"}
    mo = motions[0]
    if mo["mode"] == "slide":
        value = finite(m(meta, "opening_travel", mo["max"]), "opening travel")
        return {"mode": "slide", "value": value, "unit": "m"}
    value = finite(m(meta, "opening_angle", default_angle(op)), "opening angle")
    return {"mode": mo["mode"], "value": value, "unit": "deg"}


def motion_of(desc: Mapping[str, Any]) -> dict[str, Any] | None:
    st = desc.get("state")
    if not st:
        return None
    return next((mo for mo in desc["motions"] if mo["mode"] == st["mode"]), None)


def validate_state(meta: Mapping[str, Any], descs: Sequence[Mapping[str, Any]]) -> None:
    """Refuse a state outside the limits: it is reported, not clamped."""
    for d in descs:
        st, mo = d.get("state"), motion_of(d)
        if not st or mo is None:
            continue
        if not mo["min"] - 1e-9 <= st["value"] <= mo["max"] + 1e-9:
            unit = "°" if st["unit"] == "deg" else " mm"
            scale = 1.0 if st["unit"] == "deg" else 1000.0
            what = "opens" if d["operation"] in ("awning", "hopper") else {"turn": "turns", "tilt": "tilts", "slide": "slides"}[st["mode"]]
            raise BadRequest(f"Sash {d['id']} cannot be opened to {st['value'] * scale:g}{unit}: it {what} {mo['min'] * scale:g} to {mo['max'] * scale:g}{unit}",
                             hint="Change the opening value, or the limit in the Operation group")


def current_matrix(desc: Mapping[str, Any], *, shown_open: bool) -> list[float]:
    """The sash's transform now: the identity when the window is shown closed, else the matrix at its opening state."""
    mo = motion_of(desc)
    if not shown_open or mo is None or desc["role"] == "fixed":
        return list(IDENTITY)
    return motion_matrix(mo, desc["state"]["value"])


# ---------------------------------------------------------------------------------------------------------------------- representation
Point3 = Sequence[float]


def _corners(d: Mapping[str, Any]) -> list[list[float]]:
    """The sash's closed leaf as a box: 8 corners, in the wall's frame."""
    y0, y1 = d["y"] - d["thickness"] / 2, d["y"] + d["thickness"] / 2
    return [[x, y, z] for z in (d["z0"], d["z1"]) for y in (y0, y1) for x in (d["x0"], d["x1"])]


def plan_shapes(descs: Sequence[Mapping[str, Any]], at: Callable[[float, float], list[float]]) -> list[dict[str, Any]]:
    """The plan notation of the moving sashes that do not turn on a vertical hinge (those are the swing arc, drawn from ``elements._leaf_symbol``): each sash's
    footprint where it stands when open, dashed, moved by the same matrix as the 3D sash; for a slide also the track and an arrow along the travel.

    The arrow of a sliding window, the dash-dot track and the dashed open footprint are common drawing practice, not a symbol that any one standard prescribes."""
    out: list[dict[str, Any]] = []
    for d in descs:
        mo = motion_of(d)
        if d["role"] == "fixed" or mo is None or mo["mode"] == "turn":
            continue
        mat = motion_matrix(mo, d["state"]["value"])
        x0, x1, y0, y1 = d["x0"], d["x1"], d["y"] - d["thickness"] / 2, d["y"] + d["thickness"] / 2
        if mo["mode"] == "slide" and mo["axis"][0]:
            o = [apply(mat, [x, y, d["z1"]]) for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))]
            out.append({"t": "poly", "p": [at(p[0], p[1]) for p in o], "dash": True, "role": "open", "sash": d["id"]})
            lo, hi = min(x0, x1, o[0][0], o[1][0]), max(x0, x1, o[0][0], o[1][0])
            out.append({"t": "line", "p": [at(lo, d["y"]), at(hi, d["y"])], "dash": True, "role": "track", "sash": d["id"]})
            cx = (x0 + x1) / 2
            ya = d["y"] + (1 if d["layer"] == 0 else -1) * (d["thickness"] / 2 + 0.06)
            sign = mo["sign"]
            out.append({"t": "arrow", "p": [at(cx, ya), at(cx + sign * min(0.6 * (x1 - x0), 0.5), ya)], "dash": False, "role": "direction", "sash": d["id"]})
        elif mo["mode"] == "slide":
            out.append({"t": "line", "p": [at(x0, d["y"]), at(x1, d["y"])], "dash": True, "role": "track", "sash": d["id"], "vertical": True})
        else:                                                               # a tilt, awning or hopper: the leaf seen from above, hinged on its horizontal axis
            top = d["z1"]
            o = [apply(mat, [x, y, top]) for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))]
            out.append({"t": "poly", "p": [at(p[0], p[1]) for p in o], "dash": True, "role": "open", "sash": d["id"], "mode": mo["mode"]})
    return out


def _arrow(a: Point3, b: Point3, head: float) -> list[list[Point3]]:
    d = [b[i] - a[i] for i in range(3)]
    n = math.sqrt(sum(c * c for c in d)) or 1.0
    d = [c / n for c in d]
    # the arrow head lies in the plane that holds the shaft and the wall's y axis, or z when the shaft is along y
    side = [0.0, 0.0, 1.0] if abs(d[2]) < 0.9 else [1.0, 0.0, 0.0]
    h = min(head, n * 0.4)
    p1 = [b[i] - d[i] * h + side[i] * h * 0.5 for i in range(3)]
    p2 = [b[i] - d[i] * h - side[i] * h * 0.5 for i in range(3)]
    return [[list(a), list(b)], [list(b), p1], [list(b), p2]]


def elevation_parts(descs: Sequence[Mapping[str, Any]], to_world: Callable[[Point3], list[float]], look: tuple[float, float], angle: float) -> list[dict[str, Any]]:
    """The opening indications for a section or elevation that looks along ``look`` (a unit vector in plan) at a wall whose own x axis has angle ``angle``.

    Each part is ``{"form", "toward", "segments": [[p, q], ...], "sash"}`` with 3D world points; ``toward`` is True when the free edge moves toward the viewer
    (drawn solid; away is dashed). A hinged sash gives the two lines of the usual triangle (apex on the hinge edge, the two ends of the free edge); a tilt-and-turn
    sash gives two triangles; a slide gives an arrow along its travel. In a view that looks along the wall (a section across it) a motion about an axis that lies
    across the picture is drawn as the arc it really sweeps, and a motion about an axis along the picture is left out (it would be a misleading arc in an unsuitable plane).
    A fixed sash gives nothing."""
    c, s = math.cos(angle), math.sin(angle)
    across = abs(-s * look[0] + c * look[1])                                  # how squarely the view faces the wall: 1 looking across it (an elevation), 0 along it (a section across the wall)
    edge_on = across < 1e-3
    out: list[dict[str, Any]] = []
    for d in descs:
        if d["role"] == "fixed":
            continue
        for mo in d["motions"]:
            if d["state"] and d["operation"] != "tilt_turn" and mo is not motion_of(d):
                continue
            ydir = mo.get("toward", 0)
            normal = (-s * ydir, c * ydir)
            facing = normal[0] * look[0] + normal[1] * look[1]
            if mo["kind"] == "rotate" and mo["axis"][2] == 1.0:                  # a vertical hinge
                if edge_on or abs(facing) < 1e-6:
                    continue
                hx = mo["origin"][0]
                fx = mo["free_x"]
                y = mo["origin"][1]
                pts = {"apex": [hx, y, (d["z0"] + d["z1"]) / 2], "head": [fx, y, d["z1"]], "sill": [fx, y, d["z0"]]}
                out.append({"form": "triangle", "toward": facing < 0, "sash": d["id"], "mode": mo["mode"],
                            "segments": [[to_world(pts["apex"]), to_world(pts["head"])], [to_world(pts["apex"]), to_world(pts["sill"])]]})
            elif mo["kind"] == "rotate":                                          # a horizontal hinge along x
                y = mo["origin"][1]
                if not edge_on:
                    if abs(facing) < 1e-6:
                        continue
                    hz = mo["origin"][2]
                    free_z = d["z1"] if mo["free_edge"] == "top" else d["z0"]
                    apex = [(d["x0"] + d["x1"]) / 2, y, hz]
                    out.append({"form": "triangle", "toward": facing < 0, "sash": d["id"], "mode": mo["mode"],
                                "segments": [[to_world(apex), to_world([d["x0"], y, free_z])], [to_world(apex), to_world([d["x1"], y, free_z])]]})
                else:                                                             # looking along the wall: the swing is in the picture's plane
                    xm = (d["x0"] + d["x1"]) / 2
                    hz = mo["origin"][2]
                    free_z = d["z1"] if mo["free_edge"] == "top" else d["z0"]
                    value = d["state"]["value"] if d["state"] and d["state"]["mode"] == mo["mode"] else 0.0
                    value = value or (default_angle(d["operation"]) if mo["mode"] == "turn" else DEFAULT_TILT)
                    steps = max(2, int(value // 5) + 1)
                    pts = [apply(motion_matrix(mo, value * i / steps), [xm, y, free_z]) for i in range(steps + 1)]
                    segs = [[to_world(a), to_world(b)] for a, b in zip(pts, pts[1:])]
                    pivot = [xm, y, hz]
                    segs += [[to_world(pivot), to_world(pts[0])], [to_world(pivot), to_world(pts[-1])]]
                    out.append({"form": "arc", "toward": True, "sash": d["id"], "mode": mo["mode"], "segments": segs})
            elif mo["axis"][0] and not edge_on:                                   # a horizontal slide: an arrow along the wall
                xm = (d["x0"] + d["x1"]) / 2
                z = (d["z0"] + d["z1"]) / 2
                y = d["y"]
                length = min(0.6 * (d["x1"] - d["x0"]), 0.5)
                a, b = [xm, y, z], [xm + mo["sign"] * length, y, z]
                out.append({"form": "arrow", "toward": True, "sash": d["id"], "mode": "slide", "segments": [[to_world(p), to_world(q)] for p, q in _arrow(a, b, 0.08)]})
            elif mo["axis"][2] and mo["kind"] == "translate":                     # a vertical slide: an arrow up or down, in any view
                xm = (d["x0"] + d["x1"]) / 2
                zc = (d["z0"] + d["z1"]) / 2
                length = min(0.6 * (d["z1"] - d["z0"]), 0.5)
                a, b = [xm, d["y"], zc], [xm, d["y"], zc + mo["sign"] * length]
                out.append({"form": "arrow", "toward": True, "sash": d["id"], "mode": "slide", "segments": [[to_world(p), to_world(q)] for p, q in _arrow(a, b, 0.08)]})
    return out


# ---------------------------------------------------------------------------------------------------------------------- changing a window
def reference_note(meta: Mapping[str, Any]) -> str:
    """What the editor shows beside the hand: where 'left' and 'right' are read from."""
    side = "far (left-hand)" if interior_of(meta) > 0 else "near (right-hand)"
    return f"Hand and in/out are read from the interior, on the wall's {side} face, looking at the window"


def flip_values(meta: Mapping[str, Any]) -> dict[str, Any]:
    """What a window's own parameters become when its wall is flipped (start and end swap, near and far swap): the window stays where it is in the room, so the
    hinge end and the across-the-wall signs reverse, while the viewer's left and right (and so the sash ids) do not."""
    flip = {"start": "end", "end": "start"}
    values: dict[str, Any] = {"interior": -interior_of(meta)}
    if m(meta, "hinge") is not None:
        values["hinge"] = flip[str(m(meta, "hinge", "start"))]
    if m(meta, "swing") is not None:
        values["swing"] = -int(m(meta, "swing", 1))
    ov = overrides_of(meta)
    if ov:
        new = {}
        for sid, o in ov.items():
            o = dict(o)
            if o.get("hinge") in flip:
                o["hinge"] = flip[o["hinge"]]
            if o.get("swing") is not None:
                o["swing"] = -int(o["swing"])
            new[sid] = o
        values["sash_overrides"] = new
    return values


def mirror_values(meta: Mapping[str, Any]) -> dict[str, Any]:
    """What a window's parameters become when it is mirrored across a vertical plane that reverses the wall along its length (``mirroring``): the along-the-wall
    direction reverses and the sides of the wall keep their names, so the hinge end and the moving leaf swap ends, the sash ids (counted from the viewer's left) reverse
    with their settings, and a custom panel is mirrored with them. The interior side and the swing are unchanged."""
    flip = {"start": "end", "end": "start", "left": "right", "right": "left"}
    values: dict[str, Any] = {}
    if m(meta, "hinge") is not None:
        values["hinge"] = flip[str(m(meta, "hinge", "start"))]
    if m(meta, "active") is not None:
        values["active"] = flip.get(str(m(meta, "active")), str(m(meta, "active")))
    ov = overrides_of(meta)
    if ov:
        ids = sash_ids(meta)
        back = dict(zip(ids, reversed(ids)))
        new = {}
        for sid, o in ov.items():
            o = dict(o)
            if o.get("hinge") in flip:
                o["hinge"] = flip[o["hinge"]]
            new[back.get(sid, sid)] = o
        values["sash_overrides"] = new
    if m(meta, "panel_asset") or any(o.get("asset") for o in ov.values()):
        values["panel_mirror"] = not bool(m(meta, "panel_mirror", False))
        values["panel_dx"] = -float(m(meta, "panel_dx", 0.0))
    return values


def clean_overrides(meta: Mapping[str, Any], new_values: Mapping[str, Any]) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """The overrides that still make sense for the window once ``new_values`` are applied (a changed type or leaf count), and a note for each one dropped.
    An asset or grid override survives whenever its sash still exists; an operation, hinge or swing override is dropped when it no longer fits the new family."""
    probe = {**meta, **{f"{NS}:{k}": v for k, v in new_values.items()}}
    ids = set(sash_ids(probe))
    kept: dict[str, dict[str, Any]] = {}
    notes: list[str] = []
    for sid, ov in overrides_of(meta).items():
        if sid not in ids:
            notes.append(f"Sash {sid} no longer exists: its settings ({', '.join(sorted(ov))}) were removed")
            continue
        keep = {k: v for k, v in ov.items() if k in ("asset", "grid_h", "grid_v")}
        for k, v in ov.items():
            if k in keep:
                continue
            notes.append(f"Sash {sid}: the {k} setting no longer applies to a {LABELS[window_type(probe)].lower()} window and was reset")
        if keep:
            kept[sid] = keep
    return kept, notes


def operation_rows(meta: Mapping[str, Any]) -> list[str]:
    """The keys of the Operation controls that apply to this window, so the editor shows relevant controls only."""
    t = window_type(meta)
    rows: list[str] = ["operation"]
    if t == "fixed":
        return rows
    rows.append("interior")
    if t in ("casement", "tilt_turn", "awning", "hopper"):
        rows.append("leaves")
    if t == "casement":
        rows += ["hand", "open_direction", "turn_max", "opening_angle"]
    elif t == "tilt_turn":
        rows += ["hand", "opening_mode", "turn_max", "tilt_max", "opening_angle", "tilt_angle"]
    elif t in ("awning", "hopper"):
        rows += ["pivot_max", "opening_angle"]
    elif t == "sliding_h":
        rows += ["active", "overlap", "travel_limit", "opening_travel"]
    elif t == "sliding_v":
        rows += ["hung", "overlap", "travel_limit", "opening_travel"]
    rows.append("show_open")
    return rows


def is_operable(meta: Mapping[str, Any]) -> bool:
    """True when any sash can move. Derived from the type and the sash overrides, never stored on its own, so it cannot contradict them."""
    if window_type(meta) == "fixed":
        return False
    over = overrides_of(meta)
    return any(_apply_override(s, over.get(s["id"], {}), window_type(meta))["role"] == "operable" for s in layout(meta))


def apply_type(meta: Mapping[str, Any], new_type: str) -> tuple[dict[str, Any], list[str]]:
    """The parameters a change to ``new_type`` writes, and the notes about what did not carry over. Switching to fixed keeps the compatible properties (hinge, limits,
    assets) and removes motion; switching to an openable type starts from the type's defaults for any value that is missing or does not apply."""
    if new_type not in TYPES:
        raise BadRequest(f"'{new_type}' is not a window type", details={"types": list(TYPES)})
    values: dict[str, Any] = {"operation": new_type}
    notes: list[str] = []
    old = window_type(meta)
    if old == new_type:
        return values, notes
    leaves = int(m(meta, "leaves", 1))
    cap = MAX_LEAVES.get(new_type, 1)
    if leaves > cap:
        values["leaves"] = cap
        notes.append(f"{LABELS[new_type]} takes at most {cap} leaves: set to {cap}")
    if new_type in ("awning", "hopper") and m(meta, "opening_angle") is not None and not PIVOT_RANGE[0] <= float(m(meta, "opening_angle")) <= PIVOT_RANGE[1]:
        values["opening_angle"] = DEFAULT_PIVOT
        notes.append(f"The opening angle of {float(m(meta, 'opening_angle')):g}° is outside {PIVOT_RANGE[0]:g}–{PIVOT_RANGE[1]:g}° for this type: reset to {DEFAULT_PIVOT:g}°")
    if new_type in ("casement", "tilt_turn") and m(meta, "opening_angle") is not None and float(m(meta, "opening_angle")) < TURN_RANGE[0]:
        values["opening_angle"] = DEFAULT_TURN
    if old in ("sliding_h", "sliding_v") and new_type not in ("sliding_h", "sliding_v"):
        for k in ("opening_travel", "travel_limit"):
            if m(meta, k) is not None:
                values[k] = None
                notes.append(f"The {k.replace('_', ' ')} does not apply to a {LABELS[new_type].lower()} window and was cleared")
    if new_type in ("sliding_h", "sliding_v") and old not in ("sliding_h", "sliding_v"):
        values["opening_travel"] = None
    values["opening_mode"] = "turn" if new_type == "tilt_turn" else m(meta, "opening_mode")
    return values, notes
