"""Persistent geometry references: faces, edges and vertices that keep their identity through edits, and say so plainly when they cannot.

SPADRA's older "semantic face reference" (``design_spec.resolve_face``) is a *descriptor* ("the outermost face with this normal"): it is re-evaluated on every run and
silently picks another face if the geometry changed. This module adds the thing it lacks, an **identity**:

  * references live in the element's LOCAL coordinates (the evaluated mesh before its placement), so moving, rotating or mirroring an element can never break one;
    the world transform is applied only when a reference is read
  * a reference has a stable id (``gr-<element>-f1``) that never changes and is never reused; it is stored in the element's own metadata (``spadra:georef``), so it is
    saved with the project, restored by undo/redo and rolled back with a failed command, exactly like every other property of the element
  * a reference remembers the geometry it stands for (a *snapshot*, not an index into a mesh) and, after **every** model command, :func:`reconcile` maps it onto the
    edited geometry with ``geotopo.map_faces``: ``resolved`` (it may have moved or been resized: a compatible parameter change), ``split``, ``merged``, ``deleted`` or
    ``ambiguous``. A reference that is not ``resolved`` is never bound to a guess; it stays in that state until a person re-binds it (``ref.rebind``)
  * an edge reference is the meeting of two face references, a vertex reference the meeting of three: they follow their faces and are looked up on the real
    corners and edges of the new geometry, so they are deleted (not moved to a neighbour) when the edge or corner no longer exists
  * SGEO already gives analytic boxes, and the faces derived from them by subdivision / local extrusion / bevel, persistent ids with parent lineage
    (``face_references``). Those ids are *used*: a reference records the SGEO face it matches, reports when that face has been subdivided into children, and a
    command may name a reference where it used to need an SGEO face id (:func:`sgeo_face_for`). Geometry alone cannot tell a subdivided coplanar face from a single
    face, which is why the SGEO lineage is consulted rather than re-derived

Deterministic and AI-free: the same project always resolves the same way. Honest limits: references are planar-face based (a smooth surface tessellated into many
triangles is many small faces); a face with more than ``MAX_TRIS`` triangles cannot be referenced; the matcher is bounded (``Tol.max_pairs``) and reports the bound
rather than guessing."""
from __future__ import annotations

import copy
import hashlib
import math
import threading
from collections import OrderedDict
from typing import Any, Mapping, Sequence

from ..tools.errors import BadRequest, NotFound
from ..tools.validation import choice, text
from src.utils.spatial_formats.common import transforms as T
from . import elements as E
from . import geotopo as GT
from .geotopo import FaceSnap, Tol, Topology, TopologyError
from .opgraph import diag

KEY = "georef"                       # element metadata: spadra:georef  (the registry)
TRACKED = "georef_tracked"           # element metadata: spadra:georef_tracked = True (cheap query for "which elements have references")
VERSION = 1
MAX_TRIS = 2000                      # a face with more triangles than this cannot be referenced (the snapshot is stored in the element)
MAX_REFS = 400                       # per element
MAX_HISTORY = 8
PICK_TOLERANCE = 1e-3                # m; default distance within which a picked point selects an edge or corner
TOL = GT.DEFAULT_TOL
STATES = ("resolved", "split", "merged", "deleted", "ambiguous", "unresolved")
_LOCK = threading.RLock()
_CACHE: "OrderedDict[str, Topology]" = OrderedDict()
CACHE_SIZE = 32                                                           # topologies kept at least ...
MAX_CACHE = 1024                                                          # ... and at most (memory bound); reconcile sizes the cache to twice the tracked elements within these limits
_limit = CACHE_SIZE


# ----------------------------------------------------------------------------------------------------------------------- the element's geometry
def _determinant(t: Sequence[float]) -> float:
    return (t[0] * (t[5] * t[10] - t[6] * t[9]) - t[1] * (t[4] * t[10] - t[6] * t[8]) + t[2] * (t[4] * t[9] - t[5] * t[8]))


def xf(project: Any, oid: str) -> tuple[float, ...]:
    """The element's placement in the world (row-major 4x4, SGEO convention), including its parents'."""
    return tuple(float(v) for v in project.model.world_transform(oid))


def local_mesh(project: Any, oid: str) -> tuple[list[Sequence[float]], list[Sequence[int]]]:
    """The element's *evaluated* mesh (modifiers applied) before its placement. References are kept in this frame."""
    from . import documentation as D
    mesh = D.evaluated_meshes(project).get(oid)
    if mesh is None:
        mesh = project.model.tessellate(oid)
    return [tuple(v) for v in mesh["vertices"]], [tuple(int(i) for i in f) for f in mesh["faces"]]


def world_mesh(project: Any, oid: str) -> tuple[list[tuple[float, float, float]], list[tuple[int, int, int]]]:
    """The element's evaluated mesh in world space (metres) with outward-facing triangles. A mirrored placement (negative determinant) reverses every triangle's winding;
    it is turned back here, so face normals never depend on how the element happens to be placed."""
    vertices, faces = local_mesh(project, oid)
    t = xf(project, oid)
    wv = [T.transform_point(t, v) for v in vertices]
    if _determinant(t) < 0:
        faces = [(a, c, b) for a, b, c in faces]
    return wv, [(int(a), int(b), int(c)) for a, b, c in faces]


def fingerprint(vertices: Sequence[Sequence[float]], faces: Sequence[Sequence[int]]) -> str:
    h = hashlib.sha1()
    for v in vertices:
        h.update(("%.9f,%.9f,%.9f;" % (v[0] + 0.0, v[1] + 0.0, v[2] + 0.0)).encode())
    for f in faces:
        h.update(("%d,%d,%d;" % (f[0], f[1], f[2])).encode())
    return h.hexdigest()[:20]


def topology_of(project: Any, oid: str) -> tuple[Topology, str]:
    """Faces, feature edges and corners of the element in its local frame (cached by the mesh's fingerprint, so an unchanged element costs one hash)."""
    vertices, faces = local_mesh(project, oid)
    fp = fingerprint(vertices, faces)
    with _LOCK:
        top = _CACHE.get(fp)
        if top is not None:
            _CACHE.move_to_end(fp)
            return top, fp
    top = GT.build_topology(vertices, faces, TOL)
    with _LOCK:
        _CACHE[fp] = top
        while len(_CACHE) > _limit:
            _CACHE.popitem(last=False)
    return top, fp


