"""Sub-object editing of polygon meshes, selection helpers, and object-level organisation (group, reparent, linked copy, mirror, combine).

Every edit here works on an *editable mesh* body (``base.kind == "mesh"``). A parametric body is turned into one explicitly with ``convert_to_mesh``, which bakes
its current result and drops its modifier stack - the one place history is given up, and it is a normal undoable step. Mesh edits keep vertex and face ids
stable where the operation allows, so references and selections survive; operations that cannot keep an id say which ids they removed.
"""
from __future__ import annotations

import math
from copy import deepcopy
from typing import Any, Sequence

from . import bevel as BV
from . import construct as C
from . import geom as G
from . import surface as SF
from . import xform as X
from .errors import ModellerError, ModellerNotFound
from .geom import PolyMesh
from .model import Model, finite
from .ops import _req, _vec
from .session import Session, op

CURVES = ("smooth", "linear", "sharp", "constant")


# ------------------------------------------------------------------------------------------------------------------ plumbing
def editable(m: Model, bid: str) -> tuple[dict, PolyMesh]:
    b = m.body(bid)
    if b["base"]["kind"] != "mesh":
        raise ModellerError("body %s is a parametric %s, not an editable mesh: use Convert to mesh first (this keeps the shape but ends its parametric history)" % (bid, b["base"]["kind"]),
                            details={"body": bid, "needs": "convert_to_mesh"})
    if b["stack"]:
        raise ModellerError("body %s has modifiers on top of its mesh: edits apply to the base mesh below them; apply or remove the stack first (Convert to mesh bakes it)" % bid,
                            details={"body": bid, "needs": "convert_to_mesh"})
    return b, PolyMesh.from_dict(b["base"]["mesh"])


def store(b: dict, mesh: PolyMesh) -> None:
    if not mesh.f:
        raise ModellerError("this edit would leave the mesh without any faces")
    b["base"] = {"kind": "mesh", "mesh": mesh.prune().to_dict()}


def _need(mesh: PolyMesh, ids: Any, what: str, table: dict) -> list[str]:
    if not isinstance(ids, (list, tuple)) or not ids:
        raise ModellerError("choose at least one %s" % what)
    out = []
    for i in ids:
        if i not in table:
            raise ModellerError("%s %s does not exist" % (what, i), details={what: i})
        out.append(i)
    return list(dict.fromkeys(out))


def _fresh(table: dict, base: str) -> str:
    n = base
    while n in table:
        n += "'"
    return n


def link_users(m: Model, bids: Sequence[str]) -> list[str]:
    gone = set(bids)
    return [k for k, b in m.d["bodies"].items() if b["base"]["kind"] == "link" and b["base"].get("source") in gone and k not in gone]


# ------------------------------------------------------------------------------------------------------------------ convert
@op("convert_to_mesh", "Convert to mesh")
def convert_to_mesh(m: Model, a: dict, S: Session):
    bid = _req(a, "body")
    b = m.body(bid)
    if b["base"]["kind"] == "mesh" and not b["stack"]:
        raise ModellerError("body %s is already an editable mesh" % bid)
    res = S.state.bodies.get(bid)
    if res is None or res.mesh is None or not res.mesh.f:
        raise ModellerError("body %s has no geometry to convert" % bid)
    for mid in list(b["stack"]):
        m.remove_modifier(mid)
    b["base"] = {"kind": "mesh", "mesh": res.mesh.clone().to_dict()}
    return {"body": bid, "faces": len(res.mesh.f), "vertices": len(res.mesh.v)}


# ------------------------------------------------------------------------------------------------------------------ vertices
def soft_weights(mesh: PolyMesh, selected: Sequence[str], radius: float, curve: str = "smooth") -> dict[str, float]:
    """1 for the selected vertices, falling to 0 at ``radius`` (straight-line distance) for the rest."""
    if curve not in CURVES:
        raise ModellerError("unknown falloff %r (use %s)" % (curve, ", ".join(CURVES)))
    w = {v: 1.0 for v in selected}
    if radius <= 0:
        return w
    pts = [mesh.v[v] for v in selected]
    for vid, p in mesh.v.items():
        if vid in w:
            continue
        d = min(G.length(G.sub(p, q)) for q in pts)
        if d >= radius:
            continue
        t = d / radius
        f = {"smooth": 1 - (3 * t * t - 2 * t ** 3), "linear": 1 - t, "sharp": (1 - t) ** 2, "constant": 1.0}[curve]
        if f > 1e-9:
            w[vid] = f
    return w


