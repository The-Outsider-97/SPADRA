"""Edge bevels on polygon meshes: chamfer (one flat strip), bevel (a strip of ``segments`` slices) and fillet (a circular arc of a given radius).

The method works vertex by vertex, so it handles any number of bevelled edges meeting at a corner and any polygon sizes, not just boxes:

* Each bevelled edge ``e`` is shared by two faces. In each of them an *offset line* is drawn inside the face, parallel to ``e`` and ``w`` away from it
  (``w`` is the chamfer or bevel width, or - for a fillet of radius ``r`` - ``r / tan(g / 2)`` where ``g`` is the angle between the two faces' directions
  away from the edge, so the arc is tangent to both faces).
* At every corner ``v`` that has a bevelled edge, the faces around ``v`` are visited in order. A face whose two edges at ``v`` are both bevelled gets one
  new corner where its two offset lines cross. A face with one bevelled edge gets one new corner on its other edge (where the offset line meets it). A face
  with none gets two new corners, one on each of its edges at ``v``, so its corner is cut off. The old vertex ``v`` disappears.
* Between the two offset lines of a bevelled edge a *strip* of faces is made (one for a chamfer, ``segments`` for a bevel or fillet; a round profile is
  the circular arc tangent to both faces).
* The new corners around each ``v`` form a closed ring, filled with a *patch*: one polygon when the ring is flat (every chamfer corner, and the end of a
  bevelled edge that stops at a flat face) or a fan to an apex on the sphere through the ring (a rounded corner where several round bevels meet).

Every original face keeps its id (it is only trimmed); new faces are called ``bv:<edge>:<n>`` (strips) and ``bp:<vertex>[:<n>]`` (patches). The result is
checked: a closed manifold in gives a closed manifold out, no face turns over or collapses, and a bevel too wide for the faces around it is refused with the
edge it does not fit rather than producing a folded surface.

Not supported, and refused with a reason: edges on a boundary, corners where the faces around the vertex do not form one closed fan, and faces with holes
that the bevel would change.
"""
from __future__ import annotations

import math
from typing import Sequence

from . import geom as G
from .errors import ModellerError
from .geom import PolyMesh, Vec

MODES = ("chamfer", "bevel", "fillet")
MAX_SEGMENTS = 32
FLAT = math.radians(0.1)                  # edges flatter than this are not edges at all


def _dedupe(ids: list[str]) -> list[str]:
    out: list[str] = []
    for i in ids:
        if not out or out[-1] != i:
            out.append(i)
    while len(out) > 1 and out[0] == out[-1]:
        out.pop()
    return out


