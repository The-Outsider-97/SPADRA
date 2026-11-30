"""Surface and topology operations: subdivision, smoothing, inset, offset, solidify and shell, weld, triangulate, dissolve, bridge, displacement, morph.

Each takes a :class:`geom.PolyMesh` and returns a new one (never modifies its input) plus, where faces are replaced, a ``remap`` (old face id -> new face ids)
so a persistent reference can follow the face or report that it cannot. Subdivision and smoothing produce *approximations of a limit surface*: the validator
reports them as such and never as exact geometry.
"""
from __future__ import annotations

import math
from collections import defaultdict
from typing import Callable, Sequence

from . import geom as G
from .errors import ModellerError
from .geom import PolyMesh, Vec, edge_id

MAX_FACES = 400_000


def _no_holes(mesh: PolyMesh, what: str) -> None:
    if mesh.h:
        raise ModellerError("%s does not support faces with holes yet; triangulate or split them first" % what, details={"faces": sorted(mesh.h)})


def _targets(mesh: PolyMesh, faces: Sequence[str] | None) -> list[str]:
    ids = list(mesh.f) if faces is None else list(faces)
    for f in ids:
        if f not in mesh.f:
            raise ModellerError("face %s does not exist" % f, details={"face": f})
    return ids


# ------------------------------------------------------------------------------------------------------- subdivision
def _epid(a: str, b: str) -> str:
    """The id of the vertex created on an edge (never contains '|', which separates the ends of an edge id)."""
    x, y = (a, b) if a <= b else (b, a)
    return "E:%s~%s" % (x, y)


def subdivide(mesh: PolyMesh, levels: int = 1) -> tuple[PolyMesh, dict]:
    """Catmull-Clark subdivision (open boundaries use the boundary rules). Original vertices keep their ids; new ones are ``F:<face>`` and ``E:<edge>``;
    the face ``f`` becomes ``f/<corner>`` (one quad per corner)."""
    if not 1 <= levels <= 5:
        raise ModellerError("subdivision levels are between 1 and 5")
    _no_holes(mesh, "subdivision")
    cur = mesh
    remap: dict[str, list[str]] = {f: [f] for f in mesh.f}
    for _ in range(levels):
        if sum(len(l) for l in cur.f.values()) > MAX_FACES:
            raise ModellerError("subdivision would exceed %d faces" % MAX_FACES)
        edges = cur.edges()
        fp = {fid: G.mul(tuple(map(sum, zip(*cur.points(loop)))), 1.0 / len(loop)) for fid, loop in cur.f.items()}
        ep: dict[str, Vec] = {}
        for e, fs in edges.items():
            a, b = G.split_edge_id(e)
            mid = G.lerp(cur.v[a], cur.v[b], 0.5)
            ep[e] = mid if len(fs) != 2 else G.mul(G.add(G.add(cur.v[a], cur.v[b]), G.add(fp[fs[0]], fp[fs[1]])), 0.25)
        vf: dict[str, list[str]] = defaultdict(list)
        ve: dict[str, list[str]] = defaultdict(list)
        for fid, loop in cur.f.items():
            for v in loop:
                vf[v].append(fid)
        for e in edges:
            a, b = G.split_edge_id(e)
            ve[a].append(e)
            ve[b].append(e)
        out = PolyMesh()
        for v, p in cur.v.items():
            if v not in vf:
                continue
            bnd = [e for e in ve[v] if len(edges[e]) == 1]
            if len(bnd) == 2:
                others = [G.split_edge_id(e)[0] if G.split_edge_id(e)[1] == v else G.split_edge_id(e)[1] for e in bnd]
                new = G.mul(G.add(G.mul(p, 6.0), G.add(cur.v[others[0]], cur.v[others[1]])), 1.0 / 8.0)
            elif bnd or any(len(edges[e]) > 2 for e in ve[v]):
                new = p
            else:
                n = len(vf[v])
                f_avg = G.mul(tuple(map(sum, zip(*[fp[f] for f in vf[v]]))), 1.0 / n)
                mids = [G.lerp(cur.v[G.split_edge_id(e)[0]], cur.v[G.split_edge_id(e)[1]], 0.5) for e in ve[v]]
                r_avg = G.mul(tuple(map(sum, zip(*mids))), 1.0 / len(mids))
                new = G.mul(G.add(G.add(f_avg, G.mul(r_avg, 2.0)), G.mul(p, n - 3.0)), 1.0 / n)
            out.vertex(v, new)
        for fid, p in fp.items():
            out.vertex("F:" + fid, p)
        for e, p in ep.items():
            out.vertex(_epid(*G.split_edge_id(e)), p)
        nxt: dict[str, list[str]] = {}
        for fid, loop in cur.f.items():
            n = len(loop)
            nxt[fid] = []
            for i, v in enumerate(loop):
                prev_e = _epid(loop[i - 1], v)
                next_e = _epid(v, loop[(i + 1) % n])
                nid = "%s/%s" % (fid, v)
                out.face(nid, [v, next_e, "F:" + fid, prev_e])
                nxt[fid].append(nid)
        remap = {orig: [n for f in fs for n in nxt.get(f, [])] for orig, fs in remap.items()}
        cur = out
    return cur, {"faces": remap}