@op("move_vertices", "Move vertices")
def move_vertices(m: Model, a: dict, S: Session):
    b, mesh = editable(m, _req(a, "body"))
    ids = _need(mesh, a.get("vertices"), "vertex", mesh.v)
    if "delta" in a and a["delta"] is not None:
        delta = _vec(a, "delta")
    elif "to" in a and a["to"] is not None:
        if len(ids) != 1:
            raise ModellerError("'to' places one vertex; use 'delta' to move several")
        to = _vec(a, "to")
        delta = [to[i] - mesh.v[ids[0]][i] for i in range(3)]
    else:
        raise ModellerError("give a 'delta' [x, y, z] or, for one vertex, a position 'to'")
    radius = finite(a.get("falloff", 0.0), "falloff")
    w = soft_weights(mesh, ids, radius, a.get("curve", "smooth"))
    for vid, k in w.items():
        p = mesh.v[vid]
        mesh.v[vid] = (p[0] + delta[0] * k, p[1] + delta[1] * k, p[2] + delta[2] * k)
    store(b, mesh)
    return {"moved": len(w), "soft": len(w) - len(ids)}


@op("merge_vertices", "Merge vertices")
def merge_vertices(m: Model, a: dict, S: Session):
    b, mesh = editable(m, _req(a, "body"))
    ids = _need(mesh, a.get("vertices"), "vertex", mesh.v)
    if len(ids) < 2:
        raise ModellerError("choose at least two vertices to merge")
    at = a.get("at", "center")
    if at == "center":
        pos = tuple(sum(mesh.v[v][i] for v in ids) / len(ids) for i in range(3))
    elif at == "first":
        pos = mesh.v[ids[0]]
    else:
        pos = tuple(_vec(a, "at"))
    keep = ids[0]
    rep = {v: (keep if v in ids else v) for v in mesh.v}
    out = PolyMesh()
    for vid, p in mesh.v.items():
        if rep[vid] == vid:
            out.vertex(vid, pos if vid == keep else p)
    removed = []
    for fid, loop in mesh.f.items():
        l = SF._dedupe_loop([rep[v] for v in loop])
        hs = [SF._dedupe_loop([rep[v] for v in h]) for h in mesh.h.get(fid, [])]
        hs = [h for h in hs if len(h) >= 3]
        if len(l) < 3:
            removed.append(fid)
            continue
        out.face(fid, l, hs or None)
    store(b, out)
    return {"vertex": keep, "removed_faces": removed}


@op("split_vertices", "Split vertices")
def split_vertices(m: Model, a: dict, S: Session):
    """Give every face around a vertex its own copy, opening the surface there."""
    b, mesh = editable(m, _req(a, "body"))
    ids = _need(mesh, a.get("vertices"), "vertex", mesh.v)
    out = mesh.clone()
    made: dict[str, list[str]] = {}
    for vid in ids:
        users = [f for f, loop in mesh.f.items() if vid in loop or any(vid in h for h in mesh.h.get(f, []))]
        for k, fid in enumerate(users[1:], 1):
            nid = _fresh(out.v, "%s~s%d" % (vid, k))
            out.vertex(nid, mesh.v[vid])
            out.f[fid] = [nid if x == vid else x for x in out.f[fid]]
            if fid in out.h:
                out.h[fid] = [[nid if x == vid else x for x in h] for h in out.h[fid]]
            made.setdefault(vid, []).append(nid)
    store(b, out)
    return {"created": made}


# --------------------------------------------------------------------------------------------------------------------- edges
def _edge(mesh: PolyMesh, e: str) -> tuple[str, str]:
    if e not in mesh.edges():
        raise ModellerError("edge %s does not exist" % e, details={"edge": e})
    a, b = e.split("|")
    return a, b