def to_world_snap(t: Sequence[float], snap: FaceSnap) -> FaceSnap:
    """A local face snapshot as it stands in the world under placement ``t`` (outward normal kept under a mirror)."""
    flip = _determinant(t) < 0
    tris = []
    for a, b, c in snap.tris:
        pa, pb, pc = (T.transform_point(t, x) for x in (a, b, c))
        tris.append((pa, pc, pb) if flip else (pa, pb, pc))
    return GT.snap_from_tris(tris)


def _w_point(t: Sequence[float], p: Sequence[float]) -> list[float]:
    return list(T.transform_point(t, p))


def _local_point(t: Sequence[float], p: Sequence[float]) -> tuple[float, float, float]:
    return T.transform_point(T.invert_transform(t), p)


def _local_normal(t: Sequence[float], n: Sequence[float]) -> tuple[float, float, float]:
    """A world normal in the local frame: the transpose of the linear block (the inverse of the inverse-transpose that carries normals to the world)."""
    v = GT._unit(n)
    return GT._unit((t[0] * v[0] + t[4] * v[1] + t[8] * v[2], t[1] * v[0] + t[5] * v[1] + t[9] * v[2], t[2] * v[0] + t[6] * v[1] + t[10] * v[2]))


def _local_scale(t: Sequence[float]) -> float:
    return max(T.scale_factors(t)) or 1.0


# ----------------------------------------------------------------------------------------------------------------------- registry storage
def _empty() -> dict[str, Any]:
    return {"version": VERSION, "next": 1, "fp": None, "refs": {}}


def registry(project: Any, oid: str) -> dict[str, Any]:
    """A detached copy of the element's registry (empty when it has none)."""
    meta = E.meta_of(project, oid)
    reg = E.m(meta, KEY)
    if not isinstance(reg, dict):
        return _empty()
    if reg.get("version") != VERSION:
        raise BadRequest(f"The geometry references of this element use format {reg.get('version')!r}, which this SPADRA does not read", hint="Open the project with the SPADRA that saved it")
    return copy.deepcopy(reg)


def _store(project: Any, oid: str, reg: Mapping[str, Any]) -> None:
    E._attach(project, oid, {KEY: dict(reg), TRACKED: True})


def tracked_ids(project: Any) -> list[str]:
    return list(project.model.query_ids(metadata={f"{E.NS}:{TRACKED}": True}, limit=10_000))


def _new_id(oid: str, reg: dict[str, Any], kind: str) -> str:
    n = int(reg["next"])
    reg["next"] = n + 1
    return f"gr-{oid.replace('-', '')[:8]}-{kind[0]}{n}"                # monotonic and never reused, even after a reference is released


def _event(project: Any, ref: dict[str, Any], event: str, **extra: Any) -> None:
    hist = ref.setdefault("history", [])
    hist.append({"revision": int(project.revision), "event": event, **extra})
    del hist[:-MAX_HISTORY]


def _snap_dict(face: GT.Face) -> dict[str, Any]:
    if len(face.tris) > MAX_TRIS:
        raise BadRequest(f"This face has {len(face.tris)} triangles; a reference can follow at most {MAX_TRIS}", hint="Reference a simpler face, or simplify the element")
    return face.snap().to_dict()


def describe(snap: FaceSnap) -> dict[str, Any]:
    return {"normal": [round(c, 9) for c in snap.normal], "offset": round(snap.offset, 9), "area": round(snap.area, 9), "centroid": [round(c, 9) for c in snap.centroid]}


# ----------------------------------------------------------------------------------------------------------------------- SGEO persistent face ids
def _face_cache(project: Any) -> dict[str, list[dict[str, Any]]] | None:
    """SGEO faces already read for this model revision (the project cache is emptied by every command, undo and redo, and the key names the revision as well)."""
    cache = getattr(project, "_cache", None)
    return cache.setdefault(("georef-sgeo-faces", project.model.revision), {}) if isinstance(cache, dict) else None


def _rows_to_faces(rows: Mapping[str, Any]) -> list[dict[str, Any]]:
    out = []
    for fid, row in rows.items():
        try:
            out.append({"id": fid, "parent": row.get("parent"), "center": tuple(float(c) for c in row["center"]), "normal": GT._unit(row["normal"])})
        except (KeyError, TypeError, ValueError, TopologyError):
            continue
    return out


def _sgeo_faces(project: Any, oid: str) -> list[dict[str, Any]]:
    """SGEO's persistent faces of the element (analytic boxes and what was derived from them by subdivision, local extrusion and bevel), in the element's local frame.
    Read once per element and model revision; callers must not change the returned list."""
    cache = _face_cache(project)
    if cache is not None and oid in cache:
        return cache[oid]
    try:
        out = _rows_to_faces(project.model.face_references(oid))
    except Exception:                                                     # noqa: BLE001 - an element SGEO cannot give faces for (an extrusion mesh, a family) simply has none
        out = []
    if cache is not None:
        cache[oid] = out
    return out


def _prime_sgeo_faces(project: Any, oids: Sequence[str]) -> None:
    """Read the SGEO faces of many elements with one evaluation of the modifier graph. ``face_references`` evaluates every modifier of the scene on each call, so n elements used to
    cost n scene evaluations (quadratic in a scene with many modifiers); an SGEO without ``face_references_many`` is simply asked element by element, as before."""
    cache = _face_cache(project)
    many = getattr(project.model, "face_references_many", None)
    need = [o for o in oids if cache is not None and o not in cache]
    if not need or many is None:
        return
    try:
        rows = many(need)
    except Exception:                                                     # noqa: BLE001 - fall back to the one-by-one path, which reports per element
        return
    for oid in need:
        cache[oid] = _rows_to_faces(rows.get(oid) or {})


def _sgeo_signature(faces: Sequence[Mapping[str, Any]]) -> str:
    return hashlib.sha1(";".join(sorted(f"{f['id']}>{f['parent']}" for f in faces)).encode()).hexdigest()[:12]


def sgeo_match(project: Any, oid: str, snap: FaceSnap, *, faces: Sequence[Mapping[str, Any]] | None = None, prefer: str | None = None) -> dict[str, Any]:
    """The SGEO face (id, parent, children) that is this whole face, or ``{}`` when SGEO has none for it or it cannot be told which. Of the faces that lie on the snapshot,
    the one that has no parent among them is the face itself; the others are its subdivision cells."""
    faces = _sgeo_faces(project, oid) if faces is None else list(faces)
    if not faces:
        return {}
    hits = [f for f in faces if 1.0 - GT._dot(f["normal"], snap.normal) <= 1e-6 and abs(GT._dot(f["center"], snap.normal) - snap.offset) <= 1e-5 and _inside(snap, f["center"])]
    if not hits:
        return {}
    ids = {h["id"] for h in hits}
    roots = [h for h in hits if h["parent"] not in ids]
    pick_ = next((h for h in hits if h["id"] == prefer), None) if prefer else None
    if pick_ is None:
        if len(roots) != 1:
            return {}
        pick_ = roots[0]
    return {"id": pick_["id"], "parent": pick_["parent"], "children": sorted(f["id"] for f in faces if f["parent"] == pick_["id"])}


