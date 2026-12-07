"""The parametric glazing grid of a window: internal bars that divide each sash's glass into panes.

Count semantics
    ``grid_h`` horizontal bars and ``grid_v`` vertical bars are *internal* bars: they make ``grid_h + 1`` rows by ``grid_v + 1`` columns of panes. Zero bars in a direction
    is no division in that direction. The bars are evenly spaced between the edges of the glazing region, so a resize or a sash motion needs no work from the person: the
    grid is rebuilt with the window.

Where it goes
    Each sash has its own grid (a multi-sash window may differ per sash: ``sash:<id>:grid_h`` / ``grid_v``; empty = the window's values). A generated panel's region is
    its whole sash. A custom panel's region is the asset's explicit glazing region (a part named *Glazing*, or tagged ``panel:role = glazing``) or a rectangle the person
    confirmed (``panel_glazing``); never the asset's whole bounding box. A custom panel with neither is refused, with what to do.

Profile and joins
    Rectangular bars (width × depth, mm) or a closed ``.sdrw`` polygon chosen like a frame profile (its section is normalised the same way: ``s`` across the bar, ``t``
    depth). Vertical bars run the whole height of the region, horizontal bars run between the vertical bars' faces, so every join is a butt joint of two closed solids with
    one shared plane and no overlapping volume or duplicated faces; with an ``.sdrw`` profile the join uses the profile's overall width. Counts are limited (``MAX_BARS``
    each way) and a count whose panes would be narrower than ``MIN_PANE`` is refused with the largest count that fits.

Not done (documented limit)
    The bars are part of the window's one SGEO object, and SGEO stores one material per object (a mesh has no per-face material), so the bars share the window's material.
    There is no separate bar material.
Glazing quantities (the window's area and volume in schedules) come from the window's dimensions and are not changed by a grid.
"""
from __future__ import annotations

from typing import Any, Mapping, Sequence

from ..tools.errors import BadRequest
from ..tools.validation import number
from . import geometry as G
from . import window_ops as WO

MAX_BARS = 20
MIN_PANE = 0.02                      # m: the smallest pane a grid may leave
MIN_BAR, MAX_BAR = 0.003, 0.2        # m: bar width and depth
DEFAULT_WIDTH, DEFAULT_DEPTH = 0.025, 0.03
PROFILES = ("rect", "sdrw")
KEYS = ("grid_enabled", "grid_h", "grid_v", "grid_width", "grid_depth", "grid_profile", "grid_profile_source", "grid_offset", "grid_clearance", "panel_glazing")
SASH_FIELDS = ("grid_h", "grid_v")


def _m(meta: Mapping[str, Any], key: str, default: Any = None) -> Any:
    return WO.m(meta, key, default)


def count(value: Any, label: str) -> int:
    """A bar count: a whole number from 0 to MAX_BARS (the UI sends it as text)."""
    n: Any = value
    if isinstance(value, str):
        try:
            n = int(value.strip())
        except ValueError:
            n = None
    elif isinstance(value, float) and value == value and abs(value) != float("inf") and value == int(value):
        n = int(value)
    if isinstance(n, bool) or not isinstance(n, int) or not 0 <= n <= MAX_BARS:
        raise BadRequest(f"{label} must be a whole number from 0 to {MAX_BARS}", hint=f"A grid has at most {MAX_BARS} bars each way")
    return n


def settings(meta: Mapping[str, Any], d: Mapping[str, Any] | None = None) -> dict[str, Any]:
    over = (d or {}).get("overrides") or {}
    return {"enabled": bool(_m(meta, "grid_enabled", False)),
            "h": count(over["grid_h"] if over.get("grid_h") is not None else _m(meta, "grid_h", 1), "Horizontal bars"),
            "v": count(over["grid_v"] if over.get("grid_v") is not None else _m(meta, "grid_v", 1), "Vertical bars"),
            "width": float(_m(meta, "grid_width", DEFAULT_WIDTH)), "depth": float(_m(meta, "grid_depth", DEFAULT_DEPTH)), "profile": _m(meta, "grid_profile", "rect"),
            "section": _m(meta, "grid_section"), "offset": float(_m(meta, "grid_offset", 0.0)), "clearance": float(_m(meta, "grid_clearance", 0.0))}


