"""Procedural, parameter-driven generators: façade panels and space frames over any surface body.

Both are ordinary modifiers, so their arguments are formulas that can reference model parameters, they are cached and re-evaluated like every other step, and
the result is validated like any body. They read the faces and edges of the surface they are applied to, so changing the surface (a bend, a displacement, a
different number of divisions) regenerates every panel or strut.

``panelize`` turns each face of a surface into a separate closed panel: the face shrunk by half the joint gap, given a thickness behind it. A panel on a doubly
curved surface is generally *warped* (its corners are not on one plane); the generator reports each panel's longest edge and its planarity deviation (the
largest distance of a corner from the best-fit plane) instead of hiding it, and refuses the result when a panel is larger than ``max_panel`` unless told to
only report.

``space_frame`` puts a node (an octahedron) on every vertex of a surface and a square-section strut along every edge, trimmed so struts and nodes never overlap.
"""
from __future__ import annotations

import math
from typing import Any

from . import geom as G
from .errors import ModellerError
from .geom import PolyMesh
from .modifiers import FACES, register

MAX_PANELS = 4000
MAX_STRUTS = 6000


def _shrink(pts: list, n: tuple, d: float) -> list:
    k = len(pts)
    inward = []
    for i in range(k):
        e = G.unit(G.sub(pts[(i + 1) % k], pts[i]))
        inward.append(G.cross(n, e))
    out = []
    for i in range(k):
        a, b = inward[i - 1], inward[i]
        c = G.dot(a, b)
        if c < -0.999:
            raise ModellerError("a panel has a hairpin corner and cannot be shrunk")
        out.append(G.add(pts[i], G.mul(G.add(a, b), d / (1.0 + c))))
    return out


def _planarity(pts: list, n: tuple) -> float:
    c = tuple(sum(p[i] for p in pts) / len(pts) for i in range(3))
    return max(abs(G.dot(G.sub(p, c), n)) for p in pts) if len(pts) > 3 else 0.0


@register("panelize", "Façade panels", "Procedural",
          {FACES: ("faces", None), "gap": ("length", 20.0), "thickness": ("length", 60.0), "direction": ("choice:inward|outward", "inward"),
           "max_panel": ("length", 0.0), "max_warp": ("length", 0.0), "enforce": ("boolean", True)}, True,
          "Make every face of a surface a separate panel with a joint gap and a thickness. Reports each panel's longest edge and warp; with 'enforce' a panel larger than "
          "'max_panel' (or warped more than 'max_warp') refuses the result. A limit of 0 means no limit.")
def _panelize(mesh: PolyMesh, a: dict, ctx) -> tuple[PolyMesh, dict]:
    gap, th = float(a["gap"]), float(a["thickness"])
    if gap <= 0 or th <= 0 or not (math.isfinite(gap) and math.isfinite(th)):
        raise ModellerError("a panel needs a thickness and a joint gap above zero (panels that touch are not separate panels)")
    ids = list(a[FACES]) if a[FACES] else list(mesh.f)
    if len(ids) > MAX_PANELS:
        raise ModellerError("%d panels is more than the limit of %d" % (len(ids), MAX_PANELS))
    out, panels, too_big, too_warped = PolyMesh(), {}, [], []
    sign = -1.0 if a["direction"] == "inward" else 1.0
    for fid in ids:
        if fid not in mesh.f:
            raise ModellerError("the surface has no face %s" % fid)
        loop = mesh.f[fid]
        if fid in mesh.h:
            raise ModellerError("face %s has holes; a panel cannot be made from it" % fid)
        pts = mesh.points(loop)
        nrm = G.unit(G.newell(pts))
        longest = max(G.length(G.sub(pts[(i + 1) % len(pts)], pts[i])) for i in range(len(pts)))
        warp = _planarity(pts, nrm)
        panels[fid] = {"longest_edge": longest, "warp": warp, "area": G.length(G.newell(pts)) / 2.0}
        if a["max_panel"] > 0 and longest > a["max_panel"] * (1 + 1e-9):
            too_big.append(fid)
        if a["max_warp"] > 0 and warp > a["max_warp"] * (1 + 1e-9):
            too_warped.append(fid)
        top = _shrink(pts, nrm, gap / 2.0)
        k = len(top)
        t_ids = [out.vertex("%s:t%d" % (fid, i), top[i]) for i in range(k)]
        b_ids = [out.vertex("%s:b%d" % (fid, i), G.add(top[i], G.mul(nrm, sign * th))) for i in range(k)]
        if sign < 0:
            out.face(fid, t_ids)
            out.face("%s:back" % fid, b_ids[::-1])
            for i in range(k):
                j = (i + 1) % k
                out.face("%s:s%d" % (fid, i), [t_ids[i], b_ids[i], b_ids[j], t_ids[j]])
        else:                                                                 # the thickness is on the outer side: the "face" is then the inner one
            out.face(fid, b_ids)
            out.face("%s:back" % fid, t_ids[::-1])
            for i in range(k):
                j = (i + 1) % k
                out.face("%s:s%d" % (fid, i), [b_ids[i], t_ids[i], t_ids[j], b_ids[j]])
    if a["enforce"] and (too_big or too_warped):
        parts = []
        if too_big:
            worst = max(too_big, key=lambda f: panels[f]["longest_edge"])
            parts.append("%d panels are longer than %g (the worst is %s at %.1f)" % (len(too_big), a["max_panel"], worst, panels[worst]["longest_edge"]))
        if too_warped:
            worst = max(too_warped, key=lambda f: panels[f]["warp"])
            parts.append("%d panels are warped more than %g (the worst is %s at %.2f)" % (len(too_warped), a["max_warp"], worst, panels[worst]["warp"]))
        raise ModellerError("; ".join(parts), details={"too_large": too_big[:50], "too_warped": too_warped[:50]})
    return out, {"faces": {f: [f] for f in ids}, "panels": panels, "limits": {"max_panel": a["max_panel"], "max_warp": a["max_warp"]},
                 "exceeding": {"max_panel": too_big, "max_warp": too_warped}}


