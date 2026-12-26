"""Execution-supervised geometry: one pipeline for every geometry-changing command.

    Request → Preflight → Isolated execution → Kernel validation → Constraint verification → (Controlled repair) → Commit / Rollback

* **Request** — the command and parameters are checked for shape and size, and given a canonical digest (the same request always has the same digest).
* **Preflight** — nothing is executed yet. Face references named in the request (``face_ref``) are resolved to the SGEO face they stand for, or the request is refused with the
  reference's reason; a cutting plane is measured against the element it will cut (it misses it, it removes everything, it passes within a hair of a corner or an existing
  face and will leave a sliver triangle).
* **Isolated execution** — the command runs on ``Project.scratch()``. The real project is not touched until every later stage has passed. A kernel failure is classified
  instead of being passed on as a bare message.
* **Kernel validation** — the elements the command touched are measured on the scratch copy: finite, closed, consistently oriented, positive volume, no sliver triangles
  *relative to the size of the element* (the kernel's own test is an absolute ``|cross|² ≤ 1e-30``), and nothing that was sound before is broken now.
* **Constraint verification** — the caller's constraints (volume range, size limit, area of a referenced face) and the persistent references: every reference that was
  resolved must still be resolved unless the caller lists it in ``allow_reference_changes``.
* **Controlled repair** — only for a cutting plane that failed on a sliver or on the kernel's degenerate-triangle refusal. The plane origin is moved along its normal by a few
  fixed steps up to ``max_shift`` (default 0.1 mm, never more than 5 mm); each candidate is *run and validated on the scratch copy*. The result is a **proposal**; nothing is
  applied until the caller sends back ``confirm_repair`` with the proposal's id. The repaired request is committed through the same stages again.
* **Commit / Rollback** — the command runs on the real project (atomically, with provenance); the committed geometry must fingerprint exactly like the scratch result,
  otherwise the commit is undone and reported.

* **Numerical integrity** — every number in the request must be finite and within ``numerics.PAYLOAD_LIMIT``; a refusal names the operation, the parameter, what was expected, what was
  received and what may be done about it (``numerics.issue``). Nothing a person typed is clipped or rounded.
* **Spatial feasibility** — an opening (``model.add_door``/``model.add_window``) is measured against the wall that hosts it, in the wall's own frame (so sloped, mirrored and
  rotated walls behave like any other). The command itself moves an opening that was asked for beyond the wall's end onto the nearest feasible place without saying so; the pipeline
  says so, and offers that placement as a *proposal* to confirm. A void that cuts nothing, or only part of an element, is reported but never refused: partial and through cuts are
  legitimate.
* **Protected elements and locks** — ``protect`` names elements whose geometry and editable numbers must not change (confirmed design intent). A change to one is not applied
  silently: the pipeline answers ``needs_approval`` with the exact before/after, and applies it only when the caller lists the element in ``approve_changes``. Every locked
  dimension of the project is measured again on the isolated copy and must still read its locked value; a lock is never removed by a command.
* **Revision and cancellation** — ``expected_revision`` binds the request to the project it was prepared for (a stale agent proposal is refused); the revision is checked again
  just before the commit; ``cancel`` (an event or a callable) is honoured between stages, and a cancelled run has changed nothing.

The result always says what was checked, what was not, and why.
"""
from __future__ import annotations

import contextvars
import copy
import hashlib
import json
import math
import time
from typing import Any, Mapping, Sequence

from ..tools.errors import BadRequest, NotFound
from . import elements as E
from . import dimension_links as DL
from . import georef as GR
from . import numerics as NUM
from . import provenance_bridge as PB
from ..tools.validation import number
from .opgraph import diag
from .utils.spadra_helpers import MM_PER
from .validation_layers import solid_metrics

MAX_PARAM_BYTES = 256_000
MAX_SHIFT_DEFAULT = 1e-4          # m
MAX_SHIFT_LIMIT = 5e-3            # m: a repair never moves a plane further than this, whatever is asked
REPAIR_STEPS = (1, 2, 4, 8, 16, 32)
SLIVER_RATIO = 1e-7               # 2·area / longest_edge²: a triangle thinner than this is a sliver
NEAR = 1e-7                       # m: a plane this close to a corner or face (but not on it) leaves a sliver
KERNEL_REFUSALS = {
    "degenerate or overflowing mesh triangle": "kernel.degenerate_triangle",
    "mesh split and cap failed": "kernel.split_failed",
    "manifold Boolean could not construct a valid result": "kernel.boolean_failed",
    "The modifier produced empty geometry": "kernel.empty_result",
}
REPAIRABLE = {"kernel.degenerate_triangle", "kernel.split_failed", "geometry.sliver"}
STAGES = ("request", "preflight", "isolated_execution", "kernel_validation", "constraints", "repair", "commit")


# ----------------------------------------------------------------------------------------------------------------------- helpers
def _canon(value: Any) -> str:
    return json.dumps(value, sort_keys=True, default=str, separators=(",", ":"))


def digest(command: str, params: Mapping[str, Any]) -> str:
    return hashlib.sha256(_canon([command, params]).encode()).hexdigest()[:16]


def _stage(name: str, status: str, started: float, diagnostics: Sequence[Mapping[str, Any]] = (), **extra: Any) -> dict[str, Any]:
    return {"stage": name, "status": status, "ms": round((time.perf_counter() - started) * 1000, 3), "diagnostics": [dict(d) for d in diagnostics], **extra}


