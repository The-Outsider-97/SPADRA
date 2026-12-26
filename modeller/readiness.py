"""Is a body ready to be simulated, and do bodies get in each other's way? Two read-only questions, answered in separate, named steps.

**Readiness** (``readiness``) goes through the steps an analysis needs, each with its own verdict, in this order: the specification makes sense, the body's operations ran, the result is a valid
solid, its surface can be given to a volume mesher, supports and loads sit on faces that exist, a solver ran, and where all of it came from. A step that failed blocks the ones that need it; a step
nobody could carry out is ``not_assessed``. SPADRA has no volume mesher and no finite-element solver, so the simulation step is always ``not_assessed`` and says why. Passing the other steps
means *the geometry can be meshed*. It says nothing about strength, stiffness or safety, and ``structural_verdict`` is always None.

**Interference** (``interference``) first compares bounding boxes (SLAI's sweep and prune), which can only rule pairs out, and then measures the pairs that are left: the volume two solids share
(SGEO's Boolean) and, when they share none, how far apart their surfaces are (SLAI's exact mesh distance). A pair that could not be measured is listed as ``not_assessed``, never as clear.

**Labelled mesh** (``labelled_mesh``) is a body's surface as triangles in which every triangle carries its face, the body and step the face came from, and every sharp edge the two faces it
separates. It is what a mesher or another program needs to keep supports, loads and materials on the right faces.
"""
from __future__ import annotations

import hashlib
import json
import math
from typing import Any

from . import geom as G
from . import lineage as LN
from . import xform as X
from .errors import ModellerError
from .model import Model
from .session import Session, op

STATES = ("passed", "warning", "failed", "blocked", "not_assessed", "not_requested")
NO_SOLVER = "SPADRA has no volume mesher and no finite-element solver, so nothing was simulated; have the exported geometry analysed by a qualified engineer in a validated program"
SCOPE = ("Checks of the geometry and of the analysis set-up only. A body that passes can be handed to a mesher; that is not a statement about strength, stiffness, stability or safety, and not a "
         "code-compliance check.")
MAX_BOUNDARIES = 200
MAX_MEASURED = 400


def _world(m: Model, S: Session, bid: str) -> G.PolyMesh:
    b = m.body(bid)
    res = S.state.bodies.get(bid)
    if res is None or res.mesh is None:
        raise ModellerError("body %s has not been evaluated" % bid)
    mat = X.world(m.d["objects"], b["object"])
    mesh = res.mesh.transformed(lambda p: X.apply(mat, p))
    if X.det3(mat) < 0:
        mesh.flip()
    return mesh


def _source(m: Model, bid: str, fid: str) -> dict[str, Any]:
    """Which body's face this really is (a wall cut by a Boolean belongs to the cutting body) and what that face is called there."""
    name, owner, trail = LN.origin_of(fid), bid, []
    while LN.operand_of(name) is not None:
        owner = LN.operand_of(name)                                                    # type: ignore[assignment]
        trail.append(owner)
        name = LN.origin_of(name.partition(":")[2])
    step = next((mid for mid in m.body(bid)["stack"] if trail and m.modifier(mid)["args"].get("operand") == trail[0]), None)
    return {"body": owner, "face": name, "step": step}


def _group(fid: str) -> str:
    """The surface a mesh face is a facet of: ``side:2:5`` and ``side:3:5`` are both ``side``."""
    return LN._coarse(LN.origin_of(fid))


# ----------------------------------------------------------------------------------------------------------------------- labelled mesh
def labelled(m: Model, S: Session, bid: str, angle: float = 20.0) -> dict[str, Any]:
    mesh = _world(m, S, bid)
    t = G.triangulate(mesh)
    faces = sorted(set(t["triangle_faces"]), key=list(mesh.f).index) if len(mesh.f) < 2000 else list(mesh.f)
    index = {f: i for i, f in enumerate(faces)}
    cosa = math.cos(math.radians(angle))
    normal = {f: mesh.face_normal(f) for f in faces}
    ids = {v: i for i, v in enumerate(t["vertex_ids"])}
    sharp = []
    for e, fs in mesh.edges().items():
        if len(fs) != 2 or G.dot(normal[fs[0]], normal[fs[1]]) < cosa:
            a, b = G.split_edge_id(e)
            sharp.append({"edge": [ids[a], ids[b]], "id": e, "faces": sorted(index[f] for f in set(fs))})
    return {"unit": m.unit, "body": bid, "name": m.body(bid)["name"], "revision": m.d["revision"], "vertices": t["vertices"], "vertex_ids": t["vertex_ids"], "triangles": t["triangles"],
            "triangle_face": [index[f] for f in t["triangle_faces"]],
            "faces": [{"id": f, "surface": _group(f), "source": _source(m, bid, f), "normal": [round(c, 12) for c in normal[f]], "area": mesh.face_area(f)} for f in faces],
            "sharp_edges": sharp, "sharp_angle": angle, "ambiguous_faces": [f for f in faces if LN.is_ambiguous(f)]}


