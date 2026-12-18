"""Finite SGEO construction datums. Coordinates are stored in metres."""
from __future__ import annotations

import math

from typing import Any

from ..tools.errors import BadRequest
from ..tools.validation import number, text
from . import elements as E

HERE = [0, 0, 1]
DEFAULT_ORIENTATION = [0, 0, 1]
DEFAULT_LEVEL = 0.0
DEFAULT_SCALE = 0.001  # mm to m
DEFAULT_LENGTH = 1.0
DEFAULT_ANGLE = 0.0
DEFAULT_INCLINATION = 0.0
DEFAULT_BEARING = 0.0
DEFAULT_SWEEP = 90.0
DEFAULT_RADIUS = 1.0
DEFAULT_ARC_POINTS = 8


def _point(raw, scale, z=DEFAULT_LEVEL):
    if not isinstance(raw, (list, tuple)) or len(raw) not in (2, 3):
        raise BadRequest("Choose a point with two or three coordinates")
    values = [scale * number(v, "coordinate", -1e9, 1e9) for v in raw]
    return values if len(values) == 3 else [*values, z]


def _unit(v):
    length = math.hypot(*v)
    if length < 1e-10:
        raise BadRequest("The line and its orientation must define a work plane")
    return [x / length for x in v]


def _cross(a, b):
    return [a[1]*b[2]-a[2]*b[1], a[2]*b[0]-a[0]*b[2], a[0]*b[1]-a[1]*b[0]]


def planes(oid, a, b, orientation):
    tangent = _unit([y-x for x, y in zip(a, b)])
    side = _unit(_cross(orientation, tangent))
    normal = _cross(tangent, side)
    return [{"id": f"{oid}/{role}", "origin": list(origin), "normal": axis}
            for role, origin, axis in (("longitudinal", a, normal), ("perpendicular", a, side),
                                        ("start", a, tangent), ("end", b, tangent))]


def update(project: Any, p, scale, oid=None):
    old = E.meta_of(project, oid) if oid else {}
    if E.m(old, "pinned"):
        raise BadRequest("Unpin the reference before editing it")
    if oid and E.m(old, "category") != "reference_line":
        raise BadRequest("Select a reference line")

    start, end = (E.m(old, key) for key in ("start", "end"))
    level = project.level(p["level"])["elevation"] if p.get("level") else DEFAULT_LEVEL
    if "start" in p:
        start = _point(p["start"], scale, start[2] if start else level)
    if "end" in p:
        end = _point(p["end"], scale, end[2] if end else level)

    has_dims = any(key in p for key in ("length", "angle", "inclination"))
    if has_dims and "start" in p and "end" in p:
        raise BadRequest("Edit endpoints or dimensions in one operation")

    if has_dims and (start is None or end is None):
        # Derive the missing endpoint from dimensions, using the given anchor or HERE.
        if start is None and end is None:
            start = _point(HERE, scale, level)
        length = number(p["length"], "length", 1e-8, 1e9) * scale if "length" in p else DEFAULT_LENGTH
        az = math.radians(number(p["angle"], "angle", -360, 360)) if "angle" in p else math.radians(DEFAULT_ANGLE)
        el = math.radians(number(p["inclination"], "inclination", -90, 90)) if "inclination" in p else math.radians(DEFAULT_INCLINATION)
        unit = [math.cos(el)*math.cos(az), math.cos(el)*math.sin(az), math.sin(el)]
        if start is None:
            start = [x - length*d for x, d in zip(end, unit)]
        if end is None:
            end = [x + length*d for x, d in zip(start, unit)]
    elif has_dims:
        if "end" in p or "start" in p:
            raise BadRequest("Edit endpoints or dimensions in one operation")
        delta = [y-x for x, y in zip(start, end)]
        length = number(p["length"], "length", 1e-8, 1e9) * scale if "length" in p else math.hypot(*delta)
        az = math.radians(number(p["angle"], "angle", -360, 360)) if "angle" in p else math.atan2(delta[1], delta[0])
        el = math.radians(number(p["inclination"], "inclination", -90, 90)) if "inclination" in p else math.atan2(delta[2], math.hypot(*delta[:2]))
        unit = [math.cos(el)*math.cos(az), math.cos(el)*math.sin(az), math.sin(el)]
        if p.get("hold", "start") == "end":
            start = [x-length*d for x, d in zip(end, unit)]
        else:
            end = [x+length*d for x, d in zip(start, unit)]

    if start is None or end is None:
        raise BadRequest("Choose both endpoints")
    if math.dist(start, end) < 1e-6:
        raise BadRequest("Choose distinct reference line endpoints")

    axis = _unit([y-x for x, y in zip(start, end)])
    orientation = E.m(old, "orientation") or (DEFAULT_ORIENTATION if abs(axis[2]) < .999 else [0, 1, 0])
    if "orientation" in p:
        orientation = _unit(_point(p["orientation"], 1))

    planes(oid or "", start, end, orientation)
    if oid is None:
        oid = project.model.add_group(name=text(p.get("name", "Reference line"), "name", 80))
    E._attach(project, oid, {"category": "reference_line", "type": "Reference Line",
                             "start": start, "end": end, "orientation": orientation})
    return {"id": oid, "planes": planes(oid, start, end, orientation)}


