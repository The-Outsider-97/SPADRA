"""Openings in the fields of a curtain wall: windows that open, glazing grids, custom panels and handles.

A field of a curtain wall used to be fixed glass, an opaque panel, louvres or a door. This module gives a window field what a window in a wall has, by using the same
parts: ``window_ops`` for the operation families and their motions, ``glazing_grid`` for bars, ``panel_assets`` for a custom panel, and ``hardware`` for handles. The settings
of a window field are kept as the window keeps them (``operation``, ``leaves``, ``hinge``, ``swing``, ``opening_angle``, ``grid_h`` …) in one dictionary, ``win``, on the
curtain wall (the default of every window field) and, as an override, on a field. ``pseudo`` presents that dictionary as the metadata the window modules read, so nothing is
re-implemented: a field that opens is exactly as a window in a wall opens.

A field's frame is the curtain wall's own mullions and transoms. The sash is a ring of its own, 45 mm wide, set in that opening; a custom panel replaces the ring and the
glass (it is the whole sash, as in a wall).
"""
from __future__ import annotations

import math
from typing import Any, Mapping, Sequence

from . import elements as E
from . import geometry as G
from . import hardware as HW
from . import window_ops as WO
from ..tools.errors import BadRequest

SASH_WIDTH = 0.045                    # m: the stile and rail of a sash in a field
SASH_EXTRA = 0.016                    # m: the sash ring is this much deeper than its glass
DROP = ("type", "type_notes", "sash_overrides")
WIN_KEYS = ("operation", "interior", "leaves", "hand", "open_direction", "opening_angle", "tilt_angle", "opening_mode", "turn_max", "tilt_max", "pivot_max", "opening_travel",
            "travel_limit", "overlap", "active", "hung", "show_open", "grid_enabled", "grid_h", "grid_v", "grid_width", "grid_depth", "grid_offset", "grid_clearance", "panel_glazing")


def _cw() -> Any:
    from . import curtainwall as CW
    return CW


def pseudo(win: Mapping[str, Any]) -> dict[str, Any]:
    """The window's own metadata, as ``window_ops`` and its neighbours read it, made of a field's ``win`` dictionary."""
    out = {f"{WO.NS}:{k}": v for k, v in win.items() if v is not None}
    out.setdefault(f"{WO.NS}:panel_fit", "contain")                                        # a field's size is the grid's, not the panel's: the panel is scaled to fit, keeping its proportions
    return out


def is_plain(win: Mapping[str, Any]) -> bool:
    """A field that is one fixed sheet of glass: no operation, no grid and no custom panel (the generated glass of old)."""
    return str(win.get("operation") or "fixed") == "fixed" and not win.get("grid_enabled") and not win.get("panel_asset")


def values(project: Any, win: Mapping[str, Any], key: str, value: Any) -> dict[str, Any]:
    """The window dictionary after one control changes: the rules are those of ``elements._window_values``. A value that is not allowed is refused with its limit."""
    if key not in WIN_KEYS:
        raise BadRequest(f"'{key}' is not an opening setting of a field", hint="Operation, leaves, hand, opening direction, opening angle, grid and so on")
    found = E._window_values(project, "", pseudo(win), key, value)
    out = dict(win)
    for k, v in found.items():
        if k in DROP:
            continue
        if v is None:
            out.pop(k, None)
        else:
            out[k] = v
    return out


# ------------------------------------------------------------------------------------------------------------------------------ geometry
def _transform(mesh: Any, mat: Sequence[float]) -> Any:
    verts, faces = mesh
    return [WO.apply(mat, v) for v in verts], faces


def _volume(mesh: Any) -> float:
    from . import panel_assets as PA
    return abs(PA._signed_volume(*mesh)) if mesh[1] else 0.0


