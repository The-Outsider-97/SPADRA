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

The result always says what was checked, what was not, and why.
"""
from __future__ import annotations

import copy
import hashlib
import json
import math
import time
from typing import Any, Mapping, Sequence

from ..tools.errors import BadRequest, NotFound
from . import elements as E
from . import georef as GR
from . import provenance_bridge as PB
from .opgraph import diag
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
    return json.loads(raw), d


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


# ----------------------------------------------------------------------------------------------------------------------- stage 3
def _classify(exc: Exception) -> dict[str, Any]:
    msg = str(exc)
    for needle, code in KERNEL_REFUSALS.items():
        if needle in msg:
            return diag(code, "error", msg, hint={"kernel.degenerate_triangle": "The result contains a triangle with (almost) no area: usually the cutting plane passes within a hair of a vertex or lies in a face",
                                                  "kernel.empty_result": "Nothing is left on the side that was kept"}.get(code))
    return diag("execution.refused", "error", msg, exception=type(exc).__name__)


def _execute(scratch: Any, command: str, params: Mapping[str, Any]) -> tuple[Any, list[dict[str, Any]]]:
    try:
        out = scratch.execute(command, params)
    except Exception as exc:                                              # noqa: BLE001 - every refusal is classified; BaseException (interrupts) is not caught
        return None, [_classify(exc)]
    return out.get("result"), []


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


def _constraints(project: Any, scratch: Any, constraints: Sequence[Mapping[str, Any]], ref_before: Mapping[str, str], allow: Sequence[str], health: Mapping[str, Any]) -> list[dict[str, Any]]:
    d: list[dict[str, Any]] = []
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
         before: Mapping[str, Any]) -> dict[str, Any]:
    """Execute and validate on a fresh scratch copy: ``{"ok", "diagnostics", "scratch", "result", "ids", "health"}``."""
    scratch = project.scratch()
    result, d = _execute(scratch, command, params)
    ids = _touched(params, result)
    if d:
        return {"ok": False, "diagnostics": d, "scratch": scratch, "result": result, "ids": ids, "health": {}}
    kd, health = _kernel_validation(before, scratch, ids)
    cd = _constraints(project, scratch, constraints, ref_before, allow, health)
    return {"ok": not any(x["severity"] == "error" for x in kd + cd), "diagnostics": kd + cd, "scratch": scratch, "result": result, "ids": ids, "health": health}


# ----------------------------------------------------------------------------------------------------------------------- the pipeline
def run(project: Any, command: str, params: Mapping[str, Any] | None = None, *, constraints: Sequence[Mapping[str, Any]] = (), allow_reference_changes: Sequence[str] = (),
        dry_run: bool = False, confirm_repair: str | None = None, max_shift: float | None = None, actor: Mapping[str, Any] | None = None, note: str | None = None) -> dict[str, Any]:
    """Run one command through every stage. ``status``: ``committed``, ``verified`` (dry run passed), ``rejected`` (a stage refused it, nothing changed),
    ``needs_confirmation`` (a validated repair is proposed; send its ``proposal.id`` back as ``confirm_repair`` to apply it) or ``rolled_back``."""
    stages: list[dict[str, Any]] = []
    revision0 = project.revision

    def finish(status: str, **extra: Any) -> dict[str, Any]:
        diagnostics = [x for s in stages for x in s["diagnostics"]]
        return {"status": status, "command": command, "digest": digest(command, params_in), "revision_before": revision0, "revision_after": project.revision,
                "committed": status == "committed", "stages": stages, "diagnostics": diagnostics, "errors": sum(1 for x in diagnostics if x["severity"] == "error"),
                "checked": [s["stage"] for s in stages if s["status"] == "passed"], **extra}

    t = time.perf_counter()
    params_in, d = _request(command, params if params is not None else {})
    stages.append(_stage("request", "failed" if any(x["severity"] == "error" for x in d) else "passed", t, d))
    if stages[-1]["status"] == "failed":
        return finish("rejected")
    shift_cap = MAX_SHIFT_DEFAULT if max_shift is None else float(max_shift)
    if not (0.0 < shift_cap <= MAX_SHIFT_LIMIT):
        stages.append(_stage("request", "failed", t, [diag("request.max_shift", "error", f"max_shift must be in (0, {MAX_SHIFT_LIMIT}] m")]))
        return finish("rejected")
    constraints = [dict(c) for c in constraints]

    t = time.perf_counter()
    params_run, d = _preflight(project, command, params_in)
    stages.append(_stage("preflight", "failed" if any(x["severity"] == "error" for x in d) else "passed", t, d))
    if stages[-1]["status"] == "failed":
        return finish("rejected")

    ids_before = [i for i in _touched(params_run, None) if E.alive(project, i)]
    before = {i: h for i in ids_before if (h := _health(project, i)) is not None}
    ref_before = {r["id"]: r["state"] for o in GR.tracked_ids(project) for r in GR.list_refs(project, o)}

    t = time.perf_counter()
    attempt = _try(project, command, params_run, constraints, ref_before, allow_reference_changes, before)
    exec_failed = [x for x in attempt["diagnostics"] if x["code"].startswith(("kernel.", "execution."))]
    stages.append(_stage("isolated_execution", "failed" if exec_failed else "passed", t, exec_failed, isolated=True))
    rest = [x for x in attempt["diagnostics"] if x not in exec_failed]
    if not exec_failed:
        kernel_d = [x for x in rest if x["code"].startswith("geometry.")]
        constraint_d = [x for x in rest if x["code"].startswith("constraint.")]
        stages.append(_stage("kernel_validation", "failed" if any(x["severity"] == "error" for x in kernel_d) else "passed", t, kernel_d, measured=attempt["health"]))
        stages.append(_stage("constraints", "failed" if any(x["severity"] == "error" for x in constraint_d) else "passed", t, constraint_d,
                             constraints=len(constraints), references_checked=len(ref_before)))

    repaired_by = None
    if not attempt["ok"]:
        codes = {x["code"] for x in attempt["diagnostics"] if x["severity"] == "error"}
        if codes & REPAIRABLE and _plane(params_run) is not None:
            t = time.perf_counter()
            tried: list[dict[str, Any]] = []
            found = None
            for cand in _repair_candidates(project, params_run, shift_cap):
                trial = _try(project, command, cand["params"], constraints, ref_before, allow_reference_changes, before)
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
        return finish("verified", repaired=repaired_by, would_touch=attempt["ids"])

    t = time.perf_counter()
    ctx_note = note or ("supervised execution" + (f"; repair {repaired_by['id']} confirmed" if repaired_by else ""))
    scratch_fp = {i: _mesh_fp(attempt["scratch"], i) for i in attempt["ids"] if E.alive(attempt["scratch"], i)}
    try:
        with PB.context(actor=dict(actor) if actor else None, origin="supervised-execution", note=ctx_note):
            real = project.execute(command, params_run)
    except Exception as exc:                                              # noqa: BLE001 - the transaction already rolled back; say so
        stages.append(_stage("commit", "failed", t, [diag("commit.refused", "error", f"the real project refused what the copy accepted: {exc}")]))
        return finish("rejected")
    mismatched = [i for i, fp in scratch_fp.items() if _mesh_fp(project, i) != fp]
    if mismatched:
        project.undo()
        stages.append(_stage("commit", "rolled_back", t, [diag("commit.nondeterministic", "error", "the committed geometry differs from the verified copy; the command was undone", elements=mismatched)]))
        return finish("rolled_back")
    stages.append(_stage("commit", "passed", t, [], deterministic=True, elements=sorted(scratch_fp)))
    return finish("committed", result=real.get("result"), repaired=repaired_by)