def properties(project, oid, out):
    meta = E.meta_of(project, oid)
    a, b = E.m(meta, "start"), E.m(meta, "end")
    d = [y-x for x, y in zip(a, b)]
    rows = [{"key": f"{key}_{axis}", "label": f"{key.title()} {axis.upper()}",
             "value": v*1000, "unit": "mm", "type": "number"}
            for key, point in (("start", a), ("end", b)) for axis, v in zip("xyz", point)]
    for key, unit, value in (("length", "mm", math.hypot(*d)*1000),
                             ("angle", "°", math.degrees(math.atan2(d[1], d[0]))),
                             ("inclination", "°", math.degrees(math.atan2(d[2], math.hypot(*d[:2]))))):
        rows.append({"key": key, "label": key.title(), "type": "number", "unit": unit, "value": value})
    out["top"] = [{"key": "name", "label": "Name", "type": "text", "value": project.model.get(oid)["name"]}]
    out["groups"] = [{"title": "Reference geometry", "rows": rows}]
    out["groups"].append({"title": "Constraints", "rows": [
        {"key": "pinned", "type": "choice", "label": "Position",
         "value": "pinned" if E.m(meta, "pinned") else "free",
         "choices": [{"value": "pinned", "label": "Pinned"}, {"value": "free", "label": "Free"}]}]})
    from . import wall_locks as WL
    out["groups"].append({"title": "Walls locked to this line", "rows": WL.target_rows(project, oid)})
    return out


def set_property(project, oid, key, value):
    if key in ("length", "angle", "inclination"):
        return update(project, {key: value}, DEFAULT_SCALE, oid)
    for prefix in ("start", "end"):
        for index, axis in enumerate("xyz"):
            if key == f"{prefix}_{axis}":
                pt = list(E.m(E.meta_of(project, oid), prefix))
                pt[index] = number(value, key, -1e9, 1e9) * DEFAULT_SCALE
                return update(project, {prefix: pt}, 1, oid)
    raise BadRequest("Choose an editable reference line property")


def arc(project, p, scale, oid=None):
    """Horizontal circular datum, controlled by centre, radius, bearing and signed sweep."""
    old = E.meta_of(project, oid) if oid else {}
    if E.m(old, "pinned"):
        raise BadRequest("Unpin the reference before editing it")
    if oid and E.m(old, "category") != "reference_arc":
        raise BadRequest("Select a reference arc")

    level = project.level(p["level"])["elevation"] if p.get("level") else DEFAULT_LEVEL
    centre = _point(p["centre"], scale, level) if "centre" in p else E.m(old, "centre")
    if centre is None:
        raise BadRequest("Choose the centre of the reference arc")

    if "radius" in p:
        radius = number(p["radius"], "radius", 1e-6 / scale, 1e9) * scale
    else:
        radius = E.m(old, "radius") or DEFAULT_RADIUS

    bearing = number(p.get("bearing", E.m(old, "bearing", DEFAULT_BEARING)), "bearing", -360, 360)
    sweep = number(p.get("sweep", E.m(old, "sweep", DEFAULT_SWEEP)), "sweep", -360, 360)
    if abs(sweep) < 1e-6 or abs(sweep) >= 360:
        raise BadRequest("Choose a nonzero arc sweep shorter than a full turn")

    if oid is None:
        oid = project.model.add_group(name=text(p.get("name", "Reference arc"), "name", 80))
    E._attach(project, oid, {"category": "reference_arc", "type": "Reference Arc",
                             "centre": centre, "radius": radius, "bearing": bearing, "sweep": sweep})
    return {"id": oid}


