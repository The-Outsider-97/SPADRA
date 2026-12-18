"""Locks between a wall and a line: the end or a face of a wall held to a grid line, a reference line or another wall's centre line.

A lock is a relation that holds both ways. When the wall moves, is shortened or is lengthened, the line it is locked to moves with it; when the line moves, the wall
follows. Nothing is stored about *who* moved: after every command (``reconcile``, run inside the command, so Undo takes the lock and everything it moved back together)
each lock is checked against the state it was last in. If the lock no longer holds, the side that did not change is brought back to it. If both sides changed and the lock
no longer holds, the command is refused with the names of both, because there is no way to know which one was meant.

What is held
    ``start`` / ``end``: that end of the wall's centre line stays at a set distance (the *offset*, 0 = on the line) from the target line (taken as infinite). The wall's end
    slides along the wall's own direction to follow a line that moves (so the wall is shortened or lengthened); it moves straight across only when the wall is nearly parallel
    to the line, where sliding along it has no meaning. The line is moved straight across to follow an end that moved.
    ``axis`` / ``left`` / ``right``: the centre line, or the far (left of the path) or near (right) face, lies along the target line at the offset. The wall is moved to the line
    (both ends straight across, which also turns it parallel); the line is moved and turned to follow a wall that moved or turned, keeping its own extent.

A wall end may have one lock, and a wall may have an end lock and a line lock together (a wall on a grid line whose end is held to the crossing grid line).
"""
from __future__ import annotations

import math
from typing import Any, Mapping, Sequence

from . import elements as E
from ..tools.errors import BadRequest, NotFound
from ..tools.validation import number, text

PARTS = ("start", "end", "axis", "left", "right")
LABELS = {"start": "Start", "end": "End", "axis": "Centre line", "left": "Left (far) face", "right": "Right (near) face"}
TARGETS = ("grid", "reference_line", "wall")
KIND_NAMES = {"grid": "grid", "reference_line": "reference line", "wall": "wall"}
SIDE = {"axis": 0.0, "left": 1.0, "right": -1.0}
TOL = 1e-6                          # m: a lock this close to holding holds
SAME = 1e-9                         # m: a point that moved less than this has not moved
PARALLEL = 0.05                     # sine of the angle under which an end slid along the wall would go a very long way: it is moved straight across instead
MIN_WALL = 0.01                     # m
KEY = "wall_locks"

Point = tuple[float, float]


# ---------------------------------------------------------------------------------------------------------------------------------- geometry
def _locks(project: Any) -> dict[str, dict[str, Any]]:
    return project.manifest.setdefault(KEY, {})


def _unit_normal(a: Point, b: Point) -> tuple[Point, Point]:
    d = math.dist(a, b)
    if d < 1e-12:
        raise BadRequest("A line needs two points that are not the same")
    u = ((b[0] - a[0]) / d, (b[1] - a[1]) / d)
    return u, (-u[1], u[0])


def _name(project: Any, oid: str) -> str:
    return project.model.get(oid)["name"] or oid


def target_line(project: Any, tid: str) -> tuple[Point, Point]:
    """The target's line in plan (metres): a grid's, a reference line's (its plan view) or a wall's centre line."""
    if not E.alive(project, tid):
        raise NotFound(f"{tid} does not exist")
    meta = E.meta_of(project, tid)
    cat = E.m(meta, "category")
    if cat not in TARGETS:
        raise BadRequest(f"{_name(project, tid)} is not a grid, a reference line or a wall", hint="A wall is locked to a grid, a reference line or the centre line of another wall")
    a, b = E.m(meta, "start"), E.m(meta, "end")
    return (float(a[0]), float(a[1])), (float(b[0]), float(b[1]))


def wall_points(project: Any, wid: str, part: str) -> list[Point]:
    """The locked end (one point) or the line along the wall that is held (two points), in plan."""
    meta = E.meta_of(project, wid)
    s, e = E.m(meta, "start"), E.m(meta, "end")
    s, e = (float(s[0]), float(s[1])), (float(e[0]), float(e[1]))
    if part == "start":
        return [s]
    if part == "end":
        return [e]
    t = float(E.m(meta, "thickness"))
    _, n = _unit_normal(s, e)
    k = SIDE[part] * t / 2
    return [(s[0] + n[0] * k, s[1] + n[1] * k), (e[0] + n[0] * k, e[1] + n[1] * k)]