def _inside(snap: FaceSnap, p: Sequence[float]) -> bool:
    u, v = GT._basis(snap.normal)
    q = (GT._dot(p, u), GT._dot(p, v))
    return any(GT._point_in_tri(q, GT._proj(t, u, v), 1e-7) for t in snap.tris)


def sgeo_face_for(project: Any, ref_id: str) -> str:
    """The SGEO face id for a face reference, so a command that takes an SGEO face id (``model.modifier`` with ``face_id``) can be given the reference instead."""
    oid, ref = find(project, ref_id)
    require_face(project, ref_id)
    if ref.get("sgeo"):
        return str(ref["sgeo"])
    m = sgeo_match(project, oid, FaceSnap.from_dict(ref["snap"]))
    if not m:
        raise BadRequest("SGEO has no persistent face for this reference (it is not a face of an analytic box or of faces derived from one)",
                         details={"diagnostics": [diag("reference.no_sgeo_face", "error", "no SGEO face lies on this reference", ref=ref_id)]},
                         hint="Face modifiers apply to boxes and the faces derived from them")
    return str(m["id"])


# ----------------------------------------------------------------------------------------------------------------------- lookup
def find(project: Any, ref_id: str) -> tuple[str, dict[str, Any]]:
    """The element and the stored record of a reference id. Ids carry the element's id prefix, but the registry is the authority."""
    if not isinstance(ref_id, str) or not ref_id.startswith("gr-"):
        raise BadRequest("That is not a geometry reference id")
    for oid in tracked_ids(project):
        if not ref_id.startswith("gr-" + oid.replace("-", "")[:8] + "-"):
            continue
        reg = registry(project, oid)
        if ref_id in reg["refs"]:
            return oid, reg["refs"][ref_id]
    raise NotFound(f"The geometry reference {ref_id} does not exist",
                   details={"diagnostics": [diag("reference.missing", "error", f"{ref_id} is not in the project (it was released, or never existed)")]})


def info(project: Any, ref_id: str) -> dict[str, Any]:
    oid, ref = find(project, ref_id)
    return _public(project, oid, ref_id, ref)


def _public(project: Any, oid: str, ref_id: str, ref: Mapping[str, Any]) -> dict[str, Any]:
    """A reference as a viewer or a person sees it: geometry in *world* coordinates (metres), whatever frame it is stored in."""
    t = xf(project, oid)
    out: dict[str, Any] = {"id": ref_id, "element": oid, "kind": ref["kind"], "label": ref.get("label"), "state": ref["state"], "history": list(ref.get("history", []))}
    if ref["kind"] == "face":
        out["geometry"] = describe(to_world_snap(t, FaceSnap.from_dict(ref["snap"])))
        if ref.get("cell"):
            out["cell"] = True
            out["geometry"]["centroid"] = [round(c, 9) for c in _w_point(t, ref["center"])]
        if ref.get("sgeo"):
            out["sgeo"] = ref["sgeo"]
        for key in ("children", "candidates", "subdivided_into", "parent"):
            if ref.get(key):
                out[key] = ref[key]
    elif ref["kind"] == "edge":
        out.update({"faces": ref["faces"], "geometry": {"a": [round(c, 9) for c in _w_point(t, ref["a"])], "b": [round(c, 9) for c in _w_point(t, ref["b"])]}})
    else:
        out.update({"faces": ref["faces"], "geometry": {"point": [round(c, 9) for c in _w_point(t, ref["point"])]}})
    if ref.get("reason"):
        out["reason"] = ref["reason"]
    return out


def list_refs(project: Any, oid: str) -> list[dict[str, Any]]:
    reg = registry(project, oid)
    return [_public(project, oid, rid, ref) for rid, ref in sorted(reg["refs"].items(), key=lambda kv: int(kv[0].rsplit("-", 1)[1][1:]))]


def require_face(project: Any, ref_id: str, *, allow: Sequence[str] = ("resolved",)) -> dict[str, Any]:
    """The current plane of a face reference, in world coordinates, or a precise refusal. This is what a command calls where it needs a face: a reference that was split,
    merged, deleted or left ambiguous by an edit is *refused with the reason*, never answered with a nearby face."""
    oid, ref = find(project, ref_id)
    if ref["kind"] != "face":
        raise BadRequest(f"{ref_id} is an {ref['kind']} reference, not a face")
    if ref["state"] not in allow:
        raise BadRequest(f"The face reference {ref_id} is {ref['state']}: {ref.get('reason') or 'it no longer stands for one face'}",
                         details={"diagnostics": [diag(f"reference.{ref['state']}", "error", ref.get("reason") or f"the face is {ref['state']}", ref=ref_id,
                                                       candidates=ref.get("candidates", ref.get("children", [])))]},
                         hint="Choose the face again with ref.rebind")
    t = xf(project, oid)
    w = to_world_snap(t, FaceSnap.from_dict(ref["snap"]))
    origin = _w_point(t, ref["center"]) if ref.get("cell") else list(w.centroid)
    return {"id": ref_id, "element": oid, "origin": origin, "normal": list(w.normal), "offset": w.offset, "area": w.area, "state": ref["state"], "cell": bool(ref.get("cell"))}


def plane_of(project: Any, ref_id: str) -> dict[str, Any]:
    """Origin and normal of a resolved face reference (what a plane-based operation such as Split consumes)."""
    return require_face(project, ref_id)


# ----------------------------------------------------------------------------------------------------------------------- binding
def _face_index_at(top: Topology, point: Sequence[float], normal: Sequence[float] | None) -> int:
    hits = top.face_at(point, TOL)
    if normal is not None:
        n = GT._unit(normal)
        hits = [i for i in hits if 1.0 - GT._dot(top.faces[i].normal, n) <= 1e-6]
    if not hits:
        raise BadRequest("No face of the element lies at that point" + (" with that normal" if normal is not None else ""),
                         details={"diagnostics": [diag("reference.no_face", "error", "the point is not on a face")]})
    if len(hits) > 1:
        raise BadRequest(f"{len(hits)} faces meet at that point; give the normal of the face you mean",
                         details={"diagnostics": [diag("reference.ambiguous_pick", "error", "the point is on an edge or corner shared by several faces",
                                                       candidates=[describe(top.faces[i].snap()) for i in hits])]})
    return hits[0]