@op("split_edge", "Split edge")
def split_edge(m: Model, a: dict, S: Session):
    """Insert one or more vertices along an edge (evenly, or one at fraction ``t``) in every face that uses it."""
    b, mesh = editable(m, _req(a, "body"))
    e = _req(a, "edge")
    v0, v1 = _edge(mesh, e)
    count = int(a.get("count", 1))
    if not 1 <= count <= 64:
        raise ModellerError("split between 1 and 64 times")
    ts = [finite(a["t"], "t")] if a.get("t") is not None else [(i + 1) / (count + 1) for i in range(count)]
    if any(not 0.0 < t < 1.0 for t in ts):
        raise ModellerError("the split position must be strictly between the ends (0 < t < 1)")
    out = mesh.clone()
    ids = []
    for k, t in enumerate(sorted(ts)):
        nid = _fresh(out.v, "%s~e%d" % (e.replace("|", "~"), k))
        p0, p1 = mesh.v[v0], mesh.v[v1]
        out.vertex(nid, tuple(p0[i] + (p1[i] - p0[i]) * t for i in range(3)))
        ids.append(nid)

    def rebuild(loop: list[str]) -> list[str]:
        res: list[str] = []
        for i, x in enumerate(loop):
            y = loop[(i + 1) % len(loop)]
            res.append(x)
            if {x, y} == {v0, v1}:
                res.extend(ids if x == v0 else ids[::-1])
        return res
    for fid in list(out.f):
        out.f[fid] = rebuild(out.f[fid])
        if fid in out.h:
            out.h[fid] = [rebuild(h) for h in out.h[fid]]
    store(b, out)
    return {"vertices": ids}


@op("extrude_edges", "Extrude edges")
def extrude_edges(m: Model, a: dict, S: Session):
    """Pull new faces out of open (boundary) edges. Edges inside a closed surface cannot be extruded without making an invalid surface; extrude faces for those."""
    b, mesh = editable(m, _req(a, "body"))
    edges = _need(mesh, a.get("edges"), "edge", mesh.edges())
    dist = finite(a.get("distance", 0.0), "distance")
    if abs(dist) < 1e-12:
        raise ModellerError("an extrusion distance cannot be zero")
    use, dir_edges = mesh.edges(), mesh.directed_edges()
    out = mesh.clone()
    copy: dict[str, str] = {}
    direction = _vec(a, "direction")
    made = []
    for e in edges:
        if len(use[e]) != 1:
            raise ModellerError("edge %s joins %d faces; only open edges can be extruded" % (e, len(use[e])), details={"edge": e})
        v0, v1 = e.split("|")
        fid = use[e][0]
        d = G.unit(direction) if direction is not None else G.unit(mesh.face_normal(fid))
        if G.length(d) < 1e-12:
            raise ModellerError("edge %s has no direction to extrude along" % e)
        for v in (v0, v1):
            if v not in copy:
                nid = _fresh(out.v, v + "~x")
                p = mesh.v[v]
                out.vertex(nid, (p[0] + d[0] * dist, p[1] + d[1] * dist, p[2] + d[2] * dist))
                copy[v] = nid
        loop = mesh.f[fid]
        i = loop.index(v0)
        fwd = loop[(i + 1) % len(loop)] == v1                    # v0 -> v1 runs along the face's own winding
        s, t = (v0, v1) if fwd else (v1, v0)
        quad = [t, s, copy[s], copy[t]]                          # the new wall traverses the shared edge the other way, so the surface stays consistently oriented
        qid = _fresh(out.f, "%s~x" % e.replace("|", "~"))
        out.face(qid, quad)
        made.append(qid)
    store(b, out)
    return {"faces": made, "vertices": sorted(copy.values())}