def signed(p: Point, a: Point, b: Point) -> float:
    """The distance of ``p`` from the line a→b, positive to the left of its direction."""
    _, n = _unit_normal(a, b)
    return (p[0] - a[0]) * n[0] + (p[1] - a[1]) * n[1]


def _line_key(a: Point, b: Point) -> tuple[float, float, float]:
    """The line itself (its normal and position), not how far it extends: moving a grid's end along it does not move the line."""
    _, n = _unit_normal(a, b)
    return n[0], n[1], n[0] * a[0] + n[1] * a[1]


def _close(x: Sequence[float], y: Sequence[float], tol: float = SAME) -> bool:
    return len(x) == len(y) and all(abs(p - q) <= tol for p, q in zip(x, y))


def snapshot(project: Any, rec: Mapping[str, Any]) -> dict[str, list[float]]:
    a, b = target_line(project, rec["target"])
    pts = wall_points(project, rec["wall"], rec["part"])
    meta = E.meta_of(project, rec["wall"])
    return {"w": [c for p in pts for c in p] + ([float(E.m(meta, "thickness"))] if rec["part"] in SIDE else []), "g": list(_line_key(a, b))}


def held(rec: Mapping[str, Any]) -> float:
    """The signed distance the lock holds, along the line's own left normal. ``offset`` is what the person reads: positive is on the side the wall reaches (an end that is past
    the line, a face that lies toward the wall's left), whichever way the line was drawn, so ``side`` (+1 or -1, fixed when the lock is made) turns one into the other."""
    return rec["offset"] * rec.get("side", 1)


def residual(project: Any, rec: Mapping[str, Any]) -> list[float]:
    a, b = target_line(project, rec["target"])
    return [signed(p, a, b) - held(rec) for p in wall_points(project, rec["wall"], rec["part"])]


# ----------------------------------------------------------------------------------------------------------------------------- moving a side
def _move_target(project: Any, tid: str, a: Point, b: Point) -> None:
    """Put the target line at a→b (its end points in plan; a reference line keeps its heights)."""
    meta = E.meta_of(project, tid)
    cat = E.m(meta, "category")
    if math.dist(a, b) < MIN_WALL:
        raise BadRequest(f"{_name(project, tid)} would be shorter than 10 mm")
    if cat == "grid":
        E._attach(project, tid, {"start": [a[0], a[1]], "end": [b[0], b[1]]})
    elif cat == "reference_line":
        if E.m(meta, "pinned"):
            raise BadRequest(f"{_name(project, tid)} is pinned, so the wall locked to it cannot move it", hint="Unpin the reference line, or unlock the wall")
        from . import reference_lines as RL
        s, e = E.m(meta, "start"), E.m(meta, "end")
        RL.update(project, {"start": [a[0], a[1], s[2]], "end": [b[0], b[1], e[2]]}, 1, tid)
    else:
        E.stretch_wall(project, tid, a, b)


def _move_wall_ends(project: Any, wid: str, start: Point | None, end: Point | None) -> None:
    E.stretch_wall(project, wid, start, end)