def _plane(params: Mapping[str, Any]) -> tuple[list[float], list[float]] | None:
    inner = params.get("parameters")
    if isinstance(inner, Mapping) and isinstance(inner.get("origin"), (list, tuple)) and isinstance(inner.get("normal"), (list, tuple)):
        try:
            o = [float(c) for c in inner["origin"]]
            n = [float(c) for c in inner["normal"]]
        except (TypeError, ValueError):
            return None
        if len(o) == 3 and len(n) == 3 and all(math.isfinite(c) for c in o + n):
            return o, n
    return None


def _mesh_fp(project: Any, oid: str) -> str | None:
    try:
        v, f = GR.local_mesh(project, oid)
    except Exception:                                                     # noqa: BLE001 - an element without geometry has no fingerprint
        return None
    return GR.fingerprint(v, f)


def _touched(params: Mapping[str, Any], result: Any) -> list[str]:
    return PB._elements(params, result)


def _slivers(vertices: Sequence[Sequence[float]], faces: Sequence[Sequence[int]]) -> dict[str, Any]:
    """Triangles that are too thin for their own size, and triangles the kernel itself would refuse. Scale-aware: judged against the triangle's longest edge."""
    worst, count, kernel = 1.0, 0, 0
    for tri in faces:
        a, b, c = (vertices[i] for i in tri)
        u = [b[k] - a[k] for k in range(3)]
        v = [c[k] - a[k] for k in range(3)]
        cr = (u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0])
        c2 = cr[0] ** 2 + cr[1] ** 2 + cr[2] ** 2
        if c2 <= 1e-30:
            kernel += 1
        longest2 = max(sum(x * x for x in u), sum(x * x for x in v), sum((b[k] - c[k]) ** 2 for k in range(3)))
        ratio = math.sqrt(c2) / longest2 if longest2 > 0 else 0.0
        if ratio < SLIVER_RATIO:
            count += 1
        worst = min(worst, ratio)
    return {"slivers": count, "kernel_degenerate": kernel, "worst_ratio": worst if faces else None}


def _health(project: Any, oid: str) -> dict[str, Any] | None:
    try:
        v, f = GR.local_mesh(project, oid)
    except Exception:                                                     # noqa: BLE001
        return None
    m = solid_metrics(v, f)
    m.update(_slivers(v, f))
    return m


# ----------------------------------------------------------------------------------------------------------------------- stage 1/2
def _request(command: str, params: Any) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    d: list[dict[str, Any]] = []
    if not isinstance(command, str) or not command:
        d.append(diag("request.command", "error", "a command name is required"))
    if not isinstance(params, Mapping):
        d.append(diag("request.params", "error", "parameters must be an object"))
        return {}, d
    try:
        raw = _canon(params)
    except (TypeError, ValueError):
        d.append(diag("request.params", "error", "parameters are not plain data"))
        return {}, d
    if len(raw.encode()) > MAX_PARAM_BYTES:
        d.append(diag("request.size", "error", f"parameters are {len(raw)} bytes; at most {MAX_PARAM_BYTES} are accepted"))
    plain = json.loads(raw)
    try:
        d += NUM.scan(plain, command)
    except BadRequest as exc:
        d.append(diag("request.too_complex", "error", str(exc), op=command))
    return plain, d