@op("labelled_mesh", "Labelled mesh", mutates=False)
def q_labelled(m: Model, a: dict, S: Session):
    angle = a.get("angle", 20.0)
    if isinstance(angle, bool) or not isinstance(angle, (int, float)) or not 0 < angle < 180:
        raise ModellerError("the sharp angle is more than 0 and less than 180 degrees")
    return labelled(m, S, _body(m, a.get("body")), float(angle))


def _body(m: Model, bid: Any) -> str:
    if not isinstance(bid, str):
        raise ModellerError("name a body")
    m.body(bid)
    return bid


# ----------------------------------------------------------------------------------------------------------------------- interference
def interference(m: Model, S: Session, bodies: list[str] | None = None, clearance: float = 0.0) -> dict[str, Any]:
    from .modifiers import _boolean_geometry
    ids = bodies if bodies is not None else [b for b, r in m.d["bodies"].items() if r["visible"] and m.d["objects"][r["object"]]["visible"]]
    if len(set(ids)) < 2:
        raise ModellerError("choose at least two bodies to compare")
    mesh = {b: _world(m, S, b) for b in dict.fromkeys(ids) if S.state.bodies[b].mesh.f}
    names = list(mesh)
    out: dict[str, Any] = {"unit": m.unit, "revision": m.d["revision"], "clearance": clearance, "compared": len(names), "pairs": [], "ruled_out": 0, "not_assessed": []}
    try:
        import numpy as np
        from src.agents.spatial.world import collision as CO
        from src.agents.spatial.world.geometry import Mesh
    except ImportError as exc:
        raise ModellerError("comparing bodies needs SLAI's spatial module, which is not available here (%s)" % exc)
    lo, hi = (np.array([mesh[b].bounds()[k] for b in names]) for k in (0, 1))         # type: ignore[index]
    I, J = CO.aabb_overlap_pairs(lo, hi, tolerance=max(clearance, 0.0) + 1e-9 * max(1.0, float(np.abs(hi).max())))
    order = sorted(zip(I.tolist(), J.tolist()))
    out["ruled_out"] = len(names) * (len(names) - 1) // 2 - len(order)
    bvh: dict[str, Any] = {}

    def tree(b: str):
        if b not in bvh:
            t = G.triangulate(mesh[b])
            bvh[b] = CO.MeshBVH(Mesh(np.asarray(t["vertices"], float), np.asarray(t["triangles"], int)))
        return bvh[b]
    closed = {b: S.state.reports[b]["class"] == "closed_solid" for b in names}
    for n, (i, j) in enumerate(order):
        a, b = names[i], names[j]
        row: dict[str, Any] = {"a": a, "b": b, "names": [m.body(a)["name"], m.body(b)["name"]]}
        if n >= MAX_MEASURED:
            out["not_assessed"].append({**row, "reason": "more than %d pairs have touching boxes; compare fewer bodies at a time" % MAX_MEASURED})
            continue
        shared = None
        if closed[a] and closed[b]:
            try:
                v, f = _boolean_geometry(mesh[a], mesh[b], "intersect", m.d["tolerance"])
                P = np.asarray(v)[np.asarray(f)]
                shared = float(np.einsum("ij,ij->i", P[:, 0], np.cross(P[:, 1], P[:, 2])).sum() / 6)
                row["overlap_box"] = [np.asarray(v).min(axis=0).tolist(), np.asarray(v).max(axis=0).tolist()]
            except ModellerError as exc:
                if "empty" in str(exc):
                    shared = 0.0
                else:
                    out["not_assessed"].append({**row, "reason": str(exc)})
                    continue
        scale = float((hi[i] - lo[i]).max() + (hi[j] - lo[j]).max())
        if shared is not None and shared > 1e-9 * scale * m.d["tolerance"] * scale:
            out["pairs"].append({**row, "state": "overlap", "shared_volume": shared, "distance": 0.0})
            continue
        gap = CO.mesh_distance(tree(a), tree(b))
        if shared is None and gap <= m.d["tolerance"]:
            out["pairs"].append({**row, "state": "crossing", "shared_volume": None, "distance": 0.0, "note": "at least one of them is an open surface, so there is no shared volume to measure"})
        elif gap <= m.d["tolerance"]:
            out["pairs"].append({**row, "state": "touching", "shared_volume": 0.0, "distance": gap})
        elif gap < clearance:
            out["pairs"].append({**row, "state": "too_close", "shared_volume": 0.0, "distance": gap})
        else:
            out["ruled_out"] += 1
    out["clear"] = not out["not_assessed"] and not any(p["state"] in ("overlap", "crossing", "too_close") for p in out["pairs"])
    return out