def bevel(mesh: PolyMesh, *, mode: str, size: float, segments: int = 1, edges: Sequence[str] | None = None, faces: Sequence[str] | None = None,
          angle: float = 1.0, profile: str = "round") -> tuple[PolyMesh, dict]:
    """Bevel the chosen edges of ``mesh``; returns the new mesh and a report (``faces`` is the remap: original face id -> ids that replace it).

    ``mode`` is ``chamfer`` (a flat cut ``size`` wide on each face), ``bevel`` (``size`` wide on each face, ``segments`` slices, ``profile`` ``round`` or ``flat``)
    or ``fillet`` (a circular arc of radius ``size``, ``segments`` slices). Which edges: the listed ``edges`` (ids ``a|b``), else the edges of the listed
    ``faces``, else every edge; in the last two cases only edges that turn the surface by at least ``angle`` degrees are taken.
    """
    if mode not in MODES:
        raise ModellerError("unknown bevel mode %r (use %s)" % (mode, ", ".join(MODES)))
    if not isinstance(size, (int, float)) or isinstance(size, bool) or not math.isfinite(size) or size <= 0:
        raise ModellerError("the %s size must be a positive number" % ("fillet radius" if mode == "fillet" else "bevel width"))
    segments = int(segments)
    if mode == "chamfer" or (mode == "bevel" and profile == "flat"):
        segments = 1
    elif not 1 <= segments <= MAX_SEGMENTS:
        raise ModellerError("segments must be between 1 and %d" % MAX_SEGMENTS)
    if mode == "fillet" and segments < 2:
        raise ModellerError("a fillet needs at least 2 segments (one segment is a chamfer)")
    round_profile = segments > 1
    angle_rad = max(math.radians(float(angle)), FLAT)
    pos = mesh.v
    emap = mesh.edges()
    normals: dict[str, Vec] = {}

    def normal(f: str) -> Vec:
        n = normals.get(f)
        if n is None:
            n = normals[f] = mesh.face_normal(f)
            if n == (0.0, 0.0, 0.0):
                raise ModellerError("face %s has no area, so its edges cannot be bevelled" % f, details={"face": f})
        return n
    directed: dict[tuple[str, str], str] = {}
    for f, loop in mesh.f.items():
        for i, a in enumerate(loop):
            directed[(a, loop[(i + 1) % len(loop)])] = f

    # ------------------------------------------------------------------------------------------------------- which edges
    explicit = bool(edges)
    if edges:
        cand = list(dict.fromkeys(edges))
        for e in cand:
            if e not in emap:
                raise ModellerError("edge %s does not exist" % e, details={"edge": e})
    elif faces:
        cand = []
        for f in dict.fromkeys(faces):
            if f not in mesh.f:
                raise ModellerError("face %s does not exist" % f, details={"face": f})
            loop = mesh.f[f]
            cand += [G.edge_id(a, loop[(i + 1) % len(loop)]) for i, a in enumerate(loop)]
        cand = list(dict.fromkeys(cand))
    else:
        cand = list(emap)
    skipped = {"boundary": 0, "flat": 0}
    be: dict[str, dict] = {}
    for e in cand:
        a, b = G.split_edge_id(e)
        fs = emap[e]
        fa, fb = directed.get((a, b)), directed.get((b, a))
        if len(fs) != 2 or fa is None or fb is None or fa == fb:
            if explicit:
                raise ModellerError("edge %s cannot be bevelled: it is not shared by exactly two consistently oriented faces" % e, details={"edge": e})
            skipped["boundary"] += 1
            continue
        length = G.length(G.sub(pos[b], pos[a]))
        if length < 1e-12:
            raise ModellerError("edge %s has no length" % e, details={"edge": e})
        edir = G.unit(G.sub(pos[b], pos[a]))
        t1 = G.cross(normal(fa), edir)                                              # into face fa, away from the edge (fa runs a -> b)
        t2 = G.cross(normal(fb), G.mul(edir, -1.0))                                 # into face fb (fb runs b -> a)
        gamma = math.acos(max(-1.0, min(1.0, G.dot(t1, t2))))
        dev = math.pi - gamma
        if dev < (FLAT if explicit else angle_rad):
            skipped["flat"] += 1
            continue
        if gamma < 1e-3:
            raise ModellerError("edge %s is a knife edge (the two faces fold back on each other)" % e, details={"edge": e})
        w = size if mode != "fillet" else size / math.tan(gamma / 2.0)
        be[e] = {"a": a, "b": b, "fa": fa, "fb": fb, "edir": edir, "t1": t1, "t2": t2, "gamma": gamma, "w": w, "len": length, "convex": G.dot(normal(fa), t2) < 0.0,
                 "key": "%s:%s" % (a, b)}
    if not be:
        raise ModellerError("there is no edge to bevel: %s" % ("the chosen edges are flat" if explicit else "no edge turns the surface by %g degrees or more" % math.degrees(angle_rad)),
                            details={"skipped": skipped})

    # ------------------------------------------------------------------------------------------------ the fan at every corner
    active = {v for x in be.values() for v in (x["a"], x["b"])}
    at: dict[str, list[tuple[str, int]]] = {v: [] for v in active}
    for f, loop in mesh.f.items():
        for i, v in enumerate(loop):
            if v in at:
                if any(c[0] == f for c in at[v]):
                    raise ModellerError("face %s passes through vertex %s twice" % (f, v), details={"face": f, "vertex": v})
                at[v].append((f, i))
    fans: dict[str, list[tuple[str, str, str]]] = {}
    for v, items in at.items():
        by_prev: dict[str, tuple[str, str]] = {}
        for f, i in items:
            loop = mesh.f[f]
            p, n = loop[i - 1], loop[(i + 1) % len(loop)]
            if p in by_prev:
                raise ModellerError("vertex %s is not a manifold corner (two faces leave it the same way)" % v, details={"vertex": v})
            by_prev[p] = (f, n)
        f0, i0 = items[0]
        loop0 = mesh.f[f0]
        order = [(f0, loop0[i0 - 1], loop0[(i0 + 1) % len(loop0)])]
        cur = order[0][2]
        while True:
            nxt = by_prev.get(cur)
            if nxt is None:
                raise ModellerError("vertex %s lies on a boundary: a bevel needs the faces around every bevelled corner to close up" % v, details={"vertex": v})
            if nxt[0] == f0:
                break
            if len(order) > len(items):
                raise ModellerError("vertex %s is not a manifold corner" % v, details={"vertex": v})
            order.append((nxt[0], cur, nxt[1]))
            cur = nxt[1]
        if len(order) != len(items):
            raise ModellerError("the faces around vertex %s do not form a single fan" % v, details={"vertex": v})
        fans[v] = order
    touched = {f for v in fans for f, _, _ in fans[v]}
    if mesh.h and any(f in mesh.h for f in touched):
        raise ModellerError("a face with a hole would change; bevelling faces with holes is not supported", details={"faces": sorted(f for f in touched if f in mesh.h)})

    # A bevelled edge that stops at a flat face with no other bevel at that corner ends *in* that face: the face's own outline follows the bevel's profile (an arc or a
    # line), whether the edge is convex (the face is trimmed) or concave (the face grows into a cove). Any other mix of concave edges or concave face corners is refused.
    absorbed: dict[str, int] = {}
    for v, order in fans.items():
        edges_here = [i for i in range(len(order)) if G.edge_id(v, order[i][2]) in be]
        if len(order) == 3 and len(edges_here) == 1:
            absorbed[v] = edges_here[0]
            continue
        for i in edges_here:
            if not be[G.edge_id(v, order[i][2])]["convex"]:
                raise ModellerError("a concave edge can be bevelled only where it ends on a flat face; at vertex %s it meets other edges that are bevelled too" % v, details={"vertex": v})
        for f, p, nx in order:
            if G.dot(G.cross(G.sub(pos[v], pos[p]), G.sub(pos[nx], pos[v])), normal(f)) < -1e-12 * G.length(G.sub(pos[v], pos[p])) * G.length(G.sub(pos[nx], pos[v])):
                raise ModellerError("vertex %s is a concave corner of face %s, where a bevel cannot be cut" % (v, f), details={"vertex": v, "face": f})

    newpos: dict[str, Vec] = {}

    def make(vid: str, p: Vec) -> str:
        if vid in mesh.v and vid not in active:
            raise ModellerError("internal: the new vertex id %s is already used" % vid)
        newpos[vid] = p
        return vid

    def where(vid: str) -> Vec:
        return newpos[vid] if vid in newpos else pos[vid]

    corner: dict[tuple[str, str], list[str]] = {}          # (vertex, face) -> the new corners that replace the vertex in that face's loop
    strip_end: dict[tuple[str, str, str], str] = {}        # (vertex, edge, face) -> the point where the offset line of the edge ends at the vertex
    slide: dict[tuple[str, str], float] = {}               # (vertex, unbevelled edge id) -> how far the new corner is from the vertex along the edge
    blended = 0
    for v, order in fans.items():
        n = len(order)
        pv = pos[v]
        bev_prev = [G.edge_id(v, order[i][1]) in be for i in range(n)]            # the edge (v, previous) of face i
        bev_next = [G.edge_id(v, order[i][2]) in be for i in range(n)]
        demand: dict[str, list[float]] = {}                                       # unbevelled neighbour -> how far each face wants the corner slid
        both: dict[int, str] = {}
        for i, (f, p, nx) in enumerate(order):
            Nf = normal(f)
            d1 = G.unit(G.sub(pv, pos[p]))
            d2 = G.unit(G.sub(pos[nx], pv))
            ni1, ni2 = G.cross(Nf, d1), G.cross(Nf, d2)
            if bev_prev[i] and bev_next[i]:
                w1, w2 = be[G.edge_id(v, p)]["w"], be[G.edge_id(v, nx)]["w"]
                c = G.dot(ni1, ni2)
                if c > 1.0 - 1e-9:                                                # two edges in a line: parallel offset lines
                    if abs(w1 - w2) > 1e-9 * max(w1, w2):
                        raise ModellerError("the bevels on either side of vertex %s have different widths along a straight run" % v, details={"vertex": v})
                    X = G.add(pv, G.mul(ni1, w1))
                elif c < -1.0 + 1e-9:
                    raise ModellerError("the face %s folds back on itself at vertex %s, so its bevels cannot meet" % (f, v), details={"vertex": v, "face": f})
                else:
                    det = 1.0 - c * c
                    ca, cb = (w1 - c * w2) / det, (w2 - c * w1) / det
                    X = G.add(pv, G.add(G.mul(ni1, ca), G.mul(ni2, cb)))
                both[i] = make("%s#%s" % (v, f), X)
            elif bev_prev[i]:
                t = be[G.edge_id(v, p)]["w"] / G.dot(d2, ni1)
                if t <= 1e-12:
                    raise ModellerError("vertex %s is a concave corner of face %s, where a bevel cannot be cut" % (v, f), details={"vertex": v, "face": f})
                demand.setdefault(nx, []).append(t)
            elif bev_next[i]:
                t = be[G.edge_id(v, nx)]["w"] / G.dot(G.mul(d1, -1.0), ni2)
                if t <= 1e-12:
                    raise ModellerError("vertex %s is a concave corner of face %s, where a bevel cannot be cut" % (v, f), details={"vertex": v, "face": f})
                demand.setdefault(p, []).append(t)
        point_on: dict[str, str] = {}                                             # unbevelled neighbour -> id of the new corner on that edge
        for x, ts in demand.items():
            s = sum(ts) / len(ts)
            if max(ts) - min(ts) > 1e-9 * max(ts):
                blended += 1
            slide[(v, G.edge_id(v, x))] = s
            point_on[x] = make("%s>%s" % (v, x), G.add(pv, G.mul(G.unit(G.sub(pos[x], pv)), s)))
        for i, (f, p, nx) in enumerate(order):
            for x in (p, nx):
                if x not in point_on and G.edge_id(v, x) not in be:
                    point_on[x] = v                                               # nobody asked for a slide on this edge: the corner stays where the vertex was
            if bev_prev[i] and bev_next[i]:
                corner[(v, f)] = [both[i]]
                strip_end[(v, G.edge_id(v, p), f)] = both[i]
                strip_end[(v, G.edge_id(v, nx), f)] = both[i]
            elif bev_prev[i]:
                corner[(v, f)] = [point_on[nx]]
                strip_end[(v, G.edge_id(v, p), f)] = point_on[nx]
            elif bev_next[i]:
                corner[(v, f)] = [point_on[p]]
                strip_end[(v, G.edge_id(v, nx), f)] = point_on[p]
            else:
                corner[(v, f)] = _dedupe([point_on[p], point_on[nx]])

    # a slide must leave room on the edge for the slide at its other end
    sums: dict[str, float] = {}
    for (v, e), s in slide.items():
        sums[e] = sums.get(e, 0.0) + s
    for e, s in sums.items():
        a, b = G.split_edge_id(e)
        length = G.length(G.sub(pos[b], pos[a]))
        if s > 0.98 * length:
            raise ModellerError("the bevel is too wide for the edge between %s and %s (%.6g needed, the edge is %.6g long)" % (a, b, s, length),
                                details={"edge": e, "needed": s, "length": length})

    # ----------------------------------------------------------------------------------------------- profiles along each edge
    profile_end: dict[tuple[str, str], list[str]] = {}     # (vertex, edge) -> point ids from the face leaving the vertex along the edge to the other face
    for e, x in be.items():
        for v in (x["a"], x["b"]):
            f_out, f_in = (x["fa"], x["fb"]) if v == x["a"] else (x["fb"], x["fa"])
            s_out, s_in = strip_end[(v, e, f_out)], strip_end[(v, e, f_in)]
            pts = [s_out]
            if round_profile:
                T1, T2 = (x["t1"], x["t2"]) if v == x["a"] else (x["t2"], x["t1"])
                V = pos[v]
                w, g = x["w"], x["gamma"]
                p1, p2 = G.add(V, G.mul(T1, w)), G.add(V, G.mul(T2, w))
                c = G.add(V, G.mul(G.unit(G.add(T1, T2)), w / math.cos(g / 2.0)))
                r = w * math.tan(g / 2.0)
                u1, u2 = G.mul(G.sub(p1, c), 1.0 / r), G.mul(G.sub(p2, c), 1.0 / r)
                phi = math.acos(max(-1.0, min(1.0, G.dot(u1, u2))))
                sh1, sh2 = G.dot(G.sub(where(s_out), p1), x["edir"]), G.dot(G.sub(where(s_in), p2), x["edir"])
                for j in range(1, segments):
                    tau = j / segments
                    q = G.add(c, G.mul(G.add(G.mul(u1, math.sin((1 - tau) * phi)), G.mul(u2, math.sin(tau * phi))), r / math.sin(phi)))
                    q = G.add(q, G.mul(x["edir"], (1 - tau) * sh1 + tau * sh2))
                    pts.append(make("%s~%s~%d" % (v, x["key"], j), q))
            pts.append(s_in)
            profile_end[(v, e)] = pts
        # the strip must have length: its end at b must lie beyond its end at a
        pa, pb = profile_end[(x["a"], e)], profile_end[(x["b"], e)]
        for ia, ib in zip(pa, pb[::-1]):
            if G.dot(G.sub(where(ib), where(ia)), x["edir"]) <= 1e-12 * x["len"]:
                raise ModellerError("the bevel is too wide for edge %s: the two ends of its strip would cross" % e, details={"edge": e})

    for v, k in absorbed.items():
        order = fans[v]
        cap = order[(k + 2) % 3][0]
        corner[(v, cap)] = list(reversed(profile_end[(v, G.edge_id(v, order[k][2]))]))

    # ---------------------------------------------------------------------------------------------------------- new surface
    out = mesh.clone()
    for vid, p in newpos.items():
        out.v[vid] = p
    remap: dict[str, list[str]] = {}
    for f in touched:
        loop: list[str] = []
        for v in mesh.f[f]:
            loop += corner[(v, f)] if (v, f) in corner else [v]
        loop = _dedupe(loop)
        if len(loop) < 3 or len(set(loop)) != len(loop):
            raise ModellerError("the bevel is too wide for face %s: its corners would collapse" % f, details={"face": f})
        nn = G.newell([out.v[i] for i in loop])
        if G.dot(nn, normal(f)) <= 1e-12 * max(1.0, G.length(nn)):
            raise ModellerError("the bevel is too wide for face %s: the face would fold over or vanish" % f, details={"face": f})
        out.f[f] = loop
        remap[f] = [f]

    def fresh(name: str) -> str:
        while name in out.f:
            name += "'"
        return name
    created: list[str] = []
    for e, x in be.items():
        pa, pb = profile_end[(x["a"], e)], profile_end[(x["b"], e)][::-1]
        want = G.add(normal(x["fa"]), normal(x["fb"]))
        for j in range(segments):
            loop = _dedupe([pa[j], pa[j + 1], pb[j + 1], pb[j]])
            if len(loop) < 3:
                continue
            if G.dot(G.newell([out.v[i] for i in loop]), want) < 0:
                loop.reverse()
            fid = fresh("bv:%s:%d" % (x["key"], j))
            out.f[fid] = loop
            created.append(fid)
    patches = 0
    for v, order in fans.items():
        if v in absorbed:
            continue
        ring: list[str] = []
        for f, p, nx in order:
            ring += corner[(v, f)]
            e = G.edge_id(v, nx)
            if e in be:
                ring += profile_end[(v, e)][1:-1]
        ring = _dedupe(ring)
        if len(ring) < 3:
            continue
        want = (0.0, 0.0, 0.0)
        for f, _, _ in order:
            want = G.add(want, normal(f))
        pts = [out.v[i] for i in ring]
        if G.dot(G.newell(pts), want) < 0:
            ring.reverse()
            pts.reverse()
        patches += 1
        if _planar(pts):
            fid = fresh("bp:%s" % v)
            out.f[fid] = ring
            created.append(fid)
            continue
        apex = _apex(pts, pos[v])
        ap = "%s@apex" % v
        out.v[ap] = apex
        for k, i in enumerate(ring):
            fid = fresh("bp:%s:%d" % (v, k))
            out.f[fid] = [i, ring[(k + 1) % len(ring)], ap]
            created.append(fid)
    out.prune()
    # the result is checked against what went in: a closed manifold stays one, and the solid does not turn inside out
    if all(len(fs) == 2 for fs in emap.values()):
        bad = [e for e, fs in out.edges().items() if len(fs) != 2]
        if bad:
            raise ModellerError("the bevel did not produce a closed surface (%d open or shared edges, for example %s); the faces around the bevelled edges are too irregular or the bevel too wide" % (len(bad), bad[0]),
                                details={"edges": bad[:12]})
        if mesh.signed_volume() > 0 and out.signed_volume() <= 0:
            raise ModellerError("the bevel turned the solid inside out; it is too wide for the shape")
    report = {"beveled": len(be), "faces": remap, "created": created, "patches": patches, "skipped": skipped, "blended_corners": blended, "segments": segments,
              "unresolved": "vertices at bevelled corners are replaced; references to them must be set again", "widths": sorted({round(x["w"], 9) for x in be.values()})}
    return out, report