def smooth(mesh: PolyMesh, iterations: int = 1, factor: float = 0.5, pin_boundary: bool = True) -> PolyMesh:
    """Laplacian smoothing: each vertex moves ``factor`` of the way to the average of its neighbours. Shrinks closed shapes slightly (it is not volume
    preserving)."""
    if not 1 <= iterations <= 200:
        raise ModellerError("smooth iterations are between 1 and 200")
    if not 0.0 < factor <= 1.0:
        raise ModellerError("the smoothing factor is greater than 0 and at most 1")
    edges = mesh.edges()
    nb: dict[str, set[str]] = defaultdict(set)
    boundary: set[str] = set()
    for e, fs in edges.items():
        a, b = G.split_edge_id(e)
        nb[a].add(b)
        nb[b].add(a)
        if len(fs) == 1:
            boundary.update((a, b))
    cur = mesh.clone()
    for _ in range(iterations):
        new = dict(cur.v)
        for v, ns in nb.items():
            if pin_boundary and v in boundary:
                continue
            avg = G.mul(tuple(map(sum, zip(*[cur.v[n] for n in sorted(ns)]))), 1.0 / len(ns))
            new[v] = G.lerp(cur.v[v], avg, factor)
        cur.v = new
    return cur


def inset(mesh: PolyMesh, faces: Sequence[str] | None, distance: float) -> tuple[PolyMesh, dict]:
    """Shrink each chosen face by ``distance`` (mitred corners) and join it to its old outline with a ring of quads ``<face>~i<n>``. The shrunken face keeps
    its id. Refuses a distance large enough to fold the face over."""
    _no_holes(mesh, "inset")
    if distance <= 0 or not math.isfinite(distance):
        raise ModellerError("an inset distance is greater than zero")
    m = mesh.clone()
    remap: dict[str, list[str]] = {}
    for fid in _targets(mesh, faces):
        loop = mesh.f[fid]
        pts = mesh.points(loop)
        n = G.unit(G.newell(pts))
        k = len(loop)
        inward = []
        for i in range(k):
            e = G.unit(G.sub(pts[(i + 1) % k], pts[i]))
            inward.append(G.cross(n, e))
        new = []
        for i in range(k):
            a, b = inward[i - 1], inward[i]
            c = G.dot(a, b)
            if c < -0.999:
                raise ModellerError("face %s has a hairpin corner that cannot be inset" % fid, details={"face": fid})
            new.append(G.add(pts[i], G.mul(G.add(a, b), distance / (1.0 + c))))
        if G.dot(G.newell(new), n) <= 0 or G.length(G.newell(new)) < 0.0 or G.length(G.newell(new)) >= G.length(G.newell(pts)):
            raise ModellerError("an inset of %g would fold face %s over (it is too large for that face)" % (distance, fid), details={"face": fid})
        ids = []
        for i, v in enumerate(loop):
            nid = "%s~in:%s" % (v, fid)
            m.vertex(nid, new[i])
            ids.append(nid)
        names = []
        for i in range(k):
            j = (i + 1) % k
            nm = "%s~i%d" % (fid, i)
            m.face(nm, [loop[i], loop[j], ids[j], ids[i]])
            names.append(nm)
        m.face(fid, ids)
        remap[fid] = [fid] + names
    return m, {"faces": remap}