def _face_index_by_normal(top: Topology, normal: Sequence[float], pick: str) -> int:
    n = GT._unit(normal)
    cands = [f for f in top.faces if 1.0 - GT._dot(f.normal, n) <= 1e-9]
    if not cands:
        raise BadRequest("No face with that normal exists on the element", hint="face normals: " + ", ".join(str([round(c, 3) for c in f.normal]) for f in top.faces[:8]))
    best = max(cands, key=lambda f: f.offset) if pick == "max" else min(cands, key=lambda f: f.offset)
    tied = [f for f in cands if abs(f.offset - best.offset) <= TOL.lin]
    if len(tied) > 1:
        raise BadRequest(f"{len(tied)} separate faces share that normal and position; select one by a point on it",
                         details={"diagnostics": [diag("reference.ambiguous_pick", "error", "several coplanar faces", candidates=[describe(f.snap()) for f in tied])]})
    return best.index


def _select_face(project: Any, oid: str, top: Topology, p: Mapping[str, Any]) -> int:
    """Which face of ``top`` a world-space selector (``at`` [+ ``normal``], or ``normal`` [+ ``pick``]) means; the answer is an index valid only inside this call."""
    t = xf(project, oid)
    normal = _local_normal(t, _direction(p["normal"])) if p.get("normal") is not None else None
    if p.get("at") is not None:
        return _face_index_at(top, _local_point(t, _point(p["at"])), normal)
    if normal is not None:
        return _face_index_by_normal(top, normal, choice(p.get("pick", "max"), ("max", "min"), "pick"))
    raise BadRequest("Say which face: a point on it (at), its normal, or an SGEO face id")


def _existing_face_ref(reg: Mapping[str, Any], snap: FaceSnap) -> str | None:
    """A resolved face reference that already stands for exactly this face (same plane, same extent): binding twice returns the same id instead of minting a second."""
    for rid, ref in reg["refs"].items():
        if ref["kind"] != "face" or ref["state"] != "resolved" or ref.get("cell"):
            continue
        other = FaceSnap.from_dict(ref["snap"])
        if 1.0 - GT._dot(other.normal, snap.normal) <= TOL.ang and abs(other.offset - snap.offset) <= TOL.lin and abs(other.area - snap.area) <= 1e-9 * max(1.0, snap.area):
            if GT.overlap_area(other, snap, TOL) >= 0.999 * snap.area:
                return rid
    return None


def _add_face(project: Any, oid: str, reg: dict[str, Any], top: Topology, index: int, label: str | None, *, parent: str | None = None, auto: bool = False) -> str:
    snap = top.faces[index].snap()
    found = _existing_face_ref(reg, snap)
    if found:
        if label and not reg["refs"][found].get("label"):
            reg["refs"][found]["label"] = label
        return found
    if len(reg["refs"]) >= MAX_REFS:
        raise BadRequest(f"An element can hold at most {MAX_REFS} geometry references")
    rid = _new_id(oid, reg, "face")
    ref: dict[str, Any] = {"kind": "face", "label": label, "state": "resolved", "snap": _snap_dict(top.faces[index]), "history": []}
    match = sgeo_match(project, oid, snap)
    if match:
        ref["sgeo"] = match["id"]
        if match["children"]:
            ref["subdivided_into"] = match["children"]
    if parent:
        ref["parent"] = parent
    if auto:
        ref["auto"] = True
    _event(project, ref, "bound")
    reg["refs"][rid] = ref
    return rid


def _add_cell(project: Any, oid: str, reg: dict[str, Any], top: Topology, sgeo: Mapping[str, Any], label: str | None) -> str:
    """A reference to one SGEO subdivision cell. A cell is a *region* of a planar face, which geometry alone cannot tell from the face, so its identity is SGEO's persistent
    face id; the plane it lies in is taken from the host face and followed on every edit."""
    for rid, ref in reg["refs"].items():
        if ref.get("cell") and ref.get("sgeo") == sgeo["id"] and ref["state"] == "resolved":
            return rid
    idx = _face_index_at(top, sgeo["center"], sgeo["normal"])
    if len(reg["refs"]) >= MAX_REFS:
        raise BadRequest(f"An element can hold at most {MAX_REFS} geometry references")
    rid = _new_id(oid, reg, "face")
    ref = {"kind": "face", "cell": True, "label": label, "state": "resolved", "snap": _snap_dict(top.faces[idx]), "sgeo": sgeo["id"],
           "center": [round(c, 9) for c in sgeo["center"]], "history": []}
    if sgeo.get("parent"):
        ref["sgeo_parent"] = sgeo["parent"]
    _event(project, ref, "bound")
    reg["refs"][rid] = ref
    return rid


def _corner_faces(top: Topology, point: Sequence[float]) -> list[int]:
    s: set[int] = set()
    for e in top.edges:
        for p in (e.a, e.b):
            if GT._norm(GT._sub(p, point)) <= TOL.lin * 10:
                s.update(e.faces)
    return sorted(s)


def bind(project: Any, p: Mapping[str, Any]) -> dict[str, Any]:
    """Give a face, edge or vertex of an element a persistent id (world coordinates, metres).

    face    ``at`` (a point on it; add ``normal`` where several faces meet), or ``normal`` (+ ``pick`` = ``max``/``min``), or ``sgeo_face`` (an SGEO face id: a subdivision
            cell becomes a reference of its own, followed by SGEO's persistent id)
    edge    ``faces`` = two face references, or ``at`` = a point on the edge (the faces are bound as needed)
    vertex  ``faces`` = three face references, or ``at`` = a point at the corner when exactly three faces meet there
    Binding the same geometry twice returns the same id."""
    oid = text(p.get("id"), "id", 80)
    if not E.alive(project, oid):
        raise NotFound(f"Element {oid} does not exist")
    kind = choice(p.get("kind", "face"), ("face", "edge", "vertex"), "kind")
    label = text(p["label"], "label", 80) if p.get("label") else None
    top, fp = topology_of(project, oid)
    reg = registry(project, oid)
    before = set(reg["refs"])
    tol = p.get("tolerance", PICK_TOLERANCE)
    if isinstance(tol, bool) or not isinstance(tol, (int, float)) or not (1e-9 <= tol <= 1.0):
        raise BadRequest("tolerance must be between 1e-9 and 1 metre")
    tol_local = tol / _local_scale(xf(project, oid))
    if kind == "face":
        if p.get("sgeo_face"):
            sid = text(p["sgeo_face"], "sgeo_face", 80)
            sg = _sgeo_faces(project, oid)
            hit = next((f for f in sg if f["id"] == sid), None)
            if hit is None:
                raise BadRequest("SGEO has no such face on this element")
            if hit["parent"]:
                rid = _add_cell(project, oid, reg, top, hit, label)
            else:
                rid = _add_face(project, oid, reg, top, _face_index_at(top, hit["center"], hit["normal"]), label)
        else:
            rid = _add_face(project, oid, reg, top, _select_face(project, oid, top, p), label)
    elif kind == "edge":
        rid = _add_edge(project, oid, reg, top, _two_faces(project, oid, reg, top, p, tol_local), label)
    else:
        rid = _add_vertex(project, oid, reg, top, _three_faces(project, oid, reg, top, p, tol_local), label)
    reg["fp"] = _full_fp(project, oid, fp)
    _store(project, oid, reg)
    created = sorted(set(reg["refs"]) - before)
    return {"ref": rid, "created": created, "reference": _public(project, oid, rid, reg["refs"][rid])}