def _planar(pts: list[Vec]) -> bool:
    n = G.newell(pts)
    ln = G.length(n)
    if ln < 1e-18:
        return True
    n = G.mul(n, 1.0 / ln)
    c = tuple(sum(p[i] for p in pts) / len(pts) for i in range(3))
    size = max(G.length(G.sub(p, c)) for p in pts)
    return max(abs(G.dot(G.sub(p, c), n)) for p in pts) <= 1e-7 * max(size, 1e-12)


def _apex(pts: list[Vec], corner: Vec) -> Vec:
    """Where a rounded corner reaches its highest point: on the sphere through the ring, in the direction of the sharp corner it replaces."""
    import numpy as np
    P = np.array(pts, dtype=float)
    m = P.mean(axis=0)
    A = np.hstack([2.0 * (P - m), np.ones((len(P), 1))])
    b = np.einsum("ij,ij->i", P - m, P - m)
    sol, *_ = np.linalg.lstsq(A, b, rcond=None)
    o, k = sol[:3], sol[3]
    rho2 = float(k + o @ o)
    if rho2 > 0:
        rho = math.sqrt(rho2)
        o_w = o + m
        d = np.array(corner) - o_w
        dl = float(np.linalg.norm(d))
        if dl > rho * (1.0 + 1e-9) and rho < 50.0 * float(np.linalg.norm(P - m, axis=1).max()):
            return tuple(float(x) for x in (o_w + d / dl * rho))
    return tuple(float(x) for x in (m + (np.array(corner) - m) * 0.3))     # a flat-ish ring: lift the centre towards the sharp corner