@op("slide_edge", "Slide edge")
def slide_edge(m: Model, a: dict, S: Session):
    """Slide an edge along the edges of the quad ``face`` that meet it, by ``amount`` (0 to 1 of the way across that face)."""
    b, mesh = editable(m, _req(a, "body"))
    e = _req(a, "edge")
    v0, v1 = _edge(mesh, e)
    fid = _req(a, "face")
    if fid not in mesh.f or e not in mesh.edges() or fid not in mesh.edges()[e]:
        raise ModellerError("face %s does not use edge %s" % (fid, e))
    loop = mesh.f[fid]
    if len(loop) != 4 or mesh.h.get(fid):
        raise ModellerError("sliding needs a four-sided face; face %s has %d sides" % (fid, len(loop)))
    amount = finite(a.get("amount", 0.5), "amount")
    if not 0.0 < amount < 1.0:
        raise ModellerError("the slide amount must be between 0 and 1 (exclusive)")
    moved = {}
    for v, other in ((v0, v1), (v1, v0)):
        i = loop.index(v)
        nb = [loop[(i - 1) % 4], loop[(i + 1) % 4]]
        far = nb[0] if nb[1] == other else nb[1]
        p, q = mesh.v[v], mesh.v[far]
        moved[v] = tuple(p[k] + (q[k] - p[k]) * amount for k in range(3))
    for v, p in moved.items():
        mesh.v[v] = p
    store(b, mesh)
    return {"moved": sorted(moved)}


# --------------------------------------------------------------------------------------------------------------------- faces
def _face_ids(mesh: PolyMesh, a: dict, key: str = "faces") -> list[str]:
    return _need(mesh, a.get(key), "face", mesh.f)


@op("extrude_faces", "Extrude faces")
def extrude_faces(m: Model, a: dict, S: Session):
    b, mesh = editable(m, _req(a, "body"))
    out, info = C.extrude(mesh, _face_ids(mesh, a), finite(a.get("distance", 0.0), "distance"), _vec(a, "direction"), cap=bool(a.get("cap", True)),
                          scale_top=finite(a.get("scale_top", 1.0), "scale_top"))
    store(b, out)
    return {"faces": info["faces"]}


@op("inset_faces", "Inset faces")
def inset_faces(m: Model, a: dict, S: Session):
    b, mesh = editable(m, _req(a, "body"))
    out, info = SF.inset(mesh, _face_ids(mesh, a), finite(_req(a, "distance"), "distance"))
    store(b, out)
    return {"faces": info.get("faces", {})}


@op("bevel_edges", "Bevel edges")
def bevel_edges(m: Model, a: dict, S: Session):
    """Chamfer, bevel or fillet the chosen edges of an editable mesh (see ``bevel``). Edges: the listed ``edges`` (ids ``a|b``), else the edges of the listed ``faces``, else
    every edge sharper than ``angle`` degrees."""
    b, mesh = editable(m, _req(a, "body"))
    mode = a.get("mode", "chamfer")
    default_segments = {"chamfer": 1, "bevel": 4, "fillet": 6}.get(mode, 1)
    out, rep = BV.bevel(mesh, mode=mode, size=finite(_req(a, "size"), "size"), segments=int(finite(a.get("segments", default_segments), "segments")), edges=a.get("edges"), faces=a.get("faces"),
                        angle=finite(a.get("angle", 1.0), "angle"), profile=a.get("profile", "round"))
    store(b, out)
    return {"beveled": rep["beveled"], "created": len(rep["created"]), "patches": rep["patches"], "skipped": rep["skipped"], "blended_corners": rep["blended_corners"],
            "faces": rep["faces"], "note": rep["unresolved"]}


@op("delete_faces", "Delete faces")
def delete_faces(m: Model, a: dict, S: Session):
    b, mesh = editable(m, _req(a, "body"))
    ids = _face_ids(mesh, a)
    if len(ids) >= len(mesh.f):
        raise ModellerError("that would delete every face: delete the body instead")
    out = mesh.clone()
    for f in ids:
        del out.f[f]
        out.h.pop(f, None)
    store(b, out)
    return {"deleted": ids}


@op("flip_faces", "Flip faces")
def flip_faces(m: Model, a: dict, S: Session):
    b, mesh = editable(m, _req(a, "body"))
    ids = _face_ids(mesh, a) if a.get("faces") else list(mesh.f)
    out = mesh.clone()
    for f in ids:
        out.f[f] = out.f[f][::-1]
        if f in out.h:
            out.h[f] = [h[::-1] for h in out.h[f]]
    store(b, out)
    return {"flipped": len(ids)}