def _full_fp(project: Any, oid: str, mesh_fp: str) -> str:
    return mesh_fp + "|" + _sgeo_signature(_sgeo_faces(project, oid))


def _direction(value: Any) -> tuple[float, float, float]:
    if not isinstance(value, (list, tuple)) or len(value) != 3 or any(isinstance(c, bool) or not isinstance(c, (int, float)) for c in value) or not any(value):
        raise BadRequest("A normal is three numbers [x, y, z], not all zero")
    return float(value[0]), float(value[1]), float(value[2])


def _point(v: Any) -> tuple[float, float, float]:
    if not isinstance(v, (list, tuple)) or len(v) != 3 or not all(isinstance(c, (int, float)) and not isinstance(c, bool) and math.isfinite(c) for c in v):
        raise BadRequest("A point is three finite numbers [x, y, z] in metres")
    return (float(v[0]), float(v[1]), float(v[2]))


def _resolved_face_ref(reg: Mapping[str, Any], rid: Any) -> dict[str, Any]:
    ref = reg["refs"].get(rid) if isinstance(rid, str) else None
    if ref is None or ref["kind"] != "face":
        raise BadRequest(f"{rid!r} is not a face reference of this element")
    if ref["state"] != "resolved":
        raise BadRequest(f"The face reference {rid} is {ref['state']}; it cannot define an edge or vertex")
    if ref.get("cell"):
        raise BadRequest(f"{rid} is a subdivision cell, a region of a face; an edge or vertex is defined by whole faces")
    return ref


def _two_faces(project: Any, oid: str, reg: dict[str, Any], top: Topology, p: Mapping[str, Any], tol: float) -> list[str]:
    if p.get("faces") is not None:
        ids = list(p["faces"])
        if len(ids) != 2 or ids[0] == ids[1]:
            raise BadRequest("An edge is the meeting of two different faces")
        for rid in ids:
            _resolved_face_ref(reg, rid)
        return ids
    if p.get("at") is None:
        raise BadRequest("Say which edge: the two faces it joins (faces), or a point on it (at)")
    pt = _local_point(xf(project, oid), _point(p["at"]))
    near = sorted(((GT.point_segment_distance(pt, e.a, e.b), k) for k, e in enumerate(top.edges)), key=lambda x: (x[0], x[1]))
    near = [x for x in near if x[0] <= tol]
    if not near:
        raise BadRequest("No edge of the element lies within the tolerance of that point")
    if len(near) > 1 and abs(near[0][0] - near[1][0]) <= tol * 0.01 and top.edges[near[0][1]].faces != top.edges[near[1][1]].faces:
        raise BadRequest("Two edges are equally close to that point (a corner); pick a point along one edge")
    e = top.edges[near[0][1]]
    return [_add_face(project, oid, reg, top, i, None, auto=True) for i in e.faces]


def _three_faces(project: Any, oid: str, reg: dict[str, Any], top: Topology, p: Mapping[str, Any], tol: float) -> list[str]:
    if p.get("faces") is not None:
        ids = list(p["faces"])
        if len(ids) != 3 or len(set(ids)) != 3:
            raise BadRequest("A vertex is the meeting of three different faces")
        for rid in ids:
            _resolved_face_ref(reg, rid)
        return ids
    if p.get("at") is None:
        raise BadRequest("Say which vertex: the three faces that meet there (faces), or a point at it (at)")
    pt = _local_point(xf(project, oid), _point(p["at"]))
    near = [c for c in top.corners if GT._norm(GT._sub(c, pt)) <= tol]
    if len(near) != 1:
        raise BadRequest("No single corner of the element lies within the tolerance of that point" if not near else "Several corners lie within the tolerance of that point; pick a point nearer one")
    faces = _corner_faces(top, near[0])
    if len(faces) != 3:
        raise BadRequest(f"{len(faces)} faces meet at that corner; a vertex reference needs exactly three. Name three of them with 'faces'",
                         details={"diagnostics": [diag("reference.corner_not_trivalent", "error", f"{len(faces)} faces meet at the corner")]})
    return [_add_face(project, oid, reg, top, i, None, auto=True) for i in faces]


def _add_edge(project: Any, oid: str, reg: dict[str, Any], top: Topology, ids: list[str], label: str | None) -> str:
    sa, sb = (FaceSnap.from_dict(reg["refs"][i]["snap"]) for i in ids)
    try:
        GT.plane_intersection_line(sa.normal, sa.offset, sb.normal, sb.offset)
    except TopologyError as exc:
        raise BadRequest(str(exc)) from exc
    ia, ib = _match_index(top, sa), _match_index(top, sb)
    cands = [e for e in top.edges if set(e.faces) == {ia, ib}]
    if not cands:
        raise BadRequest("These two faces do not share an edge on the element")
    if len(cands) > 1:
        raise BadRequest(f"These faces meet in {len(cands)} separate edges; say which with a point on it (at)", hint="Bind the edge with 'at'")
    for rid, ref in reg["refs"].items():                                     # binding twice gives the same id
        if ref["kind"] == "edge" and ref["state"] == "resolved" and sorted(ref["faces"]) == sorted(ids):
            return rid
    rid = _new_id(oid, reg, "edge")
    ref = {"kind": "edge", "label": label, "state": "resolved", "faces": list(ids), "a": [round(c, 9) for c in cands[0].a], "b": [round(c, 9) for c in cands[0].b], "history": []}
    _event(project, ref, "bound")
    reg["refs"][rid] = ref
    return rid