def offset_faces(mesh: PolyMesh, faces: Sequence[str] | None, distance: float) -> PolyMesh:
    """Move the corners of the chosen faces along the average normal of the chosen faces that meet there."""
    if not math.isfinite(distance) or distance == 0:
        raise ModellerError("an offset distance is not zero")
    ids = _targets(mesh, faces)
    acc: dict[str, Vec] = defaultdict(lambda: (0.0, 0.0, 0.0))
    for fid in ids:
        n = G.newell(mesh.points(mesh.f[fid]))
        for v in mesh.f[fid]:
            acc[v] = G.add(acc[v], n)
    m = mesh.clone()
    for v, n in acc.items():
        if G.length(n) > 1e-12:
            m.v[v] = G.add(m.v[v], G.mul(G.unit(n), distance))
    return m


def vertex_normals(mesh: PolyMesh) -> dict[str, Vec]:
    acc: dict[str, Vec] = defaultdict(lambda: (0.0, 0.0, 0.0))
    for fid, loop in mesh.f.items():
        n = G.newell(mesh.points(loop))
        for v in loop:
            acc[v] = G.add(acc[v], n)
    return {v: (G.unit(n) if G.length(n) > 1e-12 else (0.0, 0.0, 1.0)) for v, n in acc.items()}


def _even_scale(mesh: PolyMesh, nrm: dict[str, Vec]) -> dict[str, float]:
    """Per-vertex factor that makes the offset surface exactly ``thickness`` away from every adjoining face (a cube corner offsets by t / cos, not t)."""
    dots: dict[str, list[float]] = defaultdict(list)
    for fid, loop in mesh.f.items():
        fn = mesh.face_normal(fid)
        for v in loop:
            dots[v].append(G.dot(nrm[v], fn))
    return {v: 1.0 / min(1.0, max(0.25, sum(d) / len(d))) for v, d in dots.items()}


def solidify(mesh: PolyMesh, thickness: float, direction: str = "inside", even: bool = True) -> tuple[PolyMesh, dict]:
    """Give a surface thickness. ``inside`` offsets against the face normals, ``outside`` along them, ``centre`` half each way. A closed surface becomes a
    hollow shell (outer surface plus a reversed inner one); an open surface also gets walls along its boundary, so the result is a closed solid. Inner
    corners are ``<vertex>~in``, inner faces ``<face>~in``, boundary walls ``<edge>~wall``."""
    _no_holes(mesh, "solidify")
    if thickness <= 0 or not math.isfinite(thickness):
        raise ModellerError("a thickness is greater than zero")
    if direction not in ("inside", "outside", "centre"):
        raise ModellerError("the direction is inside, outside or centre")
    hi, lo = {"inside": (0.0, -thickness), "outside": (thickness, 0.0), "centre": (thickness / 2, -thickness / 2)}[direction]
    nrm = vertex_normals(mesh)
    k = _even_scale(mesh, nrm) if even else {}
    out = PolyMesh()
    for v, p in mesh.v.items():
        if v in nrm:
            out.vertex(v, G.add(p, G.mul(nrm[v], hi * k.get(v, 1.0))))
            out.vertex(v + "~in", G.add(p, G.mul(nrm[v], lo * k.get(v, 1.0))))
    for fid, loop in mesh.f.items():
        out.face(fid, loop)
        out.face(fid + "~in", [v + "~in" for v in loop][::-1])
    de = mesh.directed_edges()
    for (a, b), fs in de.items():
        if (b, a) not in de:                                                                          # a boundary edge of an open surface
            out.face("%s~wall" % edge_id(a, b), [b, a, a + "~in", b + "~in"])
    if out.signed_volume() < 0:
        out.flip()
    return out, {"faces": {f: [f] for f in mesh.f}}