@op("interference", "Interference check", mutates=False)
def q_interference(m: Model, a: dict, S: Session):
    bodies, gap = a.get("bodies"), a.get("clearance", 0.0)
    if bodies is not None and (not isinstance(bodies, list) or len(bodies) > 2000):
        raise ModellerError("bodies is a list of body ids")
    if isinstance(gap, bool) or not isinstance(gap, (int, float)) or not math.isfinite(gap) or gap < 0:
        raise ModellerError("the clearance is a length of zero or more")
    return interference(m, S, [_body(m, b) for b in bodies] if bodies is not None else None, float(gap))


# ----------------------------------------------------------------------------------------------------------------------- readiness
def _stage(key: str, title: str, state: str, message: str, **data: Any) -> dict[str, Any]:
    return {"stage": key, "title": title, "state": state, "message": message, **data}


def _surface_quality(mesh: G.PolyMesh, tri: dict) -> dict[str, Any]:
    V, T = tri["vertices"], tri["triangles"]
    worst, shortest, thin = 180.0, math.inf, 0
    for t in T:
        p = [V[i] for i in t]
        L = [math.dist(p[i], p[(i + 1) % 3]) for i in range(3)]
        shortest = min(shortest, *L)
        s = sorted(L)
        c = max(-1.0, min(1.0, (s[1] ** 2 + s[2] ** 2 - s[0] ** 2) / (2 * s[1] * s[2]))) if s[1] > 0 else 1.0
        ang = math.degrees(math.acos(c))
        worst = min(worst, ang)
        thin += ang < 0.1
    knife = 180.0
    at = None
    normal = {f: mesh.face_normal(f) for f in mesh.f}
    centre = {f: mesh.face_center(f) for f in mesh.f}
    for e, fs in mesh.edges().items():
        if len(fs) != 2:
            continue
        n0, n1 = normal[fs[0]], normal[fs[1]]
        between = math.degrees(math.acos(max(-1.0, min(1.0, G.dot(n0, n1)))))
        a, _ = G.split_edge_id(e)
        convex = G.dot(n0, G.sub(centre[fs[1]], mesh.v[a])) < 0
        inner = 180.0 - between if convex else 180.0 + between
        if inner < knife:
            knife, at = inner, e
    b = mesh.bounds()
    return {"triangles": len(T), "shortest_edge": shortest, "smallest_triangle_angle": worst, "needle_triangles": thin, "sharpest_material_angle": knife, "sharpest_edge": at,
            "diagonal": math.dist(*b) if b else 0.0}


def _shells(tri: dict) -> tuple[int, int]:
    """How many separate outer surfaces the solid has, and how many closed cavities inside."""
    parent = list(range(len(tri["vertices"])))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    for t in tri["triangles"]:
        for v in t[1:]:
            parent[find(v)] = find(t[0])
    volume: dict[int, float] = {}
    V = tri["vertices"]
    for t in tri["triangles"]:
        k = find(t[0])
        volume[k] = volume.get(k, 0.0) + G.dot(V[t[0]], G.cross(V[t[1]], V[t[2]]))
    return sum(v > 0 for v in volume.values()), sum(v < 0 for v in volume.values())