def _add_vertex(project: Any, oid: str, reg: dict[str, Any], top: Topology, ids: list[str], label: str | None) -> str:
    snaps = [FaceSnap.from_dict(reg["refs"][i]["snap"]) for i in ids]
    try:
        pt = GT.three_plane_point([(s.normal, s.offset) for s in snaps])
    except TopologyError as exc:
        raise BadRequest(str(exc)) from exc
    if not any(GT._norm(GT._sub(c, pt)) <= TOL.lin * 10 for c in top.corners):
        raise BadRequest("The three faces meet at a point that is not a corner of the element")
    for rid, ref in reg["refs"].items():
        if ref["kind"] == "vertex" and ref["state"] == "resolved" and sorted(ref["faces"]) == sorted(ids):
            return rid
    rid = _new_id(oid, reg, "vertex")
    ref = {"kind": "vertex", "label": label, "state": "resolved", "faces": list(ids), "point": [round(c, 9) for c in pt], "history": []}
    _event(project, ref, "bound")
    reg["refs"][rid] = ref
    return rid


def _match_index(top: Topology, snap: FaceSnap) -> int:
    """The face of the current topology that is exactly this snapshot (coplanar, same extent): used when nothing has changed since the snapshot was taken."""
    best = None
    for f in top.faces:
        if 1.0 - GT._dot(f.normal, snap.normal) <= TOL.ang and abs(f.offset - snap.offset) <= TOL.lin:
            ov = GT.overlap_area(snap, f.snap(), TOL)
            if ov >= 0.999 * min(snap.area, f.area) and (best is None or ov > best[0]):
                best = (ov, f.index)
    if best is None:
        raise BadRequest("The face no longer exists in the element's geometry; re-bind it")
    return best[1]


def release(project: Any, p: Mapping[str, Any]) -> dict[str, Any]:
    """Remove a reference. A face that an edge or vertex reference stands on cannot be released until they are (``cascade=true`` releases them too)."""
    rid = text(p.get("ref"), "ref", 80)
    oid, _ = find(project, rid)
    reg = registry(project, oid)
    users = sorted(k for k, r in reg["refs"].items() if k != rid and rid in r.get("faces", []))
    if users and not p.get("cascade"):
        raise BadRequest(f"{rid} is used by {', '.join(users)}", hint="Release those first, or pass cascade=true")
    for k in [rid, *users]:
        reg["refs"].pop(k, None)
    _store(project, oid, reg)
    return {"released": [rid, *users]}


def rebind(project: Any, p: Mapping[str, Any]) -> dict[str, Any]:
    """Point an unresolved reference (split, merged, deleted, ambiguous) at a face a person chose, with the same selectors as ``bind``. The id stays the same, so everything
    that used the reference follows it, and the history records the choice: this is the one way a reference changes meaning."""
    rid = text(p.get("ref"), "ref", 80)
    oid, ref = find(project, rid)
    if ref["kind"] != "face" or ref.get("cell"):
        raise BadRequest("Edge, vertex and cell references follow their faces: re-bind a face")
    top, fp = topology_of(project, oid)
    idx = _select_face(project, oid, top, p)
    reg = registry(project, oid)
    ref = reg["refs"][rid]
    old = ref["state"]
    ref["snap"] = _snap_dict(top.faces[idx])
    ref["state"] = "resolved"
    for key in ("reason", "candidates", "children"):
        ref.pop(key, None)
    m = sgeo_match(project, oid, top.faces[idx].snap())
    ref["sgeo"] = m.get("id")
    _event(project, ref, "rebound", previous_state=old, by="user")
    for other in reg["refs"].values():                                     # edges and vertices that stood on it may follow it again
        if other["kind"] in ("edge", "vertex") and rid in other["faces"] and other["state"] in ("unresolved", "deleted"):
            other["state"] = "resolved"
            other.pop("reason", None)
    reg["fp"] = None
    _store(project, oid, reg)
    reconcile_element(project, oid)
    return {"ref": rid, "reference": info(project, rid)}


# ----------------------------------------------------------------------------------------------------------------------- reconciliation after an edit
def reconcile(project: Any) -> None:
    """Called by ``Project.execute`` after every model command: every element that has references is re-resolved against its edited geometry, inside the same transaction.
    A reference that cannot be followed is *marked*, never dropped; a damaged mesh marks its references ``unresolved`` instead of failing the user's command."""
    global _limit
    ids = tracked_ids(project)
    _limit = min(MAX_CACHE, max(CACHE_SIZE, 2 * len(ids)))                  # a cache smaller than the tracked set would rebuild every topology on every command
    alive = [oid for oid in ids if E.alive(project, oid)]
    _prime_sgeo_faces(project, alive)
    for oid in alive:
        reconcile_element(project, oid)