def handle_member(project: Any, st: Mapping[str, Any], cell: Mapping[str, Any], parts: Sequence[Any]) -> dict[str, Any] | None:
    """One member holding every handle of a field (they are joined, as a field's glass is one part)."""
    parts = [p for p in parts if p[1]]
    if not parts:
        return None
    verts: list[Any] = []
    faces: list[Any] = []
    for pv, pf in parts:
        base = len(verts)
        verts += [list(v) for v in pv]
        faces += [[a + base, b + base, c + base] for a, b, c in pf]
    return {"kind": "handle", "material": st["material"], "color": HW.colour(project, st), "role": "handle", "cell": cell["key"], "id": f"cell:{cell['key']}", "length": 0.0,
            "area": 0.0, "thickness": 0.0, "volume": _volume((verts, faces)), "mesh": (verts, faces)}


def _ring(sp: Mapping[str, Any], cell: Mapping[str, Any], d: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The stiles and rails of a sash: four members that do not overlap, in the sash's frame."""
    CW = _cw()
    w = min(SASH_WIDTH, (d["x1"] - d["x0"]) / 2.5, (d["z1"] - d["z0"]) / 2.5)
    depth = d["thickness"] + SASH_EXTRA
    y0, y1 = d["y"] - depth / 2, d["y"] + depth / 2
    x0, x1, z0, z1 = d["x0"], d["x1"], d["z0"], d["z1"]
    boxes = [(x0, x1, z0, z0 + w, "bottom rail"), (x0, x1, z1 - w, z1, "top rail"), (x0, x0 + w, z0 + w, z1 - w, "stile"), (x1 - w, x1, z0 + w, z1 - w, "stile")]
    out = []
    for a, b, c, e, _ in boxes:
        out.append({"kind": "frame", "material": sp["frame_material"], "role": "sash", "cell": cell["key"], "id": f"cell:{cell['key']}", "length": max(b - a, e - c),
                    "area": min(b - a, e - c) * depth, "mesh": CW._box(a, b, y0, y1, c, e)})
    return out


def window_members(project: Any, sp: Mapping[str, Any], cs: Mapping[str, Any], cell: Mapping[str, Any], box: Sequence[float]) -> list[dict[str, Any]]:
    """The sashes of a window field: for each, its panel (the glass inside its ring, or the custom panel), its glazing bars and its handles, all moved by the sash's own
    transform when the field is shown open. ``box`` is the clear opening ``(u0, u1, z0, z1)``. The caller uses the generated glass when ``is_plain``."""
    from . import glazing_grid as GG
    from . import panel_assets as PA
    CW = _cw()
    win = cs["win"]
    meta = pseudo(win)
    u0, u1, z0, z1 = box
    t, y = cs["thickness"], cs["offset"]
    lay = {"x0": u0, "x1": u1, "z0": z0, "z1": z1, "y_leaf": y, "thickness": t, "wall_thickness": sp["mullion_depth"]}
    descs = WO.descriptors(meta, lay, PA.sash_depths(project, meta, lay) if win.get("panel_asset") else None)
    WO.validate_state(meta, descs)
    shown = bool(win.get("show_open"))
    st = HW.settings(None, False, cs)
    if HW.active(st):
        HW.check_asset(project, st)
    interior = WO.interior_of(meta)
    out: list[dict[str, Any]] = []
    handles: list[Any] = []
    for d in descs:
        mat = WO.current_matrix(d, shown_open=shown)
        asset_mesh = PA.sash_mesh(project, meta, d, lay) if win.get("panel_asset") else None
        if asset_mesh is not None:
            out.append({"kind": "glass", "material": cs["material"], "role": "panel", "cell": cell["key"], "id": f"cell:{cell['key']}", "area": (d["x1"] - d["x0"]) * (d["z1"] - d["z0"]),
                        "thickness": d["thickness"], "mesh": _transform(asset_mesh, mat)})
        else:
            if str(win.get("operation") or "fixed") != "fixed":
                for ring in _ring(sp, cell, d):
                    ring["mesh"] = _transform(ring["mesh"], mat)
                    out.append(ring)
                w = min(SASH_WIDTH, (d["x1"] - d["x0"]) / 2.5, (d["z1"] - d["z0"]) / 2.5)
                inner = (d["x0"] + w, d["x1"] - w, d["z0"] + w, d["z1"] - w)
            else:
                inner = (d["x0"], d["x1"], d["z0"], d["z1"])
            poly = [(inner[0], inner[2]), (inner[1], inner[2]), (inner[1], inner[3]), (inner[0], inner[3])]
            out.append({"kind": "glass", "material": cs["material"], "role": "panel", "cell": cell["key"], "id": f"cell:{cell['key']}", "area": (inner[1] - inner[0]) * (inner[3] - inner[2]),
                        "thickness": d["thickness"], "mesh": _transform(CW._prism_uz(poly, y - d["thickness"] / 2, y + d["thickness"] / 2), mat)})
        if win.get("grid_enabled"):
            for bar in GG.sash_bars(project, meta, d, lay):
                out.append({"kind": "frame", "material": sp["frame_material"], "role": "bar", "cell": cell["key"], "id": f"cell:{cell['key']}", "length": 0.0, "area": 0.0,
                            "volume": _volume(bar), "mesh": _transform(bar, mat)})
        if HW.active(st):
            for part in HW.sash_parts(project, st, d, interior, u0):
                handles.append(_transform(part, mat))
    held = handle_member(project, st, cell, handles) if HW.active(st) else None
    if held:
        out.append(held)
    return out


def door_handles(project: Any, cs: Mapping[str, Any], cell: Mapping[str, Any], leaves: Sequence[Any], z0: float, z1: float, opened: Any) -> dict[str, Any] | None:
    """The handle member of a door field: a handle on the free edge of each hinged leaf, turned with the leaf when it is shown open. A sliding door takes none."""
    CW = _cw()
    st = HW.settings(None, True, cs)
    if not HW.active(st) or cs["door_type"] == "Sliding Door":
        return None
    if st["type"] in ("window_lever", "cockspur"):                                       # the wall's default is a window handle: a door takes the lever
        st = {**st, "type": "lever"}
    HW.check_asset(project, st)
    parts = []
    for n, (a, b, y) in enumerate(leaves):
        hu, _, _ = CW.leaf_hinges(cs, a, b, y, n)
        free = b if abs(hu - a) < 1e-9 else a
        for part in HW.door_parts(project, {}, st, free_x=free, hinge_x=hu, y_leaf=y, thickness=E.DOOR_LEAF, bottom=z0 + CW.GAP, interior=int(cs["swing"])):
            parts.append(opened(part, n, a, b, y) if cs["show_open"] else part)
    return handle_member(project, st, cell, parts)


# ------------------------------------------------------------------------------------------------------------------------------- rows
def _choices(values_: Sequence[str], labels: Mapping[str, str] | None = None) -> list[dict[str, str]]:
    return [{"value": v, "label": (labels or {}).get(v, v)} for v in values_]


def window_rows(project: Any, pre: str, cs: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The Properties of a window field: its operation, grid and custom panel. ``pre`` is the key prefix of the field (``panel:c:r:``) or '' for the wall's own default."""
    from . import glazing_grid as GG
    from . import panel_assets as PA
    win = cs["win"]
    meta = pseudo(win)
    t = WO.window_type(meta)
    k = lambda key: f"{pre}win_{key}"                                                      # noqa: E731
    out: list[dict[str, Any]] = [{"key": k("operation"), "label": "Operation", "type": "choice", "value": t, "choices": [{"value": v, "label": WO.LABELS[v]} for v in WO.TYPES]}]
    if t != "fixed":
        interior = WO.interior_of(meta)
        wanted = WO.operation_rows(meta)
        if "interior" in wanted:
            out.append({"key": k("interior"), "label": "Interior side", "type": "choice", "value": "far" if interior > 0 else "near",
                        "choices": [{"value": "far", "label": "Far face (left of the wall's path)"}, {"value": "near", "label": "Near face (right of the wall's path)"}]})
        if "leaves" in wanted:
            out.append({"key": k("leaves"), "label": "Leaves", "type": "number", "value": int(WO.m(meta, "leaves", 1)), "min": 1, "max": WO.MAX_LEAVES.get(t, 1), "step": 1})
        if "hand" in wanted:
            out.append({"key": k("hand"), "label": "Hinge side (seen from the interior)", "type": "choice", "value": WO.hand_of(meta), "choices": _choices(("left", "right"), {"left": "Left", "right": "Right"})})
        if "open_direction" in wanted:
            out.append({"key": k("open_direction"), "label": "Opens", "type": "choice", "value": "inward" if WO.opens_inward(meta) else "outward", "choices": _choices(("inward", "outward"))})
        if "opening_mode" in wanted:
            out.append({"key": k("opening_mode"), "label": "Mode", "type": "choice", "value": str(WO.m(meta, "opening_mode", "turn")), "choices": _choices(("turn", "tilt"))})
        if "active" in wanted:
            out.append({"key": k("active"), "label": "Moving leaf (seen from the interior)", "type": "choice", "value": str(WO.m(meta, "active", "right")), "choices": _choices(("left", "right", "both"))})
        if "hung" in wanted:
            out.append({"key": k("hung"), "label": "Hung", "type": "choice", "value": str(WO.m(meta, "hung", "single")), "choices": _choices(("single", "double"))})
        if "opening_angle" in wanted:
            out.append({"key": k("opening_angle"), "label": "Opening angle", "type": "number", "unit": "°", "value": float(WO.m(meta, "opening_angle", WO.default_angle(t)))})
        if "tilt_angle" in wanted:
            out.append({"key": k("tilt_angle"), "label": "Tilt angle", "type": "number", "unit": "°", "value": float(WO.m(meta, "tilt_angle", WO.DEFAULT_TILT))})
        out.append({"key": k("show_open"), "label": "Shown in 3D", "type": "choice", "value": "open" if win.get("show_open") else "closed",
                    "choices": [{"value": "closed", "label": "Closed"}, {"value": "open", "label": "Open"}]})
    cfg = GG.settings(meta)
    out.append({"key": k("grid_enabled"), "label": "Glazing grid", "type": "choice", "value": "on" if cfg["enabled"] else "off", "choices": [{"value": "off", "label": "Off"}, {"value": "on", "label": "On"}]})
    if cfg["enabled"]:
        out += [{"key": k("grid_h"), "label": "Horizontal bars", "type": "number", "value": cfg["h"], "min": 0, "max": GG.MAX_BARS, "step": 1},
                {"key": k("grid_v"), "label": "Vertical bars", "type": "number", "value": cfg["v"], "min": 0, "max": GG.MAX_BARS, "step": 1},
                {"key": k("grid_width"), "label": "Bar width", "type": "number", "unit": "mm", "value": round(cfg["width"] * 1000, 3)},
                {"key": k("grid_depth"), "label": "Bar depth", "type": "number", "unit": "mm", "value": round(cfg["depth"] * 1000, 3)}]
    return out


def panel_row(project: Any, pre: str, col: int, row: int, cs: Mapping[str, Any]) -> dict[str, Any]:
    """The custom-panel row of a field (a window sash or a door leaf): browse, choose another or remove, for this field only."""
    from . import panel_assets as PA
    meta = pseudo(cs["win"])
    state, rec = PA.status(project, meta)
    text = {"generated": "Default (generated) panel", "asset": f"Custom: {rec['name']} (revision {rec['revision']})" if rec else "",
            "missing": "Missing from this project: the generated panel is shown", "damaged": "Damaged in this project: the generated panel is shown"}[state]
    return {"key": f"{pre}panel_asset", "label": "Panel geometry", "type": "panel_asset", "value": cs["win"].get("panel_asset") or "", "panel": {"state": state, "id": cs["win"].get("panel_asset"), "asset": PA.summary(rec) if rec else None},
            "text": text, "actions": ["browse"] if state == "generated" else ["browse", "remove"], "cell": {"col": col, "row": row}}


def field_rows(project: Any, oid: str, meta: Mapping[str, Any], cell: Mapping[str, Any], cs: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Everything a field can carry beyond its type: for a window its operation, grid and custom panel; for a window or a door its handle."""
    pre = f"panel:{cell['col']}:{cell['row']}:"
    out: list[dict[str, Any]] = []
    if cs["type"] == "Window":
        out += window_rows(project, pre, cs)
        out.append(panel_row(project, pre, cell["col"], cell["row"], cs))
    elif cs["type"] == "Door" and cs["door_type"] == "Single Flush Door":
        out.append(panel_row(project, pre, cell["col"], cell["row"], cs))
    if cs["type"] in ("Window", "Door"):
        door = cs["type"] == "Door"
        st_rows = HW.rows(project, oid, meta, door, prefix=pre, source=cs)
        for r in st_rows:
            if r.get("type") == "handle_asset":
                r["cell"] = {"col": cell["col"], "row": cell["row"]}
        out += st_rows
        if HW.active(HW.settings(None, door, cs)) and ((not door and str(cs["win"].get("operation") or "fixed") == "fixed") or (door and cs["door_type"] == "Sliding Door")):
            out.append({"label": "Note", "type": "readonly", "value": "Nothing carries this handle: a fixed window has no sash, and a sliding door leaf takes no hinged handle."})
    return out


# --------------------------------------------------------------------------------------------------------------------- custom panel
def assign_asset(project: Any, oid: str, col: int, row: int, aid: str | None, data: bytes | None, name: str) -> dict[str, Any]:
    """Give one field of a curtain wall a custom ``.sgeo`` panel (a window's sashes, or the leaf of a single-leaf door), or take it away (``aid`` None). A file that does not fit
    the field is refused when the wall is rebuilt, and the command changes nothing."""
    from . import panel_assets as PA
    CW = _cw()
    meta = E.meta_of(project, oid)
    key = f"{col},{row}"
    sp = CW.spec(meta)
    cell = next((c for c in CW.cells(sp) if c["key"] == key), None)
    if cell is None:
        raise BadRequest(f"This curtain wall has no panel {col + 1}.{row + 1}")
    cs = CW.cell_spec(sp, cell)
    if cs["type"] not in ("Window", "Door") or (cs["type"] == "Door" and cs["door_type"] != "Single Flush Door"):
        raise BadRequest("A custom panel is the sash of a window field or the leaf of a single-leaf door field", hint="Change the field to a window or to a single flush door first")
    rec = PA.add(project, data, name) if data is not None else (PA.asset(project, aid) if aid else None)
    if aid and data is None and rec is None:
        raise BadRequest(f"The panel asset {aid} is not in this project")
    panels = {k: dict(v) for k, v in (E.m(meta, "panels") or {}).items()}
    over = panels.get(key, {})
    win = {k: v for k, v in dict(over.get("win") or {}).items() if k != "panel_asset"}
    if rec:
        win["panel_asset"] = rec["id"]
    elif E.m(meta, "window", {}) and (E.m(meta, "window") or {}).get("panel_asset"):
        win["panel_asset"] = None                                                         # the wall's own default is taken off for this field only
    over["win"] = win
    panels[key] = over
    E._attach(project, oid, {"panels": panels})
    CW.regenerate(project, oid)                                                           # a panel that does not fit raises here
    PA.prune(project)
    return {"changed": [oid], "asset": PA.summary(rec) if rec else None}