@op("detach_faces", "Detach faces")
def detach_faces(m: Model, a: dict, S: Session):
    """Separate the chosen faces from their neighbours: shared corners are duplicated, so they become their own piece."""
    b, mesh = editable(m, _req(a, "body"))
    ids = set(_face_ids(mesh, a))
    outside = {v for f, loop in mesh.f.items() if f not in ids for v in loop}
    out = mesh.clone()
    copies: dict[str, str] = {}
    for vid in sorted({v for f in ids for v in mesh.f[f]} & outside):
        copies[vid] = _fresh(out.v, vid + "~d")
        out.vertex(copies[vid], mesh.v[vid])
    for f in ids:
        out.f[f] = [copies.get(v, v) for v in out.f[f]]
        if f in out.h:
            out.h[f] = [[copies.get(v, v) for v in h] for h in out.h[f]]
    store(b, out)
    return {"duplicated": copies}


@op("subdivide_faces", "Subdivide faces")
def subdivide_faces(m: Model, a: dict, S: Session):
    """``mode`` "quad": split each chosen face at its edge midpoints and centre (neighbouring faces gain the shared midpoints so nothing cracks).
    "fan": join each corner to a new centre vertex."""
    b, mesh = editable(m, _req(a, "body"))
    ids = _face_ids(mesh, a)
    if any(mesh.h.get(f) for f in ids):
        raise ModellerError("faces with holes cannot be subdivided: triangulate or inset them first")
    mode = a.get("mode", "quad")
    if mode not in ("quad", "fan"):
        raise ModellerError("mode is 'quad' or 'fan'")
    out = PolyMesh()
    for v, p in mesh.v.items():
        out.vertex(v, p)
    mid: dict[str, str] = {}

    def midpoint(x: str, y: str) -> str:
        e = G.edge_id(x, y)
        if e not in mid:
            nid = _fresh(out.v, "m:%s~%s" % tuple(sorted((x, y))))
            out.vertex(nid, tuple((mesh.v[x][i] + mesh.v[y][i]) / 2 for i in range(3)))
            mid[e] = nid
        return mid[e]
    chosen = set(ids)
    created: dict[str, list[str]] = {}
    for fid, loop in mesh.f.items():
        if fid not in chosen:
            if mode == "quad":                                     # neighbours of a split edge get its midpoint
                res = []
                for i, x in enumerate(loop):
                    y = loop[(i + 1) % len(loop)]
                    res.append(x)
                    if any(G.edge_id(x, y) == G.edge_id(p, q) for f2 in chosen for p, q in zip(mesh.f[f2], mesh.f[f2][1:] + mesh.f[f2][:1])):
                        res.append(midpoint(x, y))
                out.face(fid, res, mesh.h.get(fid) or None)
            else:
                out.face(fid, loop, mesh.h.get(fid) or None)
            continue
        c = _fresh(out.v, "c:" + fid)
        out.vertex(c, mesh.face_center(fid))
        n = len(loop)
        kids = []
        for i in range(n):
            x, y, z = loop[i], loop[(i + 1) % n], loop[(i - 1) % n]
            if mode == "fan":
                kids.append(out.face("%s~%d" % (fid, i), [x, y, c]))
            else:
                kids.append(out.face("%s~%d" % (fid, i), [x, midpoint(x, y), c, midpoint(z, x)]))
        created[fid] = kids
    store(b, out)
    return {"faces": created}


@op("bridge_loops", "Bridge boundaries")
def bridge_loops(m: Model, a: dict, S: Session):
    b, mesh = editable(m, _req(a, "body"))
    out, info = SF.bridge(mesh, _need(mesh, a.get("first"), "vertex", mesh.v), _need(mesh, a.get("second"), "vertex", mesh.v), int(a.get("twist", 0)))
    store(b, out)
    return info


@op("cap_loop", "Cap boundary")
def cap_loop(m: Model, a: dict, S: Session):
    b, mesh = editable(m, _req(a, "body"))
    out, info = SF.cap(mesh, _need(mesh, a.get("loop"), "vertex", mesh.v), a.get("face"))
    store(b, out)
    return info