def values(project: Any, meta: Mapping[str, Any], key: str, value: Any, to_m: float = 0.001) -> dict[str, Any]:
    """The parameters one grid control writes; a value outside its limits is refused with the limit."""
    rect = {"grid_profile": "rect", "grid_section": None, "grid_section_source": None}
    if key == "grid_enabled":
        if isinstance(value, str):
            value = {"on": True, "off": False, "true": True, "false": False, "yes": True, "no": False}.get(value.lower(), value)
        if not isinstance(value, bool):
            raise BadRequest("The grid is on or off")
        return {"grid_enabled": value}
    if key in ("grid_h", "grid_v"):
        return {key: count(value, "Horizontal bars" if key == "grid_h" else "Vertical bars")}
    if key in ("grid_width", "grid_depth"):                                    # a typed size makes the profile a plain rectangle again
        return {key: number(value, "bar " + key[5:] + " (mm)", MIN_BAR * 1000, MAX_BAR * 1000) / 1000.0, **rect}
    if key == "grid_offset":
        return {key: number(value, "bar position across the sash (mm)", -500, 500) / 1000.0}
    if key == "grid_clearance":
        return {key: number(value, "clearance from the sash edge (mm)", 0, 500) / 1000.0}
    if key == "grid_profile":
        if value != "rect":
            raise BadRequest("Choose the .sdrw profile with grid_profile_source (a drawing and its closed profile)")
        return dict(rect)
    if key == "grid_profile_source":
        from . import elements as E
        if not isinstance(value, Mapping):
            raise BadRequest("The profile source is the drawing and the closed profile in it: {drawing, entity}")
        found = E._opening_profile_section(project, {"profile_drawing": value.get("drawing"), "profile_entity": value.get("entity")}, to_m)
        if found is None:
            raise BadRequest("Choose a closed profile in a drawing")
        section, width, depth, source = found
        if not (MIN_BAR <= width <= MAX_BAR and MIN_BAR <= depth <= MAX_BAR):
            raise BadRequest(f"The profile is {width * 1000:.1f} × {depth * 1000:.1f} mm; a grid bar is between {MIN_BAR * 1000:.0f} and {MAX_BAR * 1000:.0f} mm each way")
        return {"grid_profile": "sdrw", "grid_section": section, "grid_section_source": source, "grid_width": width, "grid_depth": depth}
    if key == "panel_glazing":                                                  # the rectangle a person confirms for a custom panel, in mm from the leaf centre
        from . import panel_assets as PA
        return PA._clean_options({key: value})
    raise BadRequest(f"'{key}' is not a glazing grid setting")


def _section(cfg: Mapping[str, Any]) -> list[tuple[float, float]]:
    """The bar's section in (across the bar, depth), centred on the bar's axis."""
    if cfg["profile"] == "sdrw" and cfg.get("section"):
        pts = [(float(a), float(b)) for a, b in cfg["section"]]
        mid = (min(p[0] for p in pts) + max(p[0] for p in pts)) / 2
        return [(p[0] - mid, p[1]) for p in pts]
    w, t = cfg["width"] / 2, cfg["depth"] / 2
    return [(-w, -t), (w, -t), (w, t), (-w, t)]


def _wide(section: Sequence[tuple[float, float]]) -> float:
    return max(p[0] for p in section) - min(p[0] for p in section)


def _positive(mesh: G.Mesh) -> G.Mesh:
    verts, faces = mesh
    volume = sum(verts[a][0] * (verts[b][1] * verts[c][2] - verts[b][2] * verts[c][1]) - verts[a][1] * (verts[b][0] * verts[c][2] - verts[b][2] * verts[c][0])
                 + verts[a][2] * (verts[b][0] * verts[c][1] - verts[b][1] * verts[c][0]) for a, b, c in faces) / 6.0
    return (verts, [[a, c, b] for a, b, c in faces]) if volume < 0 else (verts, faces)


def pane_size(region: Sequence[float], cfg: Mapping[str, Any]) -> tuple[float, float]:
    """The width and height of one pane for this region and grid."""
    x0, x1, z0, z1 = region
    bar = _wide(_section(cfg))
    return ((x1 - x0) - cfg["v"] * bar) / (cfg["v"] + 1), ((z1 - z0) - cfg["h"] * bar) / (cfg["h"] + 1)