def _boundaries(spec: Any, m: Model, S: Session, bid: str, mesh: G.PolyMesh) -> dict[str, Any]:
    title = "Supports and loads on faces"
    if not spec:
        return _stage("boundaries", title, "not_requested", "No supports or loads were given.")
    if not isinstance(spec, list) or len(spec) > MAX_BOUNDARIES:
        return _stage("boundaries", title, "failed", "boundaries is a list of at most %d supports and loads" % MAX_BOUNDARIES)
    rows, problems, taken = [], [], {}
    groups: dict[str, list[str]] = {}
    for f in mesh.f:
        groups.setdefault(_group(f), []).append(f)
    for k, x in enumerate(spec):
        name = str(x.get("name") or "boundary %d" % (k + 1))[:80] if isinstance(x, dict) else "boundary %d" % (k + 1)
        if not isinstance(x, dict) or x.get("kind") not in ("support", "load") or not isinstance(x.get("faces"), list) or not x["faces"]:
            problems.append("%s: needs kind support or load, and faces" % name)
            continue
        found, missing = [], []
        for el in x["faces"]:
            if isinstance(el, dict) and "reference" in el:                             # a persistent reference: its own state decides
                rid = el["reference"]
                ref = m.d["references"].get(rid) if isinstance(rid, str) else None
                st = (S.state.refs or {}).get(rid) if ref else None
                if ref is None or ref["body"] != bid or ref["kind"] != "face" or st is None or st["state"] == "lost":
                    missing.append("reference %s (%s)" % (rid, (st or {}).get("note") or "not a face of this body"))
                else:
                    found.append(ref["element"])
            elif isinstance(el, str) and el in mesh.f:
                if LN.is_ambiguous(el):
                    missing.append("%s (one of several pieces that cannot be told apart; make a reference to it)" % el)
                else:
                    found.append(el)
            elif isinstance(el, str) and el in groups:                                 # a whole round or tiled surface by its common name
                found += groups[el]
            else:
                missing.append(str(el)[:80])
        area = sum(mesh.face_area(f) for f in set(found))
        if missing:
            problems.append("%s: these faces do not exist any more: %s" % (name, ", ".join(missing[:5])))
        for f in set(found):
            if f in taken and taken[f][1] != x["kind"]:
                problems.append("%s and %s both claim face %s, one as a support and one as a load" % (taken[f][0], name, f))
            taken[f] = (name, x["kind"])
        rows.append({"name": name, "kind": x["kind"], "faces": len(set(found)), "area": area, "missing": missing})
    kinds = {r["kind"] for r in rows if r["faces"]}
    if not problems and kinds != {"support", "load"}:
        return _stage("boundaries", title, "warning", "A static analysis needs at least one support and one load; only %s given." % (" and ".join(sorted(kinds)) or "nothing"), assignments=rows)
    return _stage("boundaries", title, "failed" if problems else "passed", "; ".join(problems) or "Every support and load sits on existing faces.", assignments=rows)