# ---------------------------------------------------------------------------------------------------------------- selection
def edge_loop(mesh: PolyMesh, e: str) -> list[str]:
    """The edge loop through ``e``: at each valence-four vertex continue straight across; stop at any other vertex or when it closes."""
    use = mesh.edges()
    if e not in use:
        raise ModellerError("edge %s does not exist" % e)
    at: dict[str, list[str]] = {}
    for k in use:
        for v in k.split("|"):
            at.setdefault(v, []).append(k)

    def step(cur: str, v: str) -> str | None:
        around = at[v]
        if len(around) != 4:
            return None
        cf = set(use[cur])
        far = [k for k in around if k != cur and not (set(use[k]) & cf)]
        return far[0] if len(far) == 1 else None
    ends = e.split("|")
    seen = {e}
    forward: list[str] = []
    backward: list[str] = []
    for v0, acc in ((ends[1], forward), (ends[0], backward)):
        cur, v = e, v0
        while True:
            nxt = step(cur, v)
            if nxt is None or nxt in seen:
                break
            acc.append(nxt)
            seen.add(nxt)
            x, y = nxt.split("|")
            v, cur = (y if x == v else x), nxt
    return backward[::-1] + [e] + forward


def edge_ring(mesh: PolyMesh, e: str) -> list[str]:
    """The edge ring through ``e``: parallel edges across consecutive quads."""
    use = mesh.edges()
    if e not in use:
        raise ModellerError("edge %s does not exist" % e)
    out = [e]
    for start in list(use[e]):
        cur, f = e, start
        while True:
            loop = mesh.f[f]
            if len(loop) != 4 or mesh.h.get(f):
                break
            es = [G.edge_id(loop[i], loop[(i + 1) % 4]) for i in range(4)]
            if cur not in es:
                break
            opp = es[(es.index(cur) + 2) % 4]
            if opp in out:
                break
            out.append(opp)
            nxt = [x for x in use[opp] if x != f]
            if len(nxt) != 1:
                break
            cur, f = opp, nxt[0]
    return out


@op("select", "Select", mutates=False)
def select(m: Model, a: dict, S: Session):
    """Selection helpers on a body's *evaluated* mesh (so they work on any body): ``mode`` one of loop, ring, boundary, grow, normal, box, soft."""
    bid = _req(a, "body")
    res = S.state.bodies.get(bid)
    if res is None:
        raise ModellerNotFound("there is no body %s" % bid)
    mesh = res.mesh
    mode = _req(a, "mode")
    if mode == "loop":
        return {"edges": edge_loop(mesh, _req(a, "edge"))}
    if mode == "ring":
        return {"edges": edge_ring(mesh, _req(a, "edge"))}
    if mode == "boundary":
        return {"loops": SF.boundary_loops(mesh)}
    if mode == "grow":
        chosen = set(_need(mesh, a.get("faces"), "face", mesh.f))
        verts = {v for f in chosen for v in mesh.f[f]}
        return {"faces": sorted(f for f, l in mesh.f.items() if f not in chosen and verts & set(l))}
    if mode == "normal":
        d = G.unit(_vec(a, "direction"))
        tol = math.cos(math.radians(finite(a.get("angle", 15.0), "angle")))
        return {"faces": [f for f in mesh.f if G.dot(mesh.face_normal(f), d) >= tol]}
    if mode == "box":
        lo, hi = _vec(a, "min"), _vec(a, "max")
        inside = lambda p: all(lo[i] - 1e-9 <= p[i] <= hi[i] + 1e-9 for i in range(3))
        return {"vertices": [v for v, p in mesh.v.items() if inside(p)],
                "faces": [f for f in mesh.f if all(inside(mesh.v[v]) for v in mesh.f[f])]}
    if mode == "soft":
        ids = _need(mesh, a.get("vertices"), "vertex", mesh.v)
        return {"weights": soft_weights(mesh, ids, finite(_req(a, "radius"), "radius"), a.get("curve", "smooth"))}
    raise ModellerError("unknown selection mode %r" % mode, details={"known": ["loop", "ring", "boundary", "grow", "normal", "box", "soft"]})