def drive_wall(project: Any, rec: Mapping[str, Any]) -> None:
    """Bring the wall to the lock (the line stays where it is)."""
    a, b = target_line(project, rec["target"])
    wid, part, off = rec["wall"], rec["part"], held(rec)
    _, n = _unit_normal(a, b)
    meta = E.meta_of(project, wid)
    s, e = E.m(meta, "start"), E.m(meta, "end")
    s, e = (float(s[0]), float(s[1])), (float(e[0]), float(e[1]))
    if part in ("start", "end"):
        moving, fixed = (s, e) if part == "start" else (e, s)
        u, _ = _unit_normal(fixed, moving) if math.dist(fixed, moving) > 1e-12 else ((1.0, 0.0), (0.0, 1.0))
        across = u[0] * n[0] + u[1] * n[1]
        if abs(across) > PARALLEL:                                                      # slide along the wall's own direction: the wall gets shorter or longer
            t = (off - signed(fixed, a, b)) / across
            if t < MIN_WALL:
                raise BadRequest(f"{_name(project, wid)} would be {max(t, 0.0) * 1000:.0f} mm long or turned back on itself with its {part} on {_name(project, rec['target'])}",
                                 hint="Move the line to the other side of the wall's other end, or unlock the wall")
            new = (fixed[0] + u[0] * t, fixed[1] + u[1] * t)
        else:                                                                          # nearly parallel: straight across
            d = off - signed(moving, a, b)
            new = (moving[0] + n[0] * d, moving[1] + n[1] * d)
        if math.dist(new, moving) > SAME:
            _move_wall_ends(project, wid, new if part == "start" else None, new if part == "end" else None)
        return
    pts = wall_points(project, wid, part)
    moved = [(p[0] + n[0] * (off - signed(p, a, b)), p[1] + n[1] * (off - signed(p, a, b))) for p in pts]
    if math.dist(*moved) < MIN_WALL:
        raise BadRequest(f"{_name(project, wid)} would be shorter than 10 mm")
    _, nw = _unit_normal(*moved)
    k = SIDE[part] * float(E.m(meta, "thickness")) / 2
    centre = [(p[0] - nw[0] * k, p[1] - nw[1] * k) for p in moved]
    if not (_close(centre[0], s) and _close(centre[1], e)):
        _move_wall_ends(project, wid, centre[0], centre[1])


def drive_target(project: Any, rec: Mapping[str, Any]) -> None:
    """Bring the line to the lock (the wall stays where it is)."""
    tid = rec["target"]
    a, b = target_line(project, tid)
    part, off = rec["part"], held(rec)
    _, n = _unit_normal(a, b)
    if part in ("start", "end"):
        p = wall_points(project, rec["wall"], part)[0]
        d = signed(p, a, b) - off                                                       # the line moves across by this much, and the wall end is then ``off`` from it
        _move_target(project, tid, (a[0] + n[0] * d, a[1] + n[1] * d), (b[0] + n[0] * d, b[1] + n[1] * d))
        return
    p0, p1 = wall_points(project, rec["wall"], part)
    u, _ = _unit_normal(p0, p1)
    if u[0] * (b[0] - a[0]) + u[1] * (b[1] - a[1]) < 0:                                 # keep the line's own direction
        u = (-u[0], -u[1])
    nn = (-u[1], u[0])
    q = (p0[0] - nn[0] * off, p0[1] - nn[1] * off)                                      # a point of the new line
    along = lambda pt: (pt[0] - q[0]) * u[0] + (pt[1] - q[1]) * u[1]                    # noqa: E731
    new = [(q[0] + u[0] * along(pt), q[1] + u[1] * along(pt)) for pt in (a, b)]
    if math.dist(*new) < MIN_WALL:
        new = [q, (q[0] + u[0] * max(math.dist(a, b), MIN_WALL), q[1] + u[1] * max(math.dist(a, b), MIN_WALL))]
    if not (_close(new[0], a) and _close(new[1], b)):
        _move_target(project, tid, new[0], new[1])


# -------------------------------------------------------------------------------------------------------------------------------- reconcile
def _enforce(project: Any, rec: dict[str, Any]) -> bool:
    now = snapshot(project, rec)
    res = residual(project, rec)
    if max(abs(r) for r in res) < TOL:
        return False
    wall_changed = not _close(now["w"], rec["snap"]["w"])
    line_changed = not _close(now["g"], rec["snap"]["g"])
    if wall_changed and line_changed:
        where = "on" if abs(rec["offset"]) < TOL else "%.0f mm from" % (rec["offset"] * 1000)
        raise BadRequest(f"{_name(project, rec['wall'])} and {_name(project, rec['target'])} were both moved, and the {LABELS[rec['part']].lower()} of the wall no longer lies "
                         f"{where} the {KIND_NAMES[E.category(project, rec['target'])]}", hint="Move one of them, or unlock the wall")
    if wall_changed and not line_changed:
        drive_target(project, rec)
    else:                                                                              # the line moved, or nothing did and the lock was left broken: the wall goes to the line
        drive_wall(project, rec)
    return True