def polyline(project, p, scale, oid=None):
    if oid:
        meta = E.meta_of(project, oid)
        if E.m(meta, "category") != "reference_polyline" or E.m(meta, "pinned"):
            raise BadRequest("Choose an unpinned reference polyline")
    raw = p.get("points")
    if not isinstance(raw, (list, tuple)) or len(raw) < 2:
        raise BadRequest("Choose at least two reference vertices")
    z = project.level(p["level"])["elevation"] if p.get("level") else DEFAULT_LEVEL
    points = [_point(q, scale, z) for q in raw]
    if any(math.dist(a, b) < 1e-6 for a, b in zip(points, points[1:])):
        raise BadRequest("Adjacent reference vertices must be distinct")
    if oid is None:
        oid = project.model.add_group(name=text(p.get("name", "Reference polyline"), "name", 80))
    E._attach(project, oid, {"category": "reference_polyline", "type": "Reference Polyline", "points": points})
    return {"id": oid}


def display_items(project):
    for category in ("reference_line", "reference_arc", "reference_polyline"):
        for oid in E.all_ids(project.model, metadata={f"{E.NS}:category": category}):
            obj = project.model.get(oid)
            meta = obj["metadata"]
            if category == "reference_line":
                points = [E.m(meta, "start"), E.m(meta, "end")]
            elif category == "reference_polyline":
                points = E.m(meta, "points")
            else:
                x, y, z = E.m(meta, "centre")
                r, start, sweep = (E.m(meta, k) for k in ("radius", "bearing", "sweep"))
                n = max(DEFAULT_ARC_POINTS, math.ceil(abs(sweep) / 4))
                angles = (math.radians(start + sweep * i / n) for i in range(n + 1))
                points = [[x+r*math.cos(a), y+r*math.sin(a), z] for a in angles]
            yield {"id": oid, "category": category, "name": obj["name"], "points": points}


def curve_properties(project, oid, out):
    meta = E.meta_of(project, oid)
    poly = E.m(meta, "category") == "reference_polyline"
    if poly:
        rows = [{"key": f"vertex_{i}_{axis}", "label": f"Vertex {i + 1} {axis.upper()}",
                 "unit": "mm", "type": "number", "value": v * 1000}
                for i, point in enumerate(E.m(meta, "points")) for axis, v in zip("xyz", point)]
    else:
        rows = [{"key": k, "label": k.title(), "unit": unit, "type": "number", "value": E.m(meta, k)*factor}
                for k, unit, factor in (("radius", "mm", 1000), ("bearing", "°", 1), ("sweep", "°", 1))]
    out["top"] = [{"key": "name", "label": "Name", "type": "text", "value": project.model.get(oid)["name"]}]
    out["groups"] = [{"title": "Polyline vertices" if poly else "Arc geometry", "rows": rows}]
    out["groups"].append({"title": "Constraints", "rows": [
        {"key": "pinned", "type": "choice", "label": "Position",
         "value": "pinned" if E.m(meta, "pinned") else "free",
         "choices": [{"value": "pinned", "label": "Pinned"}, {"value": "free", "label": "Free"}]}]})
    return out


PLANE_ROLES = ("longitudinal", "perpendicular", "start", "end")


def frame(project, host, role):
    if E.category(project, host) != "reference_line" or role not in PLANE_ROLES:
        raise BadRequest("Choose a straight reference line and one of its four planes")
    meta = E.meta_of(project, host)
    a, b = E.m(meta, "start"), E.m(meta, "end")
    along = _unit([y-x for x, y in zip(a, b)])
    side = _unit(_cross(E.m(meta, "orientation"), along))
    up = _cross(along, side)
    if role == "longitudinal":
        return a, along, side, up
    if role == "perpendicular":
        return a, along, up, [-v for v in side]
    return b if role == "end" else a, side, up, along


def world(basis, local):
    origin, *axes = basis
    return [o + sum(local[j]*axes[j][i] for j in range(3)) for i, o in enumerate(origin)]