def _preflight(project: Any, command: str, params: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Resolve references and measure the request against the element. Returns the (possibly rewritten) parameters and diagnostics; an ``error`` stops the pipeline."""
    d: list[dict[str, Any]] = []
    p = copy.deepcopy(params)
    if command not in project._commands:
        d.append(diag("preflight.unknown_command", "error", f"'{command}' is not a SPADRA command"))
        return p, d
    if "face_ref" in p:                                                    # a persistent reference stands in for an SGEO face id
        ref = p.pop("face_ref")
        try:
            GR.require_face(project, ref)
            p["face_id"] = GR.sgeo_face_for(project, ref)
            d.append(diag("preflight.reference", "info", f"face reference {ref} resolved to SGEO face {p['face_id']}", ref=ref))
        except (BadRequest, NotFound) as exc:
            d.append(diag("preflight.reference_unresolved", "error", str(exc), ref=ref, hint="Choose the face again (ref.rebind)"))
            return p, d
    oid = p.get("id")
    if isinstance(oid, str) and not E.alive(project, oid) and command.startswith("model.modifier"):
        d.append(diag("preflight.missing_element", "error", f"element {oid} does not exist"))
        return p, d
    plane = _plane(p)
    if plane and isinstance(oid, str) and E.alive(project, oid):
        d += _plane_checks(project, oid, plane, p)
    if command in OPENING_COMMANDS:
        d += _opening_checks(project, command, p)
    d += _void_checks(project, command, p)
    return p, d


def _plane_checks(project: Any, oid: str, plane: tuple[list[float], list[float]], p: Mapping[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    origin, normal = plane
    nlen = math.sqrt(sum(c * c for c in normal))
    if nlen < 1e-12:
        return [diag("preflight.zero_normal", "error", "the cutting plane's normal has no direction")]
    if abs(nlen - 1.0) > 1e-6:
        out.append(diag("preflight.normal_scale", "info", f"the plane normal has length {nlen:.6g}; it is used as its direction"))
    n = [c / nlen for c in normal]
    try:
        vertices, faces = GR.world_mesh(project, oid)
    except Exception as exc:                                              # noqa: BLE001
        return [diag("preflight.no_geometry", "error", f"element {oid} has no geometry the plane can cut: {exc}")]
    side = [sum((v[i] - origin[i]) * n[i] for i in range(3)) for v in vertices]
    lo, hi = min(side), max(side)
    size = max(max(v[i] for v in vertices) - min(v[i] for v in vertices) for i in range(3))
    if lo >= -NEAR:
        out.append(diag("preflight.plane_misses", "warning", f"the plane lies {lo:.6g} m below the element: the negative side is empty", measurement={"min_distance": lo, "max_distance": hi}))
    elif hi <= NEAR:
        out.append(diag("preflight.plane_misses", "warning", f"the plane lies {-hi:.6g} m above the element: the positive side is empty", measurement={"min_distance": lo, "max_distance": hi}))
    near = sorted(abs(s) for s in side if 0.0 < abs(s) <= NEAR)
    if near:
        out.append(diag("preflight.sliver_risk", "warning", f"the plane passes {near[0]:.3g} m from a vertex of the element without touching it; the cut will leave a sliver triangle",
                        measurement={"distance": near[0], "element_size": size}, hint="Move the plane by a fraction of a millimetre, or let the controlled repair propose it"))
    return out


# ----------------------------------------------------------------------------------------------------------------------- spatial feasibility
OPENING_COMMANDS = {"model.add_door": "door", "model.add_window": "window"}
POSITION_TOL = 1e-9                  # m: only floating-point noise; a placement a micrometre outside the feasible range is outside it


def _opening_checks(project: Any, command: str, p: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Where the opening would be, measured in the host wall's own frame (along its axis, from its start): the request is feasible, or the nearest feasible place is offered."""
    kind = OPENING_COMMANDS[command]
    wall = p.get("wall")
    if not isinstance(wall, str) or not E.alive(project, wall) or E.category(project, wall) != "wall":
        return [NUM.issue("spatial.host_missing", command, "wall", "the id of an existing wall", wall, "Pick the wall the opening belongs to")]
    f = E.wall_frame(project, wall)
    to_m = MM_PER[project.manifest["unit"]] / 1000.0
    try:
        width = number(p.get("width", 900 if kind == "door" else 1200), "width", 100, 20000) / 1000.0
        if p.get("offset") is not None:
            requested, source = number(p["offset"], "offset", 0, 100000), "offset"
        else:
            pt = p.get("point")
            if not isinstance(pt, (list, tuple)) or len(pt) != 2:
                return []                                                   # the command says where it is missing
            ux, uy = math.cos(f["angle"]), math.sin(f["angle"])
            requested = (float(pt[0]) * to_m - f["start"][0]) * ux + (float(pt[1]) * to_m - f["start"][1]) * uy
            source = "point"
    except (BadRequest, TypeError, ValueError):
        return []                                                           # the command refuses it with its own message
    clear_start, clear_end = E.opening_clearances(f)
    lo, hi = width / 2 + clear_start, f["length"] - width / 2 - clear_end
    if lo > hi + POSITION_TOL:
        return []                                                           # too short for the opening: the command refuses it by name
    if requested < lo - POSITION_TOL or requested > hi + POSITION_TOL:
        nearest = min(max(requested, lo), hi)
        return [NUM.issue("spatial.opening_outside_host", command, source,
                          f"a centre between {lo:.6g} and {hi:.6g} m along the wall (the opening must lie inside its host, clear of the corners)", requested,
                          f"Use offset {nearest:.6g} m, or confirm this placement as a proposal; the command alone would have moved it there without saying so",
                          adjustment={"offset": nearest, "drop": ["point"] if source == "point" else []},
                          measurement={"wall_length_m": f["length"], "opening_width_m": width, "centre_min_m": lo, "centre_max_m": hi, "requested_m": requested})]
    return []


def _void_checks(project: Any, command: str, p: Mapping[str, Any]) -> list[dict[str, Any]]:
    """What a void would cut. A void that misses everything is a warning (probably misplaced); a partial cut and a through cut are both legitimate and are only described."""
    pts = p.get("points")
    if not (command == "model.add_extrusion" and p.get("void")) or not isinstance(pts, list) or len(pts) < 3:
        return []
    try:
        to_m = MM_PER[project.manifest["unit"]] / 1000.0
        xs = [float(q[0]) * to_m for q in pts]
        ys = [float(q[1]) * to_m for q in pts]
        level = project.level(str(p.get("level")))
        base = float(p.get("base", 0.0)) + E.level_elevation(project, level["id"])
        z0, z1 = base, base + float(p.get("depth", 1.0))
    except (BadRequest, NotFound, TypeError, ValueError, KeyError, IndexError):
        return []
    lo_z, hi_z = min(z0, z1), max(z0, z1)
    through = partial = 0
    for oid in E.all_ids(project.model):
        if E.category(project, oid) in ("void", "grid", "room", "reference_line"):
            continue
        try:
            (bx0, by0, bz0), (bx1, by1, bz1) = project.model.bounds(oid)
        except Exception:                                                   # noqa: BLE001 - an element without geometry cannot be cut
            continue
        if bx1 < min(xs) or bx0 > max(xs) or by1 < min(ys) or by0 > max(ys) or bz1 < lo_z or bz0 > hi_z:
            continue
        if lo_z <= bz0 and hi_z >= bz1:
            through += 1
        else:
            partial += 1
    if through + partial == 0:
        return [diag("spatial.void_cuts_nothing", "warning", "the void's bounds touch no element: it would cut nothing", op=command, parameter="points",
                     expected="a footprint and height range that overlap at least one element", actual="no overlap",
                     remediation="Check the void's position, base and depth. A void that cuts nothing is allowed but is usually a placement error")]
    return [diag("spatial.void_effect", "info", f"the void's bounds overlap {through + partial} element(s): {through} over their whole height, {partial} partly; both are allowed", op=command,
                 through=through, partial=partial)]


# ----------------------------------------------------------------------------------------------------------------------- protected elements and locks
MAX_PROTECTED = 200


def _numeric_rows(project: Any, oid: str) -> dict[str, float]:
    try:
        from . import parametric_properties as PP
        return {k: float(r["value"]) for k, r in PP._rows(project, oid).items()}
    except Exception:                                                       # noqa: BLE001 - an element without editable numbers has none to protect
        return {}


def _protected_state(project: Any, ids: Sequence[str]) -> dict[str, dict[str, Any]]:
    return {oid: {"alive": True, "fp": _mesh_fp(project, oid), "rows": _numeric_rows(project, oid)} if E.alive(project, oid) else {"alive": False, "fp": None, "rows": {}} for oid in ids}


def _protected_changes(before: Mapping[str, Mapping[str, Any]], project: Any) -> list[dict[str, Any]]:
    out = []
    for oid, b in before.items():
        if not b["alive"]:
            continue
        if not E.alive(project, oid):
            out.append({"id": oid, "what": "deleted", "parameters": []})
            continue
        now = {"fp": _mesh_fp(project, oid), "rows": _numeric_rows(project, oid)}
        moved = [{"parameter": k, "from": b["rows"][k], "to": now["rows"].get(k)} for k in sorted(b["rows"]) if now["rows"].get(k) is None or not NUM.same(b["rows"][k], now["rows"][k], "length_m")]
        if moved or now["fp"] != b["fp"]:
            out.append({"id": oid, "what": "changed", "parameters": moved, "geometry_changed": now["fp"] != b["fp"]})
    return out


def _locked_dimensions(project: Any) -> list[dict[str, Any]]:
    """Every locked dimension of the project and the value it is locked at (drawing units)."""
    out = []
    try:
        locked, _ = DL._locked_and_groups(project)
        for vid, eid in locked:
            dim = DL._dim_of(project.drawing(vid).get(eid))
            out.append({"drawing": vid, "id": eid, "value": float(dim["value"])})
    except Exception:                                                       # noqa: BLE001 - a project without drawings has no locks
        return []
    return out


def _lock_findings(command: str, before: Sequence[Mapping[str, Any]], project: Any) -> list[dict[str, Any]]:
    d = []
    for lk in before:
        try:
            now = DL.describe(project, lk["drawing"], lk["id"])
            value = now.get("value")
            lost = now.get("kind") in ("invalid", "unsupported") or value is None
        except Exception:                                                   # noqa: BLE001
            value, lost = None, True
        if lost:
            d.append(NUM.issue("constraint.locked_dimension_lost", command, f"dimension {lk['id']}", f"still associated and locked at {lk['value']:g}", "lost",
                               "Undo, or unlock the dimension first: a command may not remove a lock", dimension=lk["id"], drawing=lk["drawing"]))
        elif abs(float(value) - lk["value"]) > DL.VERIFY_TOL * max(1.0, abs(lk["value"])):
            d.append(NUM.issue("constraint.locked_dimension", command, f"dimension {lk['id']}", f"locked at {lk['value']:g}", float(value),
                               "Unlock the dimension first if this change is intended", residual=float(value) - lk["value"], dimension=lk["id"], drawing=lk["drawing"]))
    return d


# ----------------------------------------------------------------------------------------------------------------------- stage 3
def _classify(exc: Exception) -> dict[str, Any]:
    msg = str(exc)
    for needle, code in KERNEL_REFUSALS.items():
        if needle in msg:
            return diag(code, "error", msg, hint={"kernel.degenerate_triangle": "The result contains a triangle with (almost) no area: usually the cutting plane passes within a hair of a vertex or lies in a face",
                                                  "kernel.empty_result": "Nothing is left on the side that was kept"}.get(code))
    return diag("execution.refused", "error", msg, exception=type(exc).__name__)


_STRICT: contextvars.ContextVar[bool] = contextvars.ContextVar("spadra_supervised_strict", default=False)       # set by ``run(strict=True)``: the scratch run and the commit both use it


def _execute(scratch: Any, command: str, params: Mapping[str, Any]) -> tuple[Any, list[dict[str, Any]]]:
    try:
        out = scratch.execute(command, params, strict=_STRICT.get())
    except Exception as exc:                                              # noqa: BLE001 - every refusal is classified; BaseException (interrupts) is not caught
        return None, [_classify(exc)]
    return out, []


# ----------------------------------------------------------------------------------------------------------------------- stage 4/5
def _kernel_validation(before: Mapping[str, Any], scratch: Any, ids: Sequence[str]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    d: list[dict[str, Any]] = []
    health: dict[str, Any] = {}
    for oid in ids:
        if not E.alive(scratch, oid):
            continue
        h = _health(scratch, oid)
        if h is None:
            continue
        health[oid] = h
        b = before.get(oid)
        if not h["finite"]:
            d.append(diag("geometry.not_finite", "error", f"{oid}: coordinates are not finite", element=oid))
            continue
        if h["kernel_degenerate"]:
            d.append(diag("geometry.sliver", "error", f"{oid}: {h['kernel_degenerate']} triangle(s) the kernel would refuse as degenerate", element=oid, measurement=h))
        elif h["slivers"] and (b is None or h["slivers"] > b["slivers"]):
            d.append(diag("geometry.sliver", "error", f"{oid}: {h['slivers']} sliver triangle(s) (thinner than {SLIVER_RATIO:g} of their length); worst ratio {h['worst_ratio']:.3g}", element=oid, measurement=h))
        for key, label in (("open_edges", "open edge(s): not a closed solid"), ("nonmanifold_edges", "non-manifold or inconsistently oriented edge(s)")):
            if h[key] and (b is None or not b.get(key) or h[key] > b[key]):
                d.append(diag(f"geometry.{key}", "error", f"{oid}: {h[key]} {label}", element=oid, measurement=h))
        if h["volume"] is not None and h["volume"] <= 0 and (b is None or (b.get("volume") or 0) > 0):
            d.append(diag("geometry.volume", "error", f"{oid}: the volume is {h['volume']:.6g} m³ (not positive)", element=oid, measurement=h))
    return d, health


def _constraints(project: Any, scratch: Any, constraints: Sequence[Mapping[str, Any]], ref_before: Mapping[str, str], allow: Sequence[str], health: Mapping[str, Any],
                 guard: Mapping[str, Any] | None = None) -> list[dict[str, Any]]:
    d: list[dict[str, Any]] = []
    if guard:                                                              # protected elements and locked dimensions: measured again, on the isolated copy
        for c in _protected_changes(guard["protect_before"], scratch):
            if c["id"] in guard["approve"]:
                continue
            what = ", ".join(f"{x['parameter']} {x['from']:g} -> {x['to'] if x['to'] is None else format(x['to'], 'g')}" for x in c["parameters"][:4]) or ("its geometry" if c.get("geometry_changed") else c["what"])
            d.append(diag("constraint.protected_changed", "error", f"{c['id']} is protected and this command would change it ({what})", op=guard["command"], element=c["id"],
                          parameter=c["id"], expected="unchanged (confirmed design intent)", actual=what, changes=c,
                          remediation="Run it again with this element in approve_changes if the change is intended"))
        d += _lock_findings(guard["command"], guard["locks_before"], scratch)
    for rid, state in ref_before.items():                                  # references: nothing that stood may fall without being named
        if state != "resolved" or rid in allow:
            continue
        try:
            now = GR.info(scratch, rid)
        except NotFound:
            d.append(diag("constraint.reference_lost", "error", f"reference {rid} no longer exists", ref=rid))
            continue
        if now["state"] != "resolved":
            d.append(diag("constraint.reference_lost", "error", f"reference {rid} would become {now['state']}: {now.get('reason') or ''}".rstrip(": "), ref=rid, state=now["state"],
                          hint="List it in allow_reference_changes if the change is intended"))
    for k, c in enumerate(constraints):
        kind = c.get("type") if isinstance(c, Mapping) else None
        where = f"constraint {k + 1} ({kind})"
        try:
            if kind == "volume_range":
                h = health.get(c["id"]) or _health(scratch, c["id"])
                v = h["volume"] if h else None
                if v is None or not (float(c.get("min", -math.inf)) <= v <= float(c.get("max", math.inf))):
                    d.append(diag("constraint.volume", "error", f"{where}: volume {v} is outside [{c.get('min')}, {c.get('max')}]", element=c["id"]))
            elif kind == "size_max":
                h = health.get(c["id"]) or _health(scratch, c["id"])
                if not h or h["size"] is None or max(h["size"]) > float(c["max"]):
                    d.append(diag("constraint.size", "error", f"{where}: size {h['size'] if h else None} exceeds {c['max']} m", element=c["id"]))
            elif kind == "face_area":
                row = GR.require_face(scratch, c["ref"])
                if not (float(c.get("min", 0.0)) <= row["area"] <= float(c.get("max", math.inf))):
                    d.append(diag("constraint.face_area", "error", f"{where}: area {row['area']:.6g} m² is outside [{c.get('min', 0)}, {c.get('max')}]", ref=c["ref"]))
            elif kind == "reference_resolved":
                row = GR.info(scratch, c["ref"])
                if row["state"] != "resolved":
                    d.append(diag("constraint.reference", "error", f"{where}: {c['ref']} is {row['state']}", ref=c["ref"]))
            else:
                d.append(diag("constraint.unknown", "error", f"{where}: unknown constraint type; known: volume_range, size_max, face_area, reference_resolved"))
        except (KeyError, TypeError, ValueError, BadRequest, NotFound) as exc:
            d.append(diag("constraint.invalid", "error", f"{where} cannot be evaluated: {exc}"))
    return d


# ----------------------------------------------------------------------------------------------------------------------- stage 6: repair
def _repair_candidates(project: Any, params: Mapping[str, Any], max_shift: float) -> list[dict[str, Any]]:
    """Displaced copies of a cutting plane, nearest first. A candidate is only offered if the plane still cuts *through* the element and clears every vertex: a shift that turns
    the cut into a no-op (the plane slides off a corner) would pass validation and silently not do what was asked."""
    plane = _plane(params)
    oid = params.get("id")
    if plane is None or not isinstance(oid, str):
        return []
    origin, normal = plane
    n = math.sqrt(sum(c * c for c in normal))
    unit = [c / n for c in normal]
    step = max_shift / REPAIR_STEPS[-1]
    out = []
    for k in REPAIR_STEPS:
        for sign in (1, -1):
            shift = sign * k * step
            q = copy.deepcopy(dict(params))
            q["parameters"]["origin"] = [origin[i] + unit[i] * shift for i in range(3)]
            if any(x["code"] in ("preflight.plane_misses", "preflight.sliver_risk") for x in _plane_checks(project, oid, (q["parameters"]["origin"], list(normal)), q)):
                continue
            out.append({"shift": shift, "params": q})
    return out


def _try(project: Any, command: str, params: Mapping[str, Any], constraints: Sequence[Mapping[str, Any]], ref_before: Mapping[str, str], allow: Sequence[str],
         before: Mapping[str, Any], guard: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Execute and validate on a fresh scratch copy: ``{"ok", "diagnostics", "scratch", "result", "ids", "health"}``."""
    scratch = project.scratch()
    out, d = _execute(scratch, command, params)
    result = out.get("result") if out else None
    notes = [diag("execution_note.ignored_parameter", "warning", f"'{i['parameter']}' was not read by {command} and changed nothing" + (f"; did you mean '{i['suggestion']}'?" if i.get("suggestion") else ""),
                  parameter=i["parameter"], remediation="Remove it or correct its name; with strict it is refused") for i in (out or {}).get("ignored_parameters", ())]
    ids = _touched(params, result)
    if d:
        return {"ok": False, "diagnostics": d, "scratch": scratch, "result": result, "ids": ids, "health": {}, "notes": notes}
    kd, health = _kernel_validation(before, scratch, ids)
    cd = _constraints(project, scratch, constraints, ref_before, allow, health, guard)
    return {"ok": not any(x["severity"] == "error" for x in kd + cd), "diagnostics": kd + cd, "scratch": scratch, "result": result, "ids": ids, "health": health, "notes": notes}


# ----------------------------------------------------------------------------------------------------------------------- the pipeline
def _cancelled(cancel: Any) -> bool:
    if cancel is None:
        return False
    return bool(cancel.is_set() if hasattr(cancel, "is_set") else cancel())


def _normalise(command: str, x: dict[str, Any]) -> dict[str, Any]:
    """Every diagnostic carries the operation and the remediation under the same names, whichever stage wrote it."""
    x.setdefault("op", command)
    if "remediation" not in x and x.get("hint"):
        x["remediation"] = x["hint"]
    return x


def _run(project: Any, command: str, params: Mapping[str, Any] | None = None, *, constraints: Sequence[Mapping[str, Any]] = (), allow_reference_changes: Sequence[str] = (),
        dry_run: bool = False, confirm_repair: str | None = None, max_shift: float | None = None, actor: Mapping[str, Any] | None = None, note: str | None = None,
        protect: Sequence[str] = (), approve_changes: Sequence[str] = (), expected_revision: int | None = None, cancel: Any = None, strict: bool = False) -> dict[str, Any]:
    """Run one command through every stage (``strict``: the command itself also refuses a parameter it does not read and an opening beyond its wall, see ``Project.execute``). ``status``: ``committed``, ``verified`` (dry run passed), ``rejected`` (a stage refused it, nothing changed),
    ``needs_confirmation`` (a validated repair or placement is proposed; send its ``proposal.id`` back as ``confirm_repair`` to apply it), ``needs_approval`` (the command would
    change a ``protect``ed element; list it in ``approve_changes`` to allow that), ``cancelled`` (``cancel`` was set before the commit; nothing changed) or ``rolled_back``."""
    stages: list[dict[str, Any]] = []
    revision0 = project.revision

    def finish(status: str, **extra: Any) -> dict[str, Any]:
        diagnostics = [_normalise(command, x) for s in stages for x in s["diagnostics"]]
        return {"status": status, "command": command, "digest": digest(command, params_in), "revision_before": revision0, "revision_after": project.revision,
                "committed": status == "committed", "stages": stages, "diagnostics": diagnostics, "errors": sum(1 for x in diagnostics if x["severity"] == "error"),
                "checked": [s["stage"] for s in stages if s["status"] == "passed"], **extra}

    t = time.perf_counter()
    params_in, d = _request(command, params if params is not None else {})
    if expected_revision is not None and int(expected_revision) != revision0:
        d.append(NUM.issue("request.stale_revision", command, "expected_revision", f"the project's current revision, {revision0}", int(expected_revision),
                           "Reload the project and prepare the change again: it was made for an older state", current=revision0))
    stages.append(_stage("request", "failed" if any(x["severity"] == "error" for x in d) else "passed", t, d))
    if stages[-1]["status"] == "failed":
        return finish("rejected")
    shift_cap = MAX_SHIFT_DEFAULT if max_shift is None else float(max_shift)
    if not (0.0 < shift_cap <= MAX_SHIFT_LIMIT):
        stages.append(_stage("request", "failed", t, [diag("request.max_shift", "error", f"max_shift must be in (0, {MAX_SHIFT_LIMIT}] m")]))
        return finish("rejected")
    constraints = [dict(c) for c in constraints]
    protect = list(dict.fromkeys(str(i) for i in protect))
    approve = [str(i) for i in approve_changes]
    if len(protect) > MAX_PROTECTED:
        stages.append(_stage("request", "failed", t, [NUM.issue("request.protect", command, "protect", f"at most {MAX_PROTECTED} elements", len(protect), "Protect fewer elements per request")]))
        return finish("rejected")

    t = time.perf_counter()
    params_run, d = _preflight(project, command, params_in)
    errors = [x for x in d if x["severity"] == "error"]
    adjustable = [x for x in errors if x.get("adjustment")]
    adjusted = None
    if errors and len(adjustable) == len(errors):                          # the only problem is a placement the command would silently move: offer it, validated
        changes: dict[str, Any] = {}
        for x in adjustable:
            changes.update(x["adjustment"])
        fixed = copy.deepcopy(params_run)
        for key in changes.pop("drop", []):
            fixed.pop(key, None)
        fixed.update(changes)
        pid = digest(command, fixed)
        if confirm_repair == pid:
            adjusted = {"id": pid, "changes": [{"parameter": x["parameter"], "from": x["actual"], "to": x["adjustment"]["offset"]} for x in adjustable], "confirmed": True}
            d = [x for x in d if x not in adjustable] + [diag("adjust.applied", "warning", "the placement was moved to the nearest feasible one, as confirmed", op=command, changes=adjusted["changes"])]
            params_run, errors = fixed, []
        else:
            stages.append(_stage("preflight", "proposed", t, d))
            ref0 = {r["id"]: r["state"] for o in GR.tracked_ids(project) for r in GR.list_refs(project, o)}
            trial = _try(project, command, fixed, constraints, ref0, allow_reference_changes, {}, None)
            prop = {"id": pid, "kind": "adjust_placement", "changes": [{"parameter": x["parameter"], "from": x["actual"], "to": x["adjustment"]["offset"]} for x in adjustable],
                    "validated": bool(trial["ok"]), "effect": "the opening is placed at the nearest position inside its host wall; nothing else changes"}
            return finish("needs_confirmation" if trial["ok"] else "rejected", proposal=prop if trial["ok"] else None, wrong=adjustable if not trial["ok"] else [])
    stages.append(_stage("preflight", "failed" if errors else "passed", t, d))
    if errors:
        return finish("rejected")
    if _cancelled(cancel):
        stages.append(_stage("cancelled", "cancelled", t, [diag("cancelled.before_execution", "info", "cancelled before anything was executed")]))
        return finish("cancelled")

    ids_before = [i for i in _touched(params_run, None) if E.alive(project, i)]
    before = {i: h for i in ids_before if (h := _health(project, i)) is not None}
    ref_before = {r["id"]: r["state"] for o in GR.tracked_ids(project) for r in GR.list_refs(project, o)}
    guard = {"command": command, "protect_before": _protected_state(project, protect), "approve": approve, "locks_before": _locked_dimensions(project)}

    t = time.perf_counter()
    attempt = _try(project, command, params_run, constraints, ref_before, allow_reference_changes, before, guard)
    exec_failed = [x for x in attempt["diagnostics"] if x["code"].startswith(("kernel.", "execution."))]
    stages.append(_stage("isolated_execution", "failed" if exec_failed else "passed", t, [*exec_failed, *attempt["notes"]], isolated=True))
    rest = [x for x in attempt["diagnostics"] if x not in exec_failed]
    if not exec_failed:
        kernel_d = [x for x in rest if x["code"].startswith("geometry.")]
        constraint_d = [x for x in rest if x["code"].startswith("constraint.")]
        stages.append(_stage("kernel_validation", "failed" if any(x["severity"] == "error" for x in kernel_d) else "passed", t, kernel_d, measured=attempt["health"]))
        stages.append(_stage("constraints", "failed" if any(x["severity"] == "error" for x in constraint_d) else "passed", t, constraint_d,
                             constraints=len(constraints), references_checked=len(ref_before), protected=len(protect), locked_dimensions=len(guard["locks_before"])))

    repaired_by = None
    if not attempt["ok"]:
        err_codes = {x["code"] for x in attempt["diagnostics"] if x["severity"] == "error"}
        if err_codes == {"constraint.protected_changed"}:                    # the only objection is a change to something protected: ask, with exactly what would change
            ch = [x["changes"] for x in attempt["diagnostics"] if x["code"] == "constraint.protected_changed"]
            return finish("needs_approval", proposal={"id": digest(command, {"params": params_run, "approve": sorted(c["id"] for c in ch)}), "kind": "approve_protected_changes",
                                                      "approve_changes": sorted(c["id"] for c in ch), "changes": ch,
                                                      "effect": "these protected elements change as listed; send their ids as approve_changes to apply the command"})
        codes = err_codes
        if codes & REPAIRABLE and _plane(params_run) is not None:
            t = time.perf_counter()
            tried: list[dict[str, Any]] = []
            found = None
            for cand in _repair_candidates(project, params_run, shift_cap):
                trial = _try(project, command, cand["params"], constraints, ref_before, allow_reference_changes, before, guard)
                tried.append({"shift": cand["shift"], "ok": trial["ok"], "errors": [x["code"] for x in trial["diagnostics"] if x["severity"] == "error"]})
                if trial["ok"]:
                    found = (cand, trial)
                    break
            nplane = _plane(params_run)
            proposal_id = digest(command, found[0]["params"]) if found else None
            if found and confirm_repair == proposal_id:
                attempt, repaired_by = found[1], {"id": proposal_id, "shift": found[0]["shift"], "confirmed": True}
                params_run = found[0]["params"]
                stages.append(_stage("repair", "passed", t, [diag("repair.applied", "warning", f"the cutting plane was moved {found[0]['shift']:+.3g} m along its normal, as confirmed", shift=found[0]["shift"])],
                                     tried=len(tried), confirmed=True))
            else:
                prop = None
                if found:
                    prop = {"id": proposal_id, "kind": "move_cutting_plane", "shift_m": found[0]["shift"], "max_shift_m": shift_cap, "origin": found[0]["params"]["parameters"]["origin"],
                            "was": nplane[0] if nplane else None, "validated": True, "candidates_tried": len(tried),
                            "effect": "the cut lies parallel to the requested one, displaced by the shift; the volume on either side changes by at most shift × the cross-section area"}
                msg = ("a repair was found and validated on a copy; confirm it to apply" if prop else f"no repair within {shift_cap:g} m made the command pass ({len(tried)} candidates tried)")
                stages.append(_stage("repair", "proposed" if prop else "failed", t, [diag("repair.proposed" if prop else "repair.none", "warning" if prop else "error", msg)], tried=tried, confirmed=False))
                return finish("needs_confirmation" if prop else "rejected", proposal=prop, wrong=[x for x in attempt["diagnostics"] if x["severity"] == "error"])
        else:
            return finish("rejected")

    if dry_run:
        return finish("verified", repaired=repaired_by, adjusted=adjusted, would_touch=attempt["ids"])
    if _cancelled(cancel):
        stages.append(_stage("cancelled", "cancelled", t, [diag("cancelled.before_commit", "info", "cancelled after verification; nothing was committed")]))
        return finish("cancelled")
    if project.revision != revision0:                                      # someone else committed while this was being verified: what was verified is no longer what would run
        stages.append(_stage("commit", "failed", t, [NUM.issue("commit.stale_revision", command, "revision", f"still {revision0}", project.revision, "Run it again against the current project")]))
        return finish("rejected")

    t = time.perf_counter()
    ctx_note = note or ("supervised execution" + (f"; repair {repaired_by['id']} confirmed" if repaired_by else "") + (f"; placement {adjusted['id']} confirmed" if adjusted else ""))
    scratch_fp = {i: _mesh_fp(attempt["scratch"], i) for i in attempt["ids"] if E.alive(attempt["scratch"], i)}
    try:
        with PB.context(actor=dict(actor) if actor else None, origin="supervised-execution", note=ctx_note):
            real = project.execute(command, params_run, expected_revision=revision0, strict=_STRICT.get())
    except Exception as exc:                                              # noqa: BLE001 - the transaction already rolled back; say so
        stages.append(_stage("commit", "failed", t, [diag("commit.refused", "error", f"the real project refused what the copy accepted: {exc}")]))
        return finish("rejected")
    try:
        mismatched = _differences(project, params_run, real.get("result"), attempt["ids"], scratch_fp)
    except Exception as exc:                                              # noqa: BLE001 - what was committed could not be measured, so it is not kept: a change is never left behind an error
        mismatched = [f"the committed result could not be verified: {exc}"]
    if mismatched:
        project.undo()
        project.redo_stack.pop()                                           # it was refused, so Redo must not bring it back
        stages.append(_stage("commit", "rolled_back", t, [diag("commit.nondeterministic", "error", "the committed geometry differs from the verified copy; the command was undone", elements=mismatched)]))
        return finish("rolled_back")
    stages.append(_stage("commit", "passed", t, [], deterministic=True, elements=sorted(scratch_fp)))
    return finish("committed", result=real.get("result"), repaired=repaired_by, adjusted=adjusted)


def _differences(project: Any, params: Mapping[str, Any], result: Any, scratch_ids: Sequence[str], scratch_fp: Mapping[str, str | None]) -> list[str]:
    real_ids = _touched(params, result)                                    # elements a command creates get new ids on the copy and on the project: match them by position
    same_ids = dict(zip(scratch_ids, real_ids)) if len(real_ids) == len(scratch_ids) else {}
    return [i for i, fp in scratch_fp.items() if _mesh_fp(project, same_ids.get(i, i)) != fp]


def run(project: Any, command: str, params: Mapping[str, Any] | None = None, *, constraints: Sequence[Mapping[str, Any]] = (), allow_reference_changes: Sequence[str] = (),
        dry_run: bool = False, confirm_repair: str | None = None, max_shift: float | None = None, actor: Mapping[str, Any] | None = None, note: str | None = None,
        protect: Sequence[str] = (), approve_changes: Sequence[str] = (), expected_revision: int | None = None, cancel: Any = None, strict: bool = False) -> dict[str, Any]:
    token = _STRICT.set(bool(strict))                              # held for the duration of the run, for the scratch execution and the commit alike
    try:
        return _run(project, command, params, constraints=constraints, allow_reference_changes=allow_reference_changes, dry_run=dry_run, confirm_repair=confirm_repair, max_shift=max_shift,
                    actor=actor, note=note, protect=protect, approve_changes=approve_changes, expected_revision=expected_revision, cancel=cancel, strict=bool(strict))
    finally:
        _STRICT.reset(token)


run.__doc__ = _run.__doc__