def shell(mesh: PolyMesh, thickness: float, open_faces: Sequence[str] | None = None) -> tuple[PolyMesh, dict]:
    """Hollow a solid: remove ``open_faces`` (the openings) and give the rest ``thickness`` inwards."""
    m = mesh.clone()
    for f in open_faces or []:
        if f not in m.f:
            raise ModellerError("face %s does not exist" % f, details={"face": f})
        del m.f[f]
        m.h.pop(f, None)
    m.prune()
    if not m.f:
        raise ModellerError("every face was removed: nothing is left to give thickness")
    out, rm = solidify(m, thickness, "inside")
    return out, {"faces": {**rm["faces"], **{f: [] for f in open_faces or []}}}


# ---------------------------------------------------------------------------------------------------------------- topology
def weld(mesh: PolyMesh, distance: float) -> tuple[PolyMesh, dict]:
    """Merge vertices closer than ``distance``. The merged vertex keeps the smallest id of its group. Faces that collapse to fewer than three corners are
    removed and reported in the remap."""
    if distance < 0 or not math.isfinite(distance):
        raise ModellerError("a weld distance is not negative")
    ids = list(mesh.v)
    parent = {v: v for v in ids}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    cell = max(distance, 1e-12)
    grid: dict[tuple[int, int, int], list[str]] = defaultdict(list)
    for v in ids:
        p = mesh.v[v]
        key = (math.floor(p[0] / cell), math.floor(p[1] / cell), math.floor(p[2] / cell))
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for dz in (-1, 0, 1):
                    for w in grid.get((key[0] + dx, key[1] + dy, key[2] + dz), ()):
                        if G.length(G.sub(mesh.v[w], p)) <= distance:
                            a, b = find(v), find(w)
                            if a != b:
                                parent[max(a, b)] = min(a, b)
        grid[key].append(v)
    rep = {v: find(v) for v in ids}
    out = PolyMesh()
    for v in ids:
        if rep[v] == v:
            out.vertex(v, mesh.v[v])
    removed: list[str] = []
    for fid, loop in mesh.f.items():
        l = _dedupe_loop([rep[v] for v in loop])
        hs = [_dedupe_loop([rep[v] for v in h]) for h in mesh.h.get(fid, [])]
        hs = [h for h in hs if len(h) >= 3]
        if len(l) < 3:
            removed.append(fid)
            continue
        out.face(fid, l, hs or None)
    out.prune()
    return out, {"faces": {f: [] for f in removed}, "merged": sum(1 for v in ids if rep[v] != v)}


def _dedupe_loop(loop: list[str]) -> list[str]:
    out: list[str] = []
    for v in loop:
        if not out or out[-1] != v:
            out.append(v)
    while len(out) > 1 and out[0] == out[-1]:
        out.pop()
    seen: set[str] = set()
    for v in out:
        if v in seen:
            return out[:2]                                                                      # pinched loop: collapse so the caller drops it
        seen.add(v)
    return out


def triangulate_mesh(mesh: PolyMesh) -> tuple[PolyMesh, dict]:
    out = PolyMesh()
    out.v = dict(mesh.v)
    remap: dict[str, list[str]] = {}
    for fid in mesh.f:
        tris = G.triangulate_face(mesh, fid)
        if len(tris) == 1 and len(mesh.f[fid]) == 3:
            out.face(fid, list(tris[0]))
            continue
        remap[fid] = []
        for k, t in enumerate(tris):
            out.face("%s.t%d" % (fid, k), list(t))
            remap[fid].append("%s.t%d" % (fid, k))
    return out.prune(), {"faces": remap}