def reverse_wall(project: Any, wid: str) -> None:
    """The wall's path was reversed without moving it: keep every lock holding the same physical end, face and line, so that nothing is dragged after it."""
    for rec in (project.manifest.get(KEY) or {}).values():
        if wid not in (rec["wall"], rec["target"]):
            continue
        if rec["target"] == wid:                                                        # the line's own left normal turned round
            rec["side"] = -rec.get("side", 1)
        elif rec["part"] in ("start", "end"):
            rec["part"] = "end" if rec["part"] == "start" else "start"
        else:                                                                           # left and right swap, and "toward the wall's left" is now the other way
            rec["part"] = {"left": "right", "right": "left"}.get(rec["part"], rec["part"])
            rec["side"], rec["offset"] = -rec.get("side", 1), -rec["offset"] or 0.0
        rec["snap"] = snapshot(project, rec)


def reconcile(project: Any) -> None:
    """After every command: drop locks whose wall or line is gone, hold the rest, and remember how things stand. A lock that cannot be held refuses the command."""
    locks = _locks(project)
    if not locks:
        return
    for lid, rec in list(locks.items()):
        if not E.alive(project, rec["wall"]) or not E.alive(project, rec["target"]):
            del locks[lid]
    for _ in range(len(locks) + 3):                                                    # a line shared by several walls moves them in turn; it settles in a few passes
        if not any([_enforce(project, rec) for rec in locks.values()]):
            break
    else:
        raise BadRequest("The wall locks of these walls and lines move each other in a circle", hint="Unlock one of them")
    for rec in locks.values():
        rec["snap"] = snapshot(project, rec)


# ------------------------------------------------------------------------------------------------------------------------------- commands
def _auto_part(project: Any, wid: str, tid: str) -> str:
    """Which part of the wall to lock to the line when none is named: a wall that runs along the line is held by the face (or the centre line) nearest to it, any other
    wall by the end nearest to it."""
    a, b = target_line(project, tid)
    s, e = (wall_points(project, wid, "start")[0], wall_points(project, wid, "end")[0])
    u, _ = _unit_normal(s, e)
    ut, _ = _unit_normal(a, b)
    if abs(u[0] * ut[1] - u[1] * ut[0]) < 0.05:
        return min(("axis", "left", "right"), key=lambda part: abs(signed(wall_points(project, wid, part)[0], a, b)))
    return "start" if abs(signed(s, a, b)) <= abs(signed(e, a, b)) else "end"


def lock(project: Any, p: Mapping[str, Any]) -> dict[str, Any]:
    """Lock a wall (``id``) to a line (``target``: a grid, a reference line or another wall). ``part`` is ``start``, ``end``, ``axis``, ``left`` or ``right``; left out, the
    part nearest to the line is chosen. ``offset`` (mm) is how far from the line the part is held (0: on it); with ``snap`` (the default) the wall goes there now, without
    it the lock holds the distance it has. A lock of the same part of the wall is replaced."""
    wid, tid = text(p.get("id"), "id", 80), text(p.get("target"), "target", 80)
    if not E.alive(project, wid) or E.category(project, wid) != "wall":
        raise BadRequest("Select a wall to lock")
    if wid == tid:
        raise BadRequest("A wall cannot be locked to itself")
    target_line(project, tid)
    part = str(p.get("part") or _auto_part(project, wid, tid))
    if part not in PARTS:
        raise BadRequest(f"part is one of: {', '.join(PARTS)}")
    snap = p.get("snap", True) not in (False, "false", "no", 0)
    for lid, rec in list(_locks(project).items()):
        if rec["wall"] == wid and rec["part"] == part:
            del _locks(project)[lid]
    a, b = target_line(project, tid)
    _, n = _unit_normal(a, b)
    meta = E.meta_of(project, wid)
    s, e = E.m(meta, "start"), E.m(meta, "end")
    if part in ("start", "end"):
        far, near = ((e, s) if part == "start" else (s, e))
        reach = _unit_normal((float(far[0]), float(far[1])), (float(near[0]), float(near[1])))[0]
    else:
        reach = _unit_normal((float(s[0]), float(s[1]), ), (float(e[0]), float(e[1])))[1]            # toward the wall's left
    side = 1 if reach[0] * n[0] + reach[1] * n[1] >= 0 else -1
    if p.get("offset") is not None:
        offset = number(p["offset"], "offset", -1e6, 1e6) / 1000.0
    elif snap:
        offset = 0.0
    else:
        res = [signed(q, a, b) for q in wall_points(project, wid, part)]
        if max(res) - min(res) > 1e-3:
            raise BadRequest("The wall is not parallel to the line, so there is no distance to hold", hint="Lock it with snap on, or choose an end instead")
        offset = side * sum(res) / len(res)
    project.manifest["wall_lock_seq"] = int(project.manifest.get("wall_lock_seq", 0)) + 1
    lid = f"wl-{project.manifest['wall_lock_seq']}"
    rec = {"id": lid, "wall": wid, "part": part, "target": tid, "offset": offset, "side": side}
    rec["snap"] = snapshot(project, rec)
    _locks(project)[lid] = rec
    drive_wall(project, rec)
    rec["snap"] = snapshot(project, rec)
    return {"id": lid, "wall": wid, "part": part, "target": tid, "offset": offset}