def readiness(m: Model, S: Session, bid: str, spec: dict | None = None) -> dict[str, Any]:
    from src.utils.spatial_formats.sgeo.analysis import analyze_mesh
    spec = spec or {}
    body = m.body(bid)
    stages: list[dict] = []
    # 1. the question itself
    wrong = []
    size = spec.get("element_size")
    if size is not None and (isinstance(size, bool) or not isinstance(size, (int, float)) or not math.isfinite(size) or size <= 0):
        wrong.append("element_size must be a length greater than zero")
        size = None
    if spec.get("unit") not in (None, m.unit):
        wrong.append("the specification is in %s but the model is in %s; nothing is converted silently" % (spec.get("unit"), m.unit))
    unknown = sorted(set(spec) - {"element_size", "unit", "boundaries", "material"})
    if unknown:
        wrong.append("unknown entries: %s" % ", ".join(map(str, unknown)))
    mat = spec.get("material")
    if mat is not None:
        if not isinstance(mat, dict):
            wrong.append("material is an object with youngs_modulus_gpa and poissons_ratio")
        else:
            for key, low, high in (("youngs_modulus_gpa", 0.0, 2000.0), ("poissons_ratio", -1.0, 0.5)):
                v = mat.get(key)
                if isinstance(v, bool) or not isinstance(v, (int, float)) or not low < v < high:
                    wrong.append("material.%s must lie between %g and %g" % (key, low, high))
    stages.append(_stage("specification", "Specification", "failed" if wrong else "passed", "; ".join(wrong) or "Units and values are consistent.", unit=m.unit))
    # 2. the operations
    res, rep = S.state.bodies.get(bid), S.state.reports.get(bid)
    steps = res.steps if res else []
    off = [s["name"] for s in steps if s.get("status") == "disabled"]
    ran = bool(res and res.mesh is not None and rep)
    stages.append(_stage("operations", "Operations", ("warning" if off else "passed") if ran else "failed",
                         ("%d steps ran" % sum(1 for s in steps if s.get("status") == "ok") + ("; switched off: " + ", ".join(off) if off else "")) if ran else "The body has not been evaluated.", steps=len(steps)))
    # 3. the solid, judged twice: by Modeller's validator and by SGEO's own analysis of the triangles
    solid, tri, mesh = False, None, None
    if ran:
        mesh = _world(m, S, bid)
        tri = G.triangulate(mesh)
        diag = analyze_mesh({"kind": "mesh", "vertices": tri["vertices"], "faces": tri["triangles"]})
        solid = bool(rep["ok"] and rep["class"] == "closed_solid" and diag.is_closed_oriented_surface and diag.signed_volume > 0)
        why = "; ".join(i["message"] for i in rep["issues"] if i["severity"] in ("error", "info")) or ("SGEO's own check does not find a closed surface" if not solid else "")
        stages.append(_stage("solid", "Valid solid", "passed" if solid else "failed", "Closed, oriented, not self-intersecting." if solid else why, solid_class=rep["class"], volume=diag.signed_volume if solid else None,
                             tolerance=m.d["tolerance"], representation=rep.get("representation"), self_intersection_checked=rep.get("self_intersections") is not None))
    else:
        stages.append(_stage("solid", "Valid solid", "blocked", "The operations have to run first."))
    # 4. the surface as a mesher will see it
    if solid and tri is not None and mesh is not None:
        q = _surface_quality(mesh, tri)
        bad, note = [], []
        if rep.get("self_intersections") is None:
            note.append("self-intersection was not checked (too many triangles)")
        if q["shortest_edge"] <= m.d["tolerance"]:
            bad.append("an edge of %.3g is within the model tolerance" % q["shortest_edge"])
        if q["sharpest_material_angle"] < 5.0:
            note.append("the material ends in a %.2f degree edge at %s: no mesh resolves that well" % (q["sharpest_material_angle"], q["sharpest_edge"]))
        q["pieces"], q["cavities"] = _shells(tri)
        if q["pieces"] > 1:
            note.append("the body is %d separate pieces; nothing holds them together in an analysis" % q["pieces"])
        if size is not None:
            fine = [e for e in _surface_edges(mesh) if e[1] < size]
            if fine:
                note.append("%d edges between surfaces are shorter than the element size %g (the shortest is %.4g)" % (len(fine), size, min(x for _, x in fine)))
            q["elements_estimate"] = int(round(S.state.reports[bid]["volume"] / (size ** 3 / (6 * math.sqrt(2)))))
            if q["elements_estimate"] > 5_000_000:
                note.append("about %d elements: too many for most solvers" % q["elements_estimate"])
        stages.append(_stage("mesh", "Can be meshed", "failed" if bad else "warning" if note else "passed", "; ".join(bad + note) or "The surface is a fit starting point for a volume mesher.",
                             basis="the surface only; no volume mesh was made", **q))
    else:
        stages.append(_stage("mesh", "Can be meshed", "blocked", "Only a valid solid can be meshed."))
    # 5. boundary conditions
    stages.append(_boundaries(spec.get("boundaries"), m, S, bid, mesh) if mesh is not None else _stage("boundaries", "Supports and loads on faces", "blocked", "There are no faces yet."))
    # 6. physics
    stages.append(_stage("simulation", "Simulation", "not_assessed", NO_SOLVER, solver={"available": False, "reached": False, "engine": None}))
    # 7. provenance
    text = json.dumps([tri["vertices"], tri["triangles"]], separators=(",", ":")) if tri else ""
    rec = (m.object(body["object"])["meta"] or {}).get("reconstruction")
    stages.append(_stage("provenance", "Where it came from", "passed", "Revision %d of %s." % (m.d["revision"], m.d["name"]), model=m.d["id"], revision=m.d["revision"], digest=m.digest(),
                         mesh_sha256=hashlib.sha256(text.encode()).hexdigest() if tri else None, recovered={k: rec.get(k) for k in ("kind", "state", "validated", "override")} if rec else None))
    ok = {s["stage"]: s["state"] in ("passed", "warning") for s in stages}
    return {"body": bid, "name": body["name"], "unit": m.unit, "stages": stages, "mesh_ready": all(ok[k] for k in ("specification", "operations", "solid", "mesh")),
            "analysis_defined": next(s["state"] for s in stages if s["stage"] == "boundaries") == "passed" and ok["specification"] and mat is not None, "structural_verdict": None, "scope": SCOPE}


def _surface_edges(mesh: G.PolyMesh) -> list[tuple[str, float]]:
    """The lengths of the real edges of the body: chains of mesh edges between the same two surfaces, not the chords of a round one by one."""
    length: dict[tuple[str, str], float] = {}
    for e, fs in mesh.edges().items():
        if len(fs) == 2:
            a, b = sorted((_group(fs[0]), _group(fs[1])))
            if a != b:
                p, q = G.split_edge_id(e)
                length[(a, b)] = length.get((a, b), 0.0) + math.dist(mesh.v[p], mesh.v[q])
    return [("%s / %s" % k, v) for k, v in length.items()]


@op("readiness", "Simulation readiness", mutates=False)
def q_readiness(m: Model, a: dict, S: Session):
    spec = a.get("spec")
    if spec is not None and not isinstance(spec, dict):
        raise ModellerError("the specification is an object")
    return readiness(m, S, _body(m, a.get("body")), spec)