def dissolve(mesh: PolyMesh, angle_deg: float = 1.0) -> tuple[PolyMesh, dict]:
    """Merge neighbouring faces that are coplanar within ``angle_deg`` into one polygon (faces with holes are left alone). The merged face keeps the
    smaller of the two ids."""
    if not 0.0 <= angle_deg <= 45.0:
        raise ModellerError("the dissolve angle is between 0 and 45 degrees")
    m = mesh.clone()
    cos_t = math.cos(math.radians(angle_deg))
    remap: dict[str, list[str]] = {}
    changed = True
    while changed:
        changed = False
        de = m.directed_edges()
        for (u, v), fs in sorted(de.items()):
            other = de.get((v, u))
            if not other or len(fs) != 1 or len(other) != 1:
                continue
            a, b = fs[0], other[0]
            if a == b or a in m.h or b in m.h or a not in m.f or b not in m.f:
                continue
            if G.dot(m.face_normal(a), m.face_normal(b)) < cos_t:
                continue
            la, lb = m.f[a], m.f[b]
            shared = [(x, y) for x, y in zip(la, la[1:] + la[:1]) if (y, x) in set(zip(lb, lb[1:] + lb[:1]))]
            if len(shared) != 1:
                continue
            ia = la.index(v)
            ordered_a = la[ia:] + la[:ia]                                    # starts at v, ends at u
            ib = lb.index(u)
            ordered_b = lb[ib:] + lb[:ib]                                    # starts at u, ends at v
            merged = ordered_a + ordered_b[1:-1]
            keep, gone = (a, b) if a <= b else (b, a)
            m.f[keep] = merged
            del m.f[gone]
            for src in (a, b):
                for k, vals in list(remap.items()):
                    remap[k] = [keep if x == src else x for x in vals]
            remap.setdefault(a, [keep])
            remap.setdefault(b, [keep])
            for k in (a, b):
                remap[k] = [keep]
            changed = True
            break
    return m, {"faces": {k: v for k, v in remap.items() if v != [k]}}


def bridge(mesh: PolyMesh, loop_a: Sequence[str], loop_b: Sequence[str], twist: int = 0) -> tuple[PolyMesh, dict]:
    """Join two boundary loops of equal length with a band of quads (``bridge:<n>``). The loops must be open edges of the mesh; ``twist`` rotates the pairing."""
    if len(loop_a) != len(loop_b) or len(loop_a) < 3:
        raise ModellerError("a bridge joins two boundary loops with the same number of corners (got %d and %d)" % (len(loop_a), len(loop_b)))
    de = mesh.directed_edges()
    edges = mesh.edges()
    for lp, name in ((loop_a, "first"), (loop_b, "second")):
        for v in lp:
            if v not in mesh.v:
                raise ModellerError("vertex %s does not exist" % v)
        for i in range(len(lp)):
            a, b = lp[i], lp[(i + 1) % len(lp)]
            if (a, b) not in de and (b, a) not in de:
                raise ModellerError("the %s loop is not made of existing edges (%s-%s)" % (name, a, b))
            if len(edges.get(edge_id(a, b), [])) != 1:
                raise ModellerError("the %s loop is not a boundary (edge %s-%s has neighbours on both sides)" % (name, a, b))
    la = list(loop_a)
    lb = list(loop_b)
    lb = lb[twist % len(lb):] + lb[:twist % len(lb)]
    # orient so the band is consistent with the existing faces: the loop edges keep their direction in the loop that owns them
    own_a = de.get((la[0], la[1]))
    own_b = de.get((lb[0], lb[1]))
    if bool(own_a) == bool(own_b):
        lb = [lb[0]] + lb[:0:-1]
    m = mesh.clone()
    n = len(la)
    k = 0
    for i in range(n):
        j = (i + 1) % n
        if own_a:
            m.face("bridge:%d" % k, [la[j], la[i], lb[i], lb[j]])
        else:
            m.face("bridge:%d" % k, [la[i], la[j], lb[j], lb[i]])
        k += 1
    return m, {"faces": {}}


def boundary_loops(mesh: PolyMesh) -> list[list[str]]:
    """The open boundaries of the mesh as ordered vertex loops (an edge used by one face is open)."""
    nxt: dict[str, str] = {}
    edges = mesh.edges()
    for fid in mesh.f:
        for loop in mesh.loops(fid):
            for i, a in enumerate(loop):
                b = loop[(i + 1) % len(loop)]
                if len(edges[edge_id(a, b)]) == 1:
                    nxt[b] = a                                                                    # walk against the face so the loop runs along the opening
    loops, seen = [], set()
    for start in sorted(nxt):
        if start in seen:
            continue
        lp, cur = [], start
        while cur not in seen and cur in nxt:
            seen.add(cur)
            lp.append(cur)
            cur = nxt[cur]
        if len(lp) >= 3 and cur == start:
            loops.append(lp)
    return loops