def unlock(project: Any, p: Mapping[str, Any]) -> dict[str, Any]:
    """Free a wall: every lock it has, or the one of ``part``."""
    wid = text(p.get("id"), "id", 80)
    part = p.get("part")
    if part is not None and part not in PARTS:
        raise BadRequest(f"part is one of: {', '.join(PARTS)}")
    gone = [lid for lid, rec in _locks(project).items() if rec["wall"] == wid and (part is None or rec["part"] == part)]
    for lid in gone:
        del _locks(project)[lid]
    return {"id": wid, "freed": gone}


def of_wall(project: Any, wid: str) -> dict[str, dict[str, Any]]:
    return {rec["part"]: rec for rec in _locks(project).values() if rec["wall"] == wid}


def on_target(project: Any, tid: str) -> list[dict[str, Any]]:
    return [rec for rec in _locks(project).values() if rec["target"] == tid]


def set_property(project: Any, oid: str, key: str, value: Any) -> None:
    """``lock:<part>`` (the id of the line to hold that part to, or empty to free it) and ``lock_offset:<part>`` (mm) of a wall's Properties."""
    head, _, part = key.partition(":")
    if E.category(project, oid) != "wall" or part not in PARTS:
        raise BadRequest(f"'{key}' is not a wall lock")
    if head == "lock":
        if value in (None, "", "free"):
            unlock(project, {"id": oid, "part": part})
        else:
            lock(project, {"id": oid, "part": part, "target": value})
        return
    rec = of_wall(project, oid).get(part)
    if rec is None:
        raise BadRequest(f"The {LABELS[part].lower()} of this wall is not locked")
    rec["offset"] = number(value, "offset", -1e6, 1e6) / 1000.0
    drive_wall(project, rec)
    rec["snap"] = snapshot(project, rec)


# ------------------------------------------------------------------------------------------------------------------------------- properties
def targets(project: Any, wid: str) -> list[dict[str, str]]:
    out = [{"value": "", "label": "Free"}]
    for oid in E.element_ids(project):
        cat = E.category(project, oid)
        if cat in TARGETS and oid != wid:
            out.append({"value": oid, "label": f"{KIND_NAMES[cat].capitalize()} {_name(project, oid)}"})
    return out


def wall_rows(project: Any, wid: str) -> list[dict[str, Any]]:
    """The lock controls of a wall: what each part is held to, and how far from it."""
    have = of_wall(project, wid)
    choices = targets(project, wid)
    out: list[dict[str, Any]] = []
    for part in PARTS:
        rec = have.get(part)
        out.append({"key": f"lock:{part}", "label": f"{LABELS[part]} locked to", "type": "choice", "value": rec["target"] if rec else "", "choices": choices})
        if rec:
            out.append({"key": f"lock_offset:{part}", "label": f"{LABELS[part]}: distance from the line", "type": "number", "unit": "mm", "value": round(rec["offset"] * 1000, 6)})
    return out


def target_rows(project: Any, tid: str) -> list[dict[str, Any]]:
    """What is locked to a grid, a reference line or a wall: the walls and the parts of them, so the person sees what moves with it."""
    rows = [{"label": f"{_name(project, rec['wall'])}", "type": "link", "value": f"{LABELS[rec['part']]}" + ("" if abs(rec["offset"]) < TOL else f", {rec['offset'] * 1000:.0f} mm off"),
             "target": {"select": {"model": rec["wall"]}}} for rec in on_target(project, tid)]
    return rows or [{"label": "Walls", "type": "readonly", "value": "None locked to it"}]