def _octa(m: PolyMesh, key: str, c: tuple, r: float) -> None:
    ax = [(r, 0, 0), (-r, 0, 0), (0, r, 0), (0, -r, 0), (0, 0, r), (0, 0, -r)]
    v = [m.vertex("%s:o%d" % (key, i), G.add(c, d)) for i, d in enumerate(ax)]
    for n, (i, j, k) in enumerate([(0, 2, 4), (2, 1, 4), (1, 3, 4), (3, 0, 4), (2, 0, 5), (1, 2, 5), (3, 1, 5), (0, 3, 5)]):
        m.face("%s:of%d" % (key, n), [v[i], v[j], v[k]])


@register("space_frame", "Space frame", "Procedural",
          {"strut": ("length", 40.0), "node": ("length", 80.0), "min_length": ("length", 0.0), "max_members": ("integer", 3000)}, True,
          "A node (octahedron of radius 'node') on every vertex and a square-section strut of side 'strut' along every edge of a surface, trimmed so they never overlap.")
def _space_frame(mesh: PolyMesh, a: dict, ctx) -> tuple[PolyMesh, dict]:
    w, r = float(a["strut"]) / 2.0, float(a["node"])
    if w <= 0 or r <= 0:
        raise ModellerError("strut and node sizes are greater than zero")
    edges = sorted({tuple(sorted((u, v))) for loop in mesh.f.values() for u, v in zip(loop, loop[1:] + loop[:1])})
    if len(edges) > min(MAX_STRUTS, int(a["max_members"])):
        raise ModellerError("this surface has %d edges; the frame is limited to %d members (raise 'max_members' deliberately)" % (len(edges), min(MAX_STRUTS, int(a["max_members"]))))
    out = PolyMesh()
    used = {v for e in edges for v in e}
    for v in sorted(used):
        _octa(out, "n%s" % v, mesh.v[v], r)
    lengths: dict[str, float] = {}
    for u, v in edges:
        p, q = mesh.v[u], mesh.v[v]
        d = G.sub(q, p)
        L = G.length(d)
        trim = 1.1 * r + w * 1.5
        if L - 2 * trim <= max(1e-6, a["min_length"]):
            raise ModellerError("the edge %s-%s is only %.1f long: the nodes and struts would overlap (use smaller nodes or fewer divisions)" % (u, v, L), details={"edge": [u, v]})
        t = G.unit(d)
        ref = (0.0, 0.0, 1.0) if abs(t[2]) < 0.9 else (1.0, 0.0, 0.0)
        s1 = G.unit(G.cross(t, ref))
        s2 = G.cross(t, s1)
        a0, a1 = G.add(p, G.mul(t, trim)), G.sub(q, G.mul(t, trim))
        key = "s:%s:%s" % (u, v)
        corners = [(1, 1), (-1, 1), (-1, -1), (1, -1)]
        c0 = [out.vertex("%s:a%d" % (key, i), G.add(a0, G.add(G.mul(s1, sx * w), G.mul(s2, sy * w)))) for i, (sx, sy) in enumerate(corners)]
        c1 = [out.vertex("%s:b%d" % (key, i), G.add(a1, G.add(G.mul(s1, sx * w), G.mul(s2, sy * w)))) for i, (sx, sy) in enumerate(corners)]
        out.face("%s:end0" % key, c0[::-1])
        out.face("%s:end1" % key, c1)
        for i in range(4):
            j = (i + 1) % 4
            out.face("%s:f%d" % (key, i), [c0[i], c0[j], c1[j], c1[i]])
        lengths[key] = L
    return out, {"members": {"struts": len(edges), "nodes": len(used), "longest": max(lengths.values()), "shortest": min(lengths.values()), "lengths": lengths}}



# --------------------------------------------------------------------------------------------------------------- report
from .session import op  # noqa: E402  (after the registry above: session imports this module last)


@op("panel_report", mutates=False)
def panel_report(m, a: dict, S) -> dict[str, Any]:
    """What a panelize step produced: every panel's longest edge, warp and area, the limits it was checked against, and the panels beyond them."""
    bid = a.get("body")
    res = S.state.bodies.get(bid)
    if res is None:
        raise ModellerError("there is no body %s" % bid)
    found = [(mid, rm) for mid, rm in res.remaps if "panels" in rm]
    if not found:
        raise ModellerError("this body has no façade panel step")
    mid, rm = found[-1]
    rows = rm["panels"]
    longest = max(rows.values(), key=lambda r: r["longest_edge"])
    warp = max(rows.values(), key=lambda r: r["warp"])
    return {"modifier": mid, "count": len(rows), "limits": rm["limits"], "exceeding": rm["exceeding"],
            "longest_edge": longest["longest_edge"], "max_warp": warp["warp"], "total_area": sum(r["area"] for r in rows.values()),
            "panels": rows if a.get("detail") else None}