# ---------------------------------------------------------------------------------------------------------- bodies and objects
@op("combine_bodies", "Combine bodies")
def combine_bodies(m: Model, a: dict, S: Session):
    """Merge the evaluated geometry of several bodies into one editable mesh body on the first body's object."""
    bids = a.get("bodies")
    if not isinstance(bids, list) or len(bids) < 2:
        raise ModellerError("choose at least two bodies to combine")
    for bid in bids:
        m.body(bid)
    users = link_users(m, bids)
    if users:
        raise ModellerError("body %s has linked copies; unlink them before combining it away" % ", ".join(users), details={"linked": users})
    target = m.body(bids[0])["object"]
    objs = m.d["objects"]
    inv = X.invert_affine(X.world(objs, target))
    out = PolyMesh()
    for bid in bids:
        res = S.state.bodies.get(bid)
        if res is None or not res.mesh.f:
            raise ModellerError("body %s has no geometry to combine" % bid)
        mat = X.matmul(inv, X.world(objs, m.body(bid)["object"]))
        mesh = res.mesh.transformed(lambda p: X.apply(mat, p))
        if X.det3(mat) < 0:
            mesh.flip()
        for v, p in mesh.v.items():
            out.vertex("%s.%s" % (bid, v), p)
        for f, loop in mesh.f.items():
            out.face("%s.%s" % (bid, f), ["%s.%s" % (bid, v) for v in loop], [["%s.%s" % (bid, v) for v in h] for h in mesh.h.get(f, [])] or None)
    first = bids[0]
    for bid in bids[1:]:
        m.remove_body(bid)
    for mid in list(m.d["bodies"][first]["stack"]):
        m.remove_modifier(mid)
    m.d["bodies"][first]["base"] = {"kind": "mesh", "mesh": out.to_dict()}
    m.d["bodies"][first]["name"] = a.get("name") or "Combined"
    return {"body": first, "removed": bids[1:]}


def _set_world(m: Model, oid: str, parent: str | None) -> None:
    """Reparent keeping the object where it is in the world."""
    objs = m.d["objects"]
    world = X.world(objs, oid)
    objs[oid]["parent"] = parent
    local = X.matmul(X.invert_affine(X.world(objs, parent)), world) if parent else world
    pos, rot, scale, ok = X.decompose(X.flat(local))
    if not ok:
        raise ModellerError("moving %s there would shear it (its rotation and the new parent's scale do not combine into a plain transform)" % objs[oid]["name"],
                            details={"object": oid})
    objs[oid]["transform"] = {"pos": pos, "rot": rot, "scale": scale}


@op("reparent_object", "Move into group")
def reparent_object(m: Model, a: dict, S: Session):
    oid, parent = _req(a, "object"), a.get("parent")
    m.object(oid)
    if parent is not None:
        m.object(parent)
        if parent == oid or parent in m.descendants(oid):
            raise ModellerError("an object cannot be placed inside itself")
    _set_world(m, oid, parent)
    return {"object": oid, "parent": parent}


@op("group_objects", "Group objects")
def group_objects(m: Model, a: dict, S: Session):
    ids = a.get("objects")
    if not isinstance(ids, list) or not ids:
        raise ModellerError("choose the objects to group")
    for i in ids:
        m.object(i)
    parent = m.object(ids[0])["parent"]
    if any(m.object(i)["parent"] != parent for i in ids):
        raise ModellerError("the objects to group must share the same parent")
    g = m.add_object(str(a.get("name") or "Group"), parent=parent, category="group")
    for i in ids:
        _set_world(m, i, g)
    return {"group": g}


@op("ungroup_object", "Ungroup")
def ungroup_object(m: Model, a: dict, S: Session):
    gid = _req(a, "object")
    g = m.object(gid)
    if g["bodies"]:
        raise ModellerError("%s has geometry of its own; only an empty group can be dissolved" % g["name"])
    kids = [k for k, o in m.d["objects"].items() if o["parent"] == gid]
    for k in kids:
        _set_world(m, k, g["parent"])
    m.remove_object(gid)
    return {"released": kids}