def cap(mesh: PolyMesh, loop: Sequence[str], face_id: str | None = None) -> tuple[PolyMesh, dict]:
    """Close an open boundary with one polygon. The loop must be an existing boundary; the new face is oriented to agree with its neighbours."""
    lp = list(loop)
    de = mesh.directed_edges()
    if len(lp) < 3:
        raise ModellerError("a cap needs a loop of at least three corners")
    for i in range(len(lp)):
        a, b = lp[i], lp[(i + 1) % len(lp)]
        if (a, b) not in de and (b, a) not in de:
            raise ModellerError("the loop is not made of existing edges (%s-%s)" % (a, b))
    fwd = all((lp[i], lp[(i + 1) % len(lp)]) not in de for i in range(len(lp)))
    rev = all((lp[(i + 1) % len(lp)], lp[i]) not in de for i in range(len(lp)))
    if fwd:
        newloop = lp
    elif rev:
        newloop = lp[::-1]
    else:
        raise ModellerError("the loop is not an open boundary of the mesh")
    m = mesh.clone()
    fid = face_id or "cap:%s" % newloop[0]
    if fid in m.f:
        raise ModellerError("a face named %s already exists" % fid)
    m.face(fid, newloop)
    return m, {"faces": {}}


def displace(mesh: PolyMesh, expression: str, unit_scale: float, amount_unit: float, along: str = "normal") -> PolyMesh:
    """Move each vertex along its normal (or an axis) by the value of a formula over its position. The formula sees ``x``, ``y``, ``z`` as lengths and must
    produce a length; it runs in SGEO's safe evaluator (no code, no names but x, y, z and the SGEO functions). At most 20,000 vertices."""
    from src.utils.spatial_formats.sgeo import parameters as P
    from src.utils.spatial_formats.common.errors import ValidationError
    if len(mesh.v) > 20_000:
        raise ModellerError("displacement evaluates a formula at every vertex; this mesh has %d (limit 20,000)" % len(mesh.v))
    if along not in ("normal", "x", "y", "z"):
        raise ModellerError("displace along normal, x, y or z")
    nrm = vertex_normals(mesh) if along == "normal" else {}
    length_dim = P.PARAMETER_DIMENSIONS["length"]
    out = mesh.clone()
    try:
        for v, p in mesh.v.items():
            q = P.evaluate_expression(expression, {"x": P.Quantity(p[0] * unit_scale, length_dim), "y": P.Quantity(p[1] * unit_scale, length_dim), "z": P.Quantity(p[2] * unit_scale, length_dim)})
            if q.dimension != length_dim:
                raise ModellerError("the displacement formula must give a length (it gives %s)" % P.dimension_name(q.dimension))
            d = q.as_number() / unit_scale * amount_unit
            if not math.isfinite(d):
                raise ModellerError("the displacement formula is not finite at vertex %s" % v)
            if along == "normal":
                out.v[v] = G.add(p, G.mul(nrm.get(v, (0.0, 0.0, 1.0)), d))
            else:
                i = "xyz".index(along)
                out.v[v] = tuple(p[k] + (d if k == i else 0.0) for k in range(3))        # type: ignore[assignment]
    except ValidationError as exc:
        raise ModellerError("displacement formula: %s" % exc)
    return out


def morph(mesh: PolyMesh, target: PolyMesh, amount: float) -> PolyMesh:
    """Blend each vertex towards the vertex of the same id in ``target`` (0 = this mesh, 1 = target). Both meshes must share vertex ids."""
    if not 0.0 <= amount <= 1.0:
        raise ModellerError("a morph amount is between 0 and 1")
    miss = [v for v in mesh.v if v not in target.v]
    if miss:
        raise ModellerError("the morph target does not have the same vertices (%d missing, e.g. %s): morphing needs identical topology" % (len(miss), miss[0]),
                            details={"missing": miss[:10]})
    out = mesh.clone()
    for v, p in mesh.v.items():
        out.v[v] = G.lerp(p, target.v[v], amount)
    return out