def check(region: Sequence[float], cfg: Mapping[str, Any], label: str = "The grid") -> None:
    """Refuse a count whose panes would be narrower than MIN_PANE, naming the most that fits."""
    pw, ph = pane_size(region, cfg)
    bar = _wide(_section(cfg))
    x0, x1, z0, z1 = region
    if pw < MIN_PANE - 1e-9:
        fit = max(0, int(((x1 - x0) - MIN_PANE) // (bar + MIN_PANE)))
        raise BadRequest(f"{label} would leave panes {max(pw, 0) * 1000:.0f} mm wide (at least {MIN_PANE * 1000:.0f} mm are needed)", hint=f"Use at most {fit} vertical bars here, or narrower bars")
    if ph < MIN_PANE - 1e-9:
        fit = max(0, int(((z1 - z0) - MIN_PANE) // (bar + MIN_PANE)))
        raise BadRequest(f"{label} would leave panes {max(ph, 0) * 1000:.0f} mm high (at least {MIN_PANE * 1000:.0f} mm are needed)", hint=f"Use at most {fit} horizontal bars here, or narrower bars")


def bars(region: Sequence[float], y: float, cfg: Mapping[str, Any]) -> list[G.Mesh]:
    """The bars of a grid in the region ``(x0, x1, z0, z1)`` of the wall's frame, centred on ``y``: the vertical bars whole, the horizontal bars between them."""
    c = cfg["clearance"]
    x0, x1, z0, z1 = region[0] + c, region[1] - c, region[2] + c, region[3] - c
    if x1 - x0 < 2 * MIN_PANE or z1 - z0 < 2 * MIN_PANE:
        raise BadRequest("The glazing region is too small for a grid", hint="Reduce the clearance or enlarge the window")
    check((x0, x1, z0, z1), cfg)
    section = _section(cfg)
    half = _wide(section) / 2
    yy = y + cfg["offset"]
    out: list[G.Mesh] = []
    xs = [x0 + (x1 - x0) * (i + 1) / (cfg["v"] + 1) for i in range(cfg["v"])]
    zs = [z0 + (z1 - z0) * (j + 1) / (cfg["h"] + 1) for j in range(cfg["h"])]
    for xc in xs:                                                              # vertical bars: the whole height
        v, f = G.prism(section, z0, z1)
        out.append(_positive(([[xc + s, yy + d, t] for s, d, t in v], f)))
    edges = [x0] + [e for xc in xs for e in (xc - half, xc + half)] + [x1]     # the horizontal bars run between the verticals' faces
    spans = [(edges[i], edges[i + 1]) for i in range(0, len(edges), 2)]
    for zc in zs:
        for a, b in spans:
            v, f = G.prism(section, a, b)
            out.append(_positive(([[t, yy + d, zc + s] for s, d, t in v], f)))
    return out


def sash_bars(project: Any, meta: Mapping[str, Any], d: Mapping[str, Any], lay: Mapping[str, Any]) -> list[G.Mesh]:
    """The bars of one sash (called while the window is built). Nothing for a sash with no bars."""
    from . import panel_assets as PA
    cfg = settings(meta, d)
    if not cfg["enabled"] or (cfg["h"] == 0 and cfg["v"] == 0):
        return []
    region = PA.glazing_region(project, meta, d, lay)
    if region is None:
        raise BadRequest(f"The custom panel of sash {d['id']} has no glazing region for the grid",
                         hint="Name a part of the panel 'Glazing' in the .sgeo file, or give the glazing rectangle in the Panel / Leaf properties")
    return bars(region, d["y"], cfg)


def rows(project: Any, oid: str, meta: Mapping[str, Any], descs: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    from . import panel_assets as PA
    cfg = settings(meta)
    out: list[dict[str, Any]] = [{"key": "grid_enabled", "label": "Glazing grid", "type": "choice", "value": "on" if cfg["enabled"] else "off",
                                  "choices": [{"value": "off", "label": "Off"}, {"value": "on", "label": "On"}]}]
    if not cfg["enabled"]:
        return out
    out += [{"key": "grid_h", "label": "Horizontal bars (rows − 1)", "type": "number", "value": cfg["h"], "min": 0, "max": MAX_BARS, "step": 1},
            {"key": "grid_v", "label": "Vertical bars (columns − 1)", "type": "number", "value": cfg["v"], "min": 0, "max": MAX_BARS, "step": 1},
            {"label": "Panes", "type": "readonly", "value": f"{cfg['h'] + 1} rows × {cfg['v'] + 1} columns"},
            {"key": "grid_profile", "label": "Bar profile", "type": "choice", "value": cfg["profile"], "choices": [{"value": "rect", "label": "Rectangle"}, {"value": "sdrw", "label": "From a drawing (.sdrw profile)"}]},
            {"key": "grid_width", "label": "Bar width", "type": "number", "unit": "mm", "value": round(cfg["width"] * 1000, 3)},
            {"key": "grid_depth", "label": "Bar depth", "type": "number", "unit": "mm", "value": round(cfg["depth"] * 1000, 3)},
            {"key": "grid_clearance", "label": "Clearance from the sash edge", "type": "number", "unit": "mm", "value": round(cfg["clearance"] * 1000, 3)},
            {"key": "grid_offset", "label": "Position across the sash (+ toward far face)", "type": "number", "unit": "mm", "value": round(cfg["offset"] * 1000, 3)},
            {"label": "Bar material", "type": "readonly", "value": "Same as the window (SGEO holds one material per object)"}]
    if len(descs) > 1:
        over = WO.overrides_of(meta)
        for d in descs:
            for field, label, base in (("grid_h", "horizontal bars", cfg["h"]), ("grid_v", "vertical bars", cfg["v"])):
                out.append({"key": f"sash:{d['id']}:{field}", "label": f"Sash {d['id']}: {label}", "type": "number", "value": (over.get(d["id"]) or {}).get(field),
                            "placeholder": f"window: {base}", "min": 0, "max": MAX_BARS, "step": 1})
    if PA.status(project, meta)[0] == "asset":
        out.append({"key": "panel_glazing", "label": "Glazing rectangle of the custom panel (left, bottom, right, top; mm from the leaf centre)", "type": "rect",
                    "value": _m(meta, "panel_glazing"), "note": "Used when the panel file has no glazing region"})
    return out