@op("link_object", "Linked copy")
def link_object(m: Model, a: dict, S: Session):
    """A copy whose geometry follows the source: edit the source (its parameters, modifiers, mesh) and every linked copy changes with it. The copy has its own
    position, rotation, scale and may add modifiers of its own on top."""
    src = m.object(_req(a, "object"))
    if not src["bodies"]:
        raise ModellerError("%s has no geometry to link" % src["name"])
    t = deepcopy(src["transform"])
    if a.get("offset") is not None:
        d = _vec(a, "offset")
        t["pos"] = [t["pos"][i] + d[i] for i in range(3)]
    new = m.add_object(str(a.get("name") or src["name"] + " (linked)"), parent=src["parent"], transform=t, category=src["category"])
    m.d["objects"][new]["material"] = src["material"]
    made = {}
    for bid in src["bodies"]:
        made[bid] = m.add_body(new, {"kind": "link", "source": bid}, name=m.d["bodies"][bid]["name"])
    return {"object": new, "bodies": made}


@op("unlink_object", "Make unique")
def unlink_object(m: Model, a: dict, S: Session):
    """Turn a linked copy into an independent editable mesh."""
    o = m.object(_req(a, "object"))
    done = []
    for bid in o["bodies"]:
        b = m.d["bodies"][bid]
        if b["base"]["kind"] == "link":
            res = S.state.bodies.get(bid)
            if res is None or not res.mesh.f:
                raise ModellerError("the linked copy %s has no geometry to keep" % bid)
            for mid in list(b["stack"]):
                m.remove_modifier(mid)
            b["base"] = {"kind": "mesh", "mesh": res.mesh.clone().to_dict()}
            done.append(bid)
    if not done:
        raise ModellerError("%s is not a linked copy" % o["name"])
    return {"made_unique": done}


@op("mirror_object", "Mirror object")
def mirror_object(m: Model, a: dict, S: Session):
    """A mirrored copy of an object (and everything inside it) across a plane perpendicular to ``axis`` at ``offset`` in the parent's space. Needs un-rotated
    objects so the mirror is exact; a rotated object is reported by name rather than approximated."""
    src = m.object(_req(a, "object"))
    axis = {"x": 0, "y": 1, "z": 2}.get(a.get("axis", "x"))
    if axis is None:
        raise ModellerError("axis is x, y or z")
    offset = finite(a.get("offset", 0.0), "offset")
    branch = [src["id"]] + m.descendants(src["id"])
    for oid in branch:
        o = m.d["objects"][oid]
        if any(abs(x) > 1e-9 for x in o["transform"]["rot"]):
            raise ModellerError("%s is rotated; mirroring it exactly needs it un-rotated first" % o["name"], details={"object": oid})
        if any(s <= 0 for s in o["transform"]["scale"]):
            raise ModellerError("%s already has a negative scale" % o["name"], details={"object": oid})
    mapping: dict[str, str] = {}

    def clone(oid: str, parent: str | None) -> str:
        o = m.d["objects"][oid]
        t = deepcopy(o["transform"])
        t["pos"][axis] = (2 * offset - t["pos"][axis]) if oid == src["id"] else -t["pos"][axis]
        new = m.add_object(o["name"] + (" (mirrored)" if oid == src["id"] else ""), parent=parent, transform=t, category=o["category"])
        m.d["objects"][new].update({"material": o["material"], "meta": deepcopy(o["meta"]), "visible": o["visible"]})
        mapping[oid] = new
        for bid in o["bodies"]:
            b = m.d["bodies"][bid]
            nb = m.add_body(new, deepcopy(b["base"]), name=b["name"])
            m.d["bodies"][nb]["material"] = b["material"]
            for mid in b["stack"]:
                mod = m.d["modifiers"][mid]
                m.add_modifier(nb, mod["kind"], mod["args"], name=mod["name"])
            m.add_modifier(nb, "mirror", {"axis": "xyz"[axis], "offset": 0.0, "keep_original": False, "weld": False}, name="Mirror")
            mapping[bid] = nb
        for child in [k for k, v in m.d["objects"].items() if v["parent"] == oid and k not in mapping.values()]:
            clone(child, new)
        return new
    new = clone(src["id"], src["parent"])
    return {"object": new, "map": mapping}