def place_on_plane(project, p, scale):
    host = text(p.get("host"), "host", 80)
    role = p.get("plane")
    basis = frame(project, host, role)
    local = [_point(p.get(key), scale) for key in ("start", "end")]
    if any(q[2] != 0 for q in local):
        raise BadRequest("Work-plane coordinates require zero normal offset")
    a, b = [world(basis, pt) for pt in local]
    if p.get("wall"):
        if abs(a[2]-b[2]) > 1e-7 or abs(a[2]-project.level(p.get("level"))["elevation"]) > 1e-7:
            raise BadRequest("A wall baseline must lie at its selected level elevation")
        result = project._commands["model.add_wall"](project, {**p, "start": [v/scale for v in a[:2]],
                                                                         "end": [v/scale for v in b[:2]]})
    else:
        result = update(project, {"start": a, "end": b, "orientation": basis[3]}, 1)
    project.manifest.setdefault("reference_hosts", {})[result["id"]] = {
        "host": host, "plane": role, "points": local}
    return result


def move_hosted_references(project, moved, delta):
    links = project.manifest.get("reference_hosts", {})
    moved = set(moved)
    for oid in moved.intersection(links):
        if E.category(project, oid) != "reference_line":
            continue
        link = links[oid]
        ancestor = link["host"]
        while ancestor in links and ancestor not in moved:
            ancestor = links[ancestor]["host"]
        if ancestor in moved:
            continue
        _, u, v, normal = frame(project, link["host"], link["plane"])
        def component(axis):
            return sum(a*b for a, b in zip(delta, axis))
        if abs(component(normal)) > 1e-7:
            raise BadRequest("Detach the reference to move it off its work plane")
        du, dv = component(u), component(v)
        link["points"] = [[x+du, y+dv, z] for x, y, z in link["points"]]


def reverse_wall(project, oid):
    """A hosted wall's path was reversed: its stored work-plane points swap too, or re-evaluating the host would turn the wall back (but not its openings)."""
    link = project.manifest.get("reference_hosts", {}).get(oid)
    if link:
        link["points"] = link["points"][::-1]


def reconcile(project):
    """Re-evaluate a hosted baseline after its parent. Cycles and lost hosts abort the transaction."""
    links = project.manifest.get("reference_hosts", {})
    done = set()
    for target in tuple(links):
        if not E.alive(project, target):
            del links[target]
            continue
        chain = []
        seen = set()
        oid = target
        while oid in links and oid not in done:
            if oid in seen:
                raise BadRequest("Circular reference-plane hosting")
            chain.append(oid)
            seen.add(oid)
            oid = links[oid]["host"]
        for child in reversed(chain):
            link = links[child]
            if not E.alive(project, link["host"]):
                raise BadRequest("Detach dependent elements before deleting their reference line")
            basis = frame(project, link["host"], link["plane"])
            a, b = [world(basis, point) for point in link["points"]]
            meta = E.meta_of(project, child)
            if E.category(project, child) == "wall":
                z = project.level(E.m(meta, "level"))["elevation"]
                if max(abs(a[2]-z), abs(b[2]-z)) > 1e-7:
                    raise BadRequest("The hosted wall would leave its level. Detach it or keep its baseline horizontal.")
                if any(math.dist(E.m(meta, key), q[:2]) > 1e-9 for key, q in (("start", a), ("end", b))):
                    E.stretch_wall(project, child, (a[0], a[1]), (b[0], b[1]))
            elif any(math.dist(E.m(meta, key), q) > 1e-9 for key, q in (("start", a), ("end", b), ("orientation", basis[3]))):
                update(project, {"start": a, "end": b, "orientation": basis[3]}, 1, child)
            done.add(child)


# ------------------------------------------------------------------------------------------------------------------------- detach
def _detach_tree(project, oid):
    """Remove an element and everything hosted on it, recursively, along with all reference links."""
    links = project.manifest.get("reference_hosts", {})
    links.pop(oid, None)
    for child, link in tuple(links.items()):
        if link["host"] == oid:
            _detach_tree(project, child)
    project._commands["model.delete"](project, {"id": oid})
    return {"id": oid}


def detach(project, oid):
    """Remove a reference line and any elements hosted on it, recursively."""
    return _detach_tree(project, oid)


def detach_arc(project, oid):
    """Remove a reference arc and any elements hosted on it, recursively."""
    return _detach_tree(project, oid)


def detach_hosted(project, oid):
    """Remove a hosted element (and anything it in turn hosts) along with its reference link."""
    return _detach_tree(project, oid)