def reconcile_element(project: Any, oid: str) -> dict[str, Any]:
    reg = registry(project, oid)
    if not reg["refs"]:
        return {"changes": [], "diagnostics": []}
    try:
        top, mesh_fp = topology_of(project, oid)
    except (TopologyError, BadRequest) as exc:
        changes = []
        for rid, ref in reg["refs"].items():
            if ref["state"] == "resolved":
                ref["state"] = "unresolved"
                ref["reason"] = f"the element's geometry cannot be analysed: {exc}"
                _event(project, ref, "unresolved", reason=str(exc)[:200])
                changes.append({"ref": rid, "state": "unresolved"})
        reg["fp"] = None
        _store(project, oid, reg)
        return {"changes": changes, "diagnostics": [diag("reference.unresolved", "warning", f"geometry could not be analysed: {exc}", element=oid)]}
    sg = _sgeo_faces(project, oid)
    fp = mesh_fp + "|" + _sgeo_signature(sg)
    if reg.get("fp") == fp:
        return {"changes": [], "diagnostics": []}
    changes: list[dict[str, Any]] = []
    diagnostics: list[dict[str, Any]] = []
    new_snaps = [f.snap() for f in top.faces]
    active = [(rid, ref) for rid, ref in sorted(reg["refs"].items()) if ref["kind"] == "face" and ref["state"] == "resolved" and not ref.get("cell")]
    try:
        mapped = GT.map_faces([FaceSnap.from_dict(ref["snap"]) for _, ref in active], new_snaps, TOL) if active else []
    except TopologyError as exc:
        for rid, ref in active:
            ref["state"], ref["reason"] = "unresolved", str(exc)
            _event(project, ref, "unresolved", reason=str(exc)[:200])
            changes.append({"ref": rid, "state": "unresolved"})
        mapped, active = [], []
        diagnostics.append(diag("reference.unresolved", "warning", str(exc), element=oid))
    face_index: dict[str, int] = {}
    for (rid, ref), res in zip(active, mapped):
        state = res["state"]
        if state == "resolved":
            j = res["targets"][0]
            ref["snap"] = _snap_dict(top.faces[j])
            face_index[rid] = j
            m = sgeo_match(project, oid, new_snaps[j], faces=sg, prefer=ref.get("sgeo"))
            ref["sgeo"] = m.get("id")
            if m and m["children"]:
                ref["subdivided_into"] = m["children"]
            else:
                ref.pop("subdivided_into", None)
            if res["moved"] or res["resized"]:
                _event(project, ref, "moved" if res["moved"] else "resized")
                changes.append({"ref": rid, "state": "resolved", "moved": bool(res["moved"]), "resized": bool(res["resized"])})
            continue
        ref["state"] = state
        ref["reason"] = res["reason"]
        if state == "split":
            ref["children"] = [_add_face(project, oid, reg, top, j, None, parent=rid) for j in res["targets"]]
        elif state in ("ambiguous", "merged"):
            ref["candidates"] = [describe(new_snaps[j]) for j in res["targets"]]
        _event(project, ref, state, reason=res["reason"])
        changes.append({"ref": rid, "state": state, "reason": res["reason"]})
        diagnostics.append(diag(f"reference.{state}", "warning", f"face reference {rid}: {res['reason']}", element=oid, ref=rid))
    by_id = {f["id"]: f for f in sg}
    for rid, ref in sorted(reg["refs"].items()):                           # SGEO subdivision cells: SGEO's persistent id is the identity, the host face supplies the plane
        if not (ref["kind"] == "face" and ref.get("cell") and ref["state"] == "resolved"):
            continue
        f = by_id.get(ref["sgeo"])
        if f is None:
            _fail_dependent(project, ref, rid, "deleted", "SGEO no longer has this face: a topology edit removed or replaced it", changes, diagnostics, oid)
            continue
        host = [i for i in top.face_at(f["center"], TOL) if 1.0 - GT._dot(top.faces[i].normal, f["normal"]) <= 1e-6]
        if len(host) != 1:
            _fail_dependent(project, ref, rid, "unresolved", "the cell no longer lies on exactly one face", changes, diagnostics, oid)
            continue
        ref["snap"] = _snap_dict(top.faces[host[0]])
        new_center = [round(c, 9) for c in f["center"]]
        if new_center != ref["center"]:
            ref["center"] = new_center
            _event(project, ref, "moved")
            changes.append({"ref": rid, "state": "resolved", "moved": True})
        kids = sorted(g["id"] for g in sg if g["parent"] == ref["sgeo"])
        if kids:
            ref["subdivided_into"] = kids
        else:
            ref.pop("subdivided_into", None)
    for rid, ref in sorted(reg["refs"].items()):
        if ref["kind"] == "edge":
            _follow_edge(project, reg, top, rid, ref, face_index, changes, diagnostics, oid)
    for rid, ref in sorted(reg["refs"].items()):
        if ref["kind"] == "vertex":
            _follow_vertex(project, reg, top, rid, ref, face_index, changes, diagnostics, oid)
    reg["fp"] = fp
    _store(project, oid, reg)
    return {"changes": changes, "diagnostics": diagnostics}


def _index_of(face_index: Mapping[str, int], reg: Mapping[str, Any], rid: str, top: Topology) -> int | None:
    if rid in face_index:
        return face_index[rid]
    ref = reg["refs"].get(rid)
    if ref and ref["state"] == "resolved":                                    # a face that did not change this time: find it again exactly
        try:
            return _match_index(top, FaceSnap.from_dict(ref["snap"]))
        except BadRequest:
            return None
    return None


def _follow_edge(project: Any, reg: dict[str, Any], top: Topology, rid: str, ref: dict[str, Any], face_index: Mapping[str, int], changes: list, diagnostics: list, oid: str) -> None:
    if ref["state"] != "resolved":
        return
    idx = [_index_of(face_index, reg, f, top) for f in ref["faces"]]
    if None in idx:
        bad = [f for f, i in zip(ref["faces"], idx) if i is None]
        _fail_dependent(project, ref, rid, "unresolved", f"it stands on face reference {', '.join(bad)}, which is {', '.join(reg['refs'][b]['state'] for b in bad)}", changes, diagnostics, oid)
        return
    cands = [e for e in top.edges if set(e.faces) == set(idx)]
    if not cands:
        _fail_dependent(project, ref, rid, "deleted", "the two faces no longer meet in an edge", changes, diagnostics, oid)
        return
    a, b = ref["a"], ref["b"]
    scored = []
    for e in cands:
        d = GT._unit(GT._sub(e.b, e.a))
        t0, t1 = sorted((GT._dot(GT._sub(a, e.a), d), GT._dot(GT._sub(b, e.a), d)))
        lo, hi = max(0.0, t0), min(e.length, t1)
        scored.append((max(0.0, hi - lo), e))
    keep = [s for s in scored if s[0] > 1e-9 or len(cands) == 1]
    if len(keep) != 1:
        _fail_dependent(project, ref, rid, "ambiguous", f"the faces now meet in {len(cands)} edges and the old edge does not single one out", changes, diagnostics, oid)
        return
    e = keep[0][1]
    na, nb = [round(c, 9) for c in e.a], [round(c, 9) for c in e.b]
    if GT._norm(GT._sub(na, a)) > 1e-9 or GT._norm(GT._sub(nb, b)) > 1e-9:
        if GT._dot(GT._sub(nb, na), GT._sub(b, a)) < 0:                    # keep the old orientation so a consumer's "start" and "end" do not swap
            na, nb = nb, na
        ref["a"], ref["b"] = na, nb
        _event(project, ref, "moved")
        changes.append({"ref": rid, "state": "resolved", "moved": True})


def _follow_vertex(project: Any, reg: dict[str, Any], top: Topology, rid: str, ref: dict[str, Any], face_index: Mapping[str, int], changes: list, diagnostics: list, oid: str) -> None:
    if ref["state"] != "resolved":
        return
    idx = [_index_of(face_index, reg, f, top) for f in ref["faces"]]
    if None in idx:
        bad = [f for f, i in zip(ref["faces"], idx) if i is None]
        _fail_dependent(project, ref, rid, "unresolved", f"it stands on face reference {', '.join(bad)}, which is {', '.join(reg['refs'][b]['state'] for b in bad)}", changes, diagnostics, oid)
        return
    try:
        pt = GT.three_plane_point([(top.faces[i].normal, top.faces[i].offset) for i in idx])
    except TopologyError as exc:
        _fail_dependent(project, ref, rid, "deleted", str(exc), changes, diagnostics, oid)
        return
    if not any(GT._norm(GT._sub(c, pt)) <= TOL.lin * 10 for c in top.corners):
        _fail_dependent(project, ref, rid, "deleted", "the three faces no longer meet at a corner", changes, diagnostics, oid)
        return
    new = [round(c, 9) for c in pt]
    if GT._norm(GT._sub(new, ref["point"])) > 1e-9:
        ref["point"] = new
        _event(project, ref, "moved")
        changes.append({"ref": rid, "state": "resolved", "moved": True})


def _fail_dependent(project: Any, ref: dict[str, Any], rid: str, state: str, reason: str, changes: list, diagnostics: list, oid: str) -> None:
    ref["state"], ref["reason"] = state, reason
    _event(project, ref, state, reason=reason)
    changes.append({"ref": rid, "state": state, "reason": reason})
    diagnostics.append(diag(f"reference.{state}", "warning", f"{ref['kind']} reference {rid}: {reason}", element=oid, ref=rid))


# ----------------------------------------------------------------------------------------------------------------------- selection (what a viewer asks)
def pick(project: Any, p: Mapping[str, Any]) -> dict[str, Any]:
    """What lies under a world-space ray: the nearest hit face, and the vertex or edge within ``tolerance`` metres of the hit point (a vertex wins over an edge, an edge over the
    face). Elements are tested in turn; ``id`` limits it to one. The answer carries the persistent reference id when the thing is already bound, so the viewer highlights the
    same identity the model uses; it never invents a viewer-only identity. A hit on a back face is reported as such."""
    origin = _point(p.get("origin"))
    direction = GT._unit(_point(p.get("direction")))
    tol = float(p.get("tolerance", PICK_TOLERANCE))
    if not (1e-9 <= tol <= 10.0):
        raise BadRequest("tolerance must be between 1e-9 and 10 metres")
    ids = [text(p["id"], "id", 80)] if p.get("id") else list(E.element_ids(project))
    best: tuple[float, str] | None = None
    for oid in ids:
        if not E.alive(project, oid):
            continue
        try:
            vertices, faces = world_mesh(project, oid)
        except Exception:                                                  # noqa: BLE001 - an element without geometry simply cannot be hit
            continue
        for f in faces:
            t = GT.ray_triangle(origin, direction, [vertices[i] for i in f])
            if t is not None and (best is None or t < best[0]):
                best = (t, oid)
    if best is None:
        return {"hit": None}
    dist, oid = best
    wp = tuple(origin[i] + direction[i] * dist for i in range(3))
    t = xf(project, oid)
    lp = _local_point(t, wp)
    tol_l = tol / _local_scale(t)
    top, _ = topology_of(project, oid)
    reg = registry(project, oid)
    out: dict[str, Any] = {"hit": {"element": oid, "distance": dist, "point": [round(c, 9) for c in wp]}}

    def w_desc(face_index: int) -> dict[str, Any]:
        return describe(to_world_snap(t, top.faces[face_index].snap()))

    corner = min(((GT._norm(GT._sub(c, lp)), c) for c in top.corners), key=lambda x: x[0], default=None)
    if corner and corner[0] <= tol_l:
        out["vertex"] = {"point": [round(c, 9) for c in _w_point(t, corner[1])], "faces": [w_desc(i) for i in _corner_faces(top, corner[1])], "ref": _find_bound(reg, "vertex", corner[1])}
    edge = min(((GT.point_segment_distance(lp, e.a, e.b), k) for k, e in enumerate(top.edges)), key=lambda x: (x[0], x[1]), default=None)
    if edge and edge[0] <= tol_l:
        e = top.edges[edge[1]]
        out["edge"] = {"a": [round(c, 9) for c in _w_point(t, e.a)], "b": [round(c, 9) for c in _w_point(t, e.b)], "faces": [w_desc(i) for i in e.faces], "ref": _find_bound(reg, "edge", e)}
    on_face = [i for i in top.face_at(lp, GT.Tol(lin=max(TOL.lin, tol_l * 1e-3)))]
    if on_face:
        i = min(on_face, key=lambda k: abs(GT._dot(top.faces[k].normal, lp) - top.faces[k].offset))
        snap = top.faces[i].snap()
        wsnap = to_world_snap(t, snap)
        out["face"] = {**describe(wsnap), "ref": _existing_face_ref(reg, snap), "back_face": GT._dot(wsnap.normal, direction) > 0}
    out["selected"] = "vertex" if "vertex" in out else "edge" if "edge" in out else "face" if "face" in out else None
    return out


def _find_bound(reg: Mapping[str, Any], kind: str, thing: Any) -> str | None:
    for rid, ref in reg["refs"].items():
        if ref["kind"] != kind or ref["state"] != "resolved":
            continue
        if kind == "vertex" and GT._norm(GT._sub(ref["point"], thing)) <= TOL.lin * 10:
            return rid
        if kind == "edge" and GT._norm(GT._sub(ref["a"], thing.a)) <= TOL.lin * 10 and GT._norm(GT._sub(ref["b"], thing.b)) <= TOL.lin * 10:
            return rid
    return None


def faces_listing(project: Any, oid: str) -> dict[str, Any]:
    """Every face of the element as the viewer should show it (world coordinates), each with its reference id when bound. Row order is for display within this answer only."""
    top, fp = topology_of(project, oid)
    reg = registry(project, oid)
    t = xf(project, oid)
    rows = []
    for f in top.faces:
        snap = f.snap()
        rows.append({**describe(to_world_snap(t, snap)), "ref": _existing_face_ref(reg, snap)})
    return {"element": oid, "fingerprint": fp, "faces": rows, "edges": len(top.edges), "corners": len(top.corners),
            "diagnostics": ([diag("topology.degenerate", "warning", f"{top.degenerate_triangles} degenerate triangle(s) were ignored")] if top.degenerate_triangles else [])
            + ([diag("topology.open", "warning", f"{top.open_edges} open edge(s): the element is not a closed solid")] if top.open_edges else [])}


def check(project: Any, oid: str | None = None) -> list[dict[str, Any]]:
    """Findings about references, in the shape of ``Project.check()``: any reference that is not resolved is reported with its reason (warnings: the model is valid, but
    whatever depends on that reference needs a person's decision)."""
    out = []
    for o in ([oid] if oid else tracked_ids(project)):
        if not E.alive(project, o):
            continue
        for row in list_refs(project, o):
            if row["state"] != "resolved":
                out.append({"severity": "warning", "category": "reference", "element": o, "ref": row["id"], "message": f"Geometry reference {row['id']} ({row['kind']}) is {row['state']}: {row.get('reason') or ''}".rstrip(": ")})
    return out
