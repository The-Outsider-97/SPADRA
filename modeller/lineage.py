"""Which face of which operand every face of a Boolean result came from, and names that keep meaning the same face when the Boolean is evaluated again.

SGEO's mesh Boolean returns bare triangles. Numbering those triangles (``bool:26``) gives names that point at a *different* face as soon as a dimension changes, so a stored reference would
silently move. This module names the result by where it came from instead. Every surface piece of the result lies on a face of the first body or of the operand, because a Boolean creates no new
surface; that face is found geometrically (same plane, and the piece lies inside it), and the pieces are named after it:

* a face of the first body keeps its own id (``f+z:0:0``); a face of operand ``b4`` becomes ``b4:<its id>``;
* all connected triangles from one planar source face are one polygon again, with its holes, so a wall with a window cut out of it is one face and not forty triangles;
* a source face that ended up in several pieces gives ``<id>~<key>``, where the key is made from *which faces surround the piece*, not from its position or a counter. Two pieces whose
  surroundings are the same cannot be told apart this way; they get a trailing ``.0``, ``.1`` and are reported as ``ambiguous``, and a reference to one of them is only kept if it is still
  where it was;
* vertices of the operands keep their ids; a vertex the cut made is named by the faces that meet there.

``remap`` says where every source face went: one name, several (it was split) or none (it was cut away). Nothing is claimed beyond that: an edit that changes which faces surround a piece changes
its name, and the reference then says it is lost rather than pointing at something else.
"""
from __future__ import annotations

import hashlib
import re
from collections import defaultdict
from typing import Any

from . import geom as G
from .geom import PolyMesh

ANGLE = 1e-6                    # how far (sine) two unit normals may differ and still be one plane
_GRID = re.compile(r"(:\d+)+$")
_COUNTED = re.compile(r"(~[0-9a-f]{8}\.\d+|/\d+)$|(~[0-9a-f]{8}\.\d+/\d+)$|^\?~\d+")
MAX_PAIRS = 3_000_000           # triangle pairs tested per batch


def _coarse(name: str) -> str:
    """A face name without the grid position of a tessellated patch (``b4:side:2:5`` -> ``b4:side``), so a finer cylinder does not rename the pieces it cut."""
    return _GRID.sub("", name)


def _key(names) -> str:
    return hashlib.sha256("\n".join(sorted({_coarse(n) for n in names})).encode()).hexdigest()[:8]


def is_ambiguous(el: str) -> bool:
    """True for a name that carries a number instead of an identity: ``top~1f0c.2`` (one of several pieces with the same surroundings) or ``top/7`` (a triangle of an irregular piece)."""
    return any(_COUNTED.search(part) for part in el.split("|"))


def _prefix(taken: set[str], operand: str) -> str:
    """``b4:`` or, when this operand was already used on the body, ``b4'2:`` and so on."""
    p, n = operand + ":", 1
    while any(t.startswith(p) for t in taken):
        n += 1
        p = "%s'%d:" % (operand, n)
    return p


def _source(meshes, np):
    """The triangles of both operands: corners, unit normals, plane offsets, and the (operand, face) each belongs to."""
    tri, owner = [], []
    for side, m in enumerate(meshes):
        for fid in m.f:
            for t in G.triangulate_face(m, fid):
                tri.append([m.v[i] for i in t])
                owner.append((side, fid))
    P = np.asarray(tri, dtype=float).reshape(-1, 3, 3)
    n = np.cross(P[:, 1] - P[:, 0], P[:, 2] - P[:, 0])
    ln = np.linalg.norm(n, axis=1)
    keep = ln > 0
    return P[keep], n[keep] / ln[keep][:, None], [o for o, k in zip(owner, keep) if k]


def _owners(pts, nrm, P, N, eps, np):
    """For every query point (with its normal, either sign) the lowest-numbered source triangle that contains it, or -1."""
    rng = np.random.default_rng(20261225)
    w = rng.normal(size=3)
    w /= np.linalg.norm(w)
    lead = lambda n: np.where(n @ w < 0, -1.0, 1.0)                                    # noqa: E731  (a plane and its flipped twin share one key)
    sq, ss = lead(nrm), lead(N)
    dq, ds = np.einsum("ij,ij->i", nrm, pts) * sq, np.einsum("ij,ij->i", N, P[:, 0]) * ss
    order = np.argsort(ds, kind="stable")
    sd = ds[order]
    size = float(np.abs(P).max()) if len(P) else 1.0
    slack = eps + ANGLE * size * 2
    lo, hi = np.searchsorted(sd, dq - slack, "left"), np.searchsorted(sd, dq + slack, "right")
    best = np.full(len(pts), -1, dtype=np.int64)
    start = 0
    count = hi - lo
    while start < len(pts):
        stop = start + 1
        total = int(count[start])
        while stop < len(pts) and total + int(count[stop]) <= MAX_PAIRS:
            total += int(count[stop])
            stop += 1
        c = count[start:stop]
        q = np.repeat(np.arange(start, stop), c)
        if len(q):
            off = np.arange(len(q)) - np.repeat(np.cumsum(c) - c, c)
            t = order[np.repeat(lo[start:stop], c) + off]
            ok = np.abs(np.einsum("ij,ij->i", nrm[q], N[t])) > 1 - 1e-9
            q, t = q[ok], t[ok]
            rel = pts[q] - P[t, 0]
            ok = np.abs(np.einsum("ij,ij->i", rel, N[t])) <= eps
            q, t = q[ok], t[ok]
            inside = np.ones(len(q), bool)
            for k in range(3):
                a, b = P[t, k], P[t, (k + 1) % 3]
                e = b - a
                d = np.einsum("ij,ij->i", np.cross(e, pts[q] - a), N[t]) / np.maximum(np.linalg.norm(e, axis=1), 1e-300)
                inside &= d >= -eps
            q, t = q[inside], t[inside]
            if len(q):
                o = np.lexsort((t, q))
                q, t = q[o], t[o]
                first = np.r_[True, q[1:] != q[:-1]]
                best[q[first]] = t[first]
        start = stop
    return best


def _planes(n, d, eps, size, np):
    """Which rows (unit normal either way, offset) are one plane: a group number per row and one row of every group. Two rows of a group always are one plane; one plane may be several groups."""
    big = np.argmax(np.abs(n) > 0.5, axis=1)                                           # a unit normal has a component above 0.5: the first one gives every normal and its opposite one sign
    sign = np.where(n[np.arange(len(n)), big] < 0, -1.0, 1.0)
    key = np.column_stack([np.round(n * sign[:, None] / ANGLE), np.round(d * sign / max(eps, ANGLE * size))]) + 0.0
    _, first, group = np.unique(key, axis=0, return_index=True, return_inverse=True)
    return group.reshape(-1), first


def _sole_owner(pts, nrm, P, N, face, eps, np):
    """For every query triangle (a point on it and its normal) the one source face whose plane it lies in, -2 when several faces share that plane and -1 when none does. Most planes of a solid hold a
    single face; there the plane alone says whose triangle it is, and no triangle has to be searched."""
    size = float(np.abs(P).max()) if len(P) else 1.0
    group, first = _planes(nrm, np.einsum("ij,ij->i", nrm, pts), eps, size, np)
    sg, sf = _planes(N, np.einsum("ij,ij->i", N, P[:, 0]), eps, size, np)
    pair = np.unique(np.column_stack([sg, face]), axis=0)                              # one row per (source plane, face)
    of, who = sf[pair[:, 0]], pair[:, 1]
    slack = 4 * (eps + ANGLE * size)
    qn, qp = nrm[first], pts[first]
    sole = np.full(len(first), -1, dtype=np.int64)
    step = max(1, MAX_PAIRS // max(1, len(of)))
    for a in range(0, len(first), step):
        n = qn[a:a + step]
        near = np.abs(n @ N[of].T) > 1 - 1e-9
        near &= np.abs(np.einsum("ij,ij->i", n, qp[a:a + step])[:, None] - n @ P[of, 0].T) <= slack
        lo, hi = np.where(near, who, np.iinfo(np.int64).max).min(axis=1), np.where(near, who, -1).max(axis=1)
        sole[a:a + step] = np.where(hi < 0, -1, np.where(lo == hi, hi, -2))
    return sole[group]


def _loops(edges: list[tuple]) -> list[list] | None:
    """Closed vertex loops from directed boundary edges, each vertex at most once per loop; None where the boundary does not chain."""
    nxt: dict[Any, list] = defaultdict(list)
    for a, b in sorted(edges):
        nxt[a].append(b)
    if any(len(v) > 1 for v in nxt.values()):
        return None                                                                    # the piece touches itself at a corner: it is kept as triangles
    out, seen = [], set()
    for s in sorted(nxt):
        if s in seen:
            continue
        loop, cur = [], s
        while cur not in seen:
            seen.add(cur)
            loop.append(cur)
            step = nxt.get(cur)
            if not step:
                return None
            cur = step[0]
        if cur != s or len(loop) < 3:
            return None
        out.append(loop)
    return out


def heal(vertices: list, triangles: list, tolerance: float) -> tuple[list, list, int]:
    """Join corners of a Boolean result that are closer than the model's own tolerance, where two surfaces met almost exactly at a corner, and drop the triangles that vanish with them.
    Returns the mesh and how many corners were joined; the input comes back unchanged (0) when there is nothing to join or joining would open the surface or fold it."""
    import numpy as np
    V, T = np.asarray(vertices, dtype=float), np.asarray(triangles, dtype=np.int64)
    e = np.concatenate([T[:, [0, 1]], T[:, [1, 2]], T[:, [2, 0]]])
    short = e[np.linalg.norm(V[e[:, 0]] - V[e[:, 1]], axis=1) <= tolerance * 1.01]
    flat = _needles(V, T, tolerance)
    if not len(short) and not len(flat):
        return vertices, triangles, 0
    parent = list(range(len(V)))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    for a, b in short.tolist():
        a, b = find(a), find(b)
        if a != b:
            parent[max(a, b)] = min(a, b)
    full = np.array([find(i) for i in range(len(V))])
    if np.abs(V - V[full]).max() > 10 * tolerance:                                     # a chain of short edges is a real, tiny detail and not one corner
        return vertices, triangles, 0
    t = full[T]
    t = t[(t[:, 0] != t[:, 1]) & (t[:, 1] != t[:, 2]) & (t[:, 0] != t[:, 2])]
    t, turned = _turn_needles(V, t, tolerance)
    kept: dict[tuple, list] = {}
    for tri in t.tolist():                                                              # two triangles left back to back enclose nothing
        k = tuple(sorted(tri))
        kept.setdefault(k, []).append(tri)
    out = []
    for group in kept.values():
        if len(group) == 1:
            out.append(group[0])
        elif len(group) != 2:
            return vertices, triangles, 0
        else:
            a, b = group
            i = b.index(a[0])
            if [b[i], b[(i + 1) % 3], b[(i + 2) % 3]] == a:                             # the same triangle twice, facing the same way: not a surface
                return vertices, triangles, 0
    seen: set[tuple[int, int]] = set()
    for a, b, c in out:
        for d in ((a, b), (b, c), (c, a)):
            if d in seen:
                return vertices, triangles, 0
            seen.add(d)
    if not out or any((b, a) not in seen for a, b in seen):
        return vertices, triangles, 0
    used = sorted({i for x in out for i in x})
    index = {old: new for new, old in enumerate(used)}
    return [V[i].tolist() for i in used], [[index[i] for i in x] for x in out], int((full != np.arange(len(V))).sum()) + turned


def _needles(V, T, tolerance: float):
    """Triangles without area although no two of their corners coincide: one corner lies on the opposite edge."""
    import numpy as np
    a, b, c = V[T[:, 0]], V[T[:, 1]], V[T[:, 2]]
    long = np.maximum(np.maximum(np.linalg.norm(b - a, axis=1), np.linalg.norm(c - b, axis=1)), np.linalg.norm(a - c, axis=1))
    return np.flatnonzero(np.linalg.norm(np.cross(b - a, c - a), axis=1) <= 1e-3 * tolerance * np.maximum(long, 1e-300))


def _turn_needles(V, T, tolerance: float):
    """Give the edge under each such corner to the corner: the triangle on the other side of that edge is split there and the needle disappears. The surface does not move."""
    import numpy as np
    tris = [tuple(t) for t in T.tolist()]
    done = 0
    for _ in range(4 * len(T) + 4):
        A = np.asarray(tris, dtype=np.int64)
        bad = _needles(V, A, tolerance)
        if not len(bad) or done > 200:
            break
        i = int(bad[0])
        t = tris[i]
        k = max(range(3), key=lambda k: float(np.linalg.norm(V[t[k]] - V[t[(k + 1) % 3]])))
        p, q, apex = t[k], t[(k + 1) % 3], t[(k + 2) % 3]
        j = next((j for j, s in enumerate(tris) if j != i and any(s[m] == q and s[(m + 1) % 3] == p for m in range(3))), None)
        if j is None:
            break
        r = next(x for x in tris[j] if x not in (p, q))
        if r == apex:
            tris = [s for m, s in enumerate(tris) if m not in (i, j)]                   # two needles back to back
        else:
            tris[i], tris[j] = (p, apex, r), (apex, q, r)
        done += 1
    return np.asarray(tris, dtype=np.int64).reshape(-1, 3), done


def add_piece(m: PolyMesh, fid: str, tris: list[list[str]], flat: bool, sep: str = "/") -> list[str]:
    """Add connected triangles (vertex ids already in ``m``) as one polygon with its holes when they are flat and bounded by simple loops, else as numbered triangles. Returns the face ids."""
    if len(tris) > 1 and flat:
        inner = {(t[k], t[(k + 1) % 3]) for t in tris for k in range(3)}
        loops = _loops([e for e in inner if (e[1], e[0]) not in inner])
        if loops:
            a, b, c = (m.v[x] for x in tris[0])
            n = G.cross(G.sub(b, a), G.sub(c, a))
            outer = [k for k, lp in enumerate(loops) if G.dot(G.newell(m.points(lp)), n) > 0]
            rim = {x for lp in loops for x in lp}
            if len(outer) == 1 and all(x in rim for t in tris for x in t):
                m.face(fid, loops[outer[0]], [lp for k, lp in enumerate(loops) if k != outer[0]])
                m.remember(fid, tris)
                return [fid]
    if len(tris) == 1:
        m.face(fid, tris[0])
        return [fid]
    return [m.face("%s%s%d" % (fid, sep, k), t) for k, t in enumerate(tris)]


def name_result(a: PolyMesh, b: PolyMesh, vertices, triangles, operand: str) -> tuple[PolyMesh, dict[str, Any]]:
    """The Boolean result as a polygon mesh with lineage names, and the remap of every source face. ``b`` is already in ``a``'s space."""
    import numpy as np
    V, T = np.asarray(vertices, dtype=float), np.asarray(triangles, dtype=np.int64)
    P, N, owner = _source((a, b), np)
    size = float(np.abs(V).max()) if len(V) else 1.0
    eps = 1e-9 * max(size, 1e-300) + 1e-12
    prefix = _prefix(set(a.f), operand)
    label_of = lambda o: o[1] if o[0] == 0 else prefix + o[1]                          # noqa: E731
    A, B, C = V[T[:, 0]], V[T[:, 1]], V[T[:, 2]]
    nr = np.cross(B - A, C - A)
    ln = np.linalg.norm(nr, axis=1)
    unit = nr / np.maximum(ln, 1e-300)[:, None]
    mid = (A + B + C) / 3.0
    number: dict[str, int] = {}
    face = np.array([number.setdefault(label_of(o), len(number)) for o in owner], dtype=np.int64)
    labels = list(number)
    sole = _sole_owner(mid, unit, P, N, face, 50 * eps, np)
    todo = np.flatnonzero(sole == -2)
    # where several faces share the plane, four samples per triangle: the kernel may join triangles of two coplanar faces into one, and that has to be seen, not guessed from the middle alone
    samples = [mid] + [mid + 0.98 * (c - mid) for c in (A, B, C)]
    found = [_owners(s[todo], unit[todo], P, N, 50 * eps, np) for s in samples]
    names: list[str | None] = []
    join: dict[str, str] = {}

    def root(x: str) -> str:
        while join.get(x, x) != x:
            join[x] = join.get(join[x], join[x])
            x = join[x]
        return x
    names = [labels[k] if k >= 0 else None for k in sole.tolist()]
    for j, i in enumerate(todo.tolist()):
        got = [labels[face[h[j]]] for h in found if h[j] >= 0]
        names[i] = got[0] if got and found[0][j] >= 0 else None
        if names[i] is not None:
            for g in got[1:]:
                r, s = root(names[i]), root(g)
                if r != s:
                    lo, hi = (r, s) if number[r] < number[s] else (s, r)
                    join[hi] = lo
    names = [root(n) if n is not None else None for n in names]
    # -- vertices: the operands' own ids where they survive
    index: dict[tuple, str] = {}
    q = 1.0 / (4 * eps)
    for m, pre in ((b, prefix), (a, "")):                                              # the first body wins a shared position
        for vid in m.used_vertices():
            p = m.v[vid]
            index[tuple(int(round(c * q)) for c in p)] = pre + vid
    vname: list[str | None] = [None] * len(V)
    used: set[str] = set()
    for i, p in enumerate(V.tolist()):
        k = tuple(int(round(c * q)) for c in p)
        hit = index.get(k)
        if hit is None:
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    for dz in (-1, 0, 1):
                        hit = hit or index.get((k[0] + dx, k[1] + dy, k[2] + dz))
        if hit is not None and hit not in used:
            vname[i] = hit
            used.add(hit)
    around: dict[int, set[str]] = defaultdict(set)
    for t, n in zip(T.tolist(), names):
        for i in t:
            around[i].add(n or "?")
    fresh: dict[str, list[int]] = defaultdict(list)
    for i in range(len(V)):
        if vname[i] is None and i in around:
            fresh[_key(around[i])].append(i)
    ambiguous: list[str] = []
    for k, ids in fresh.items():
        head, n = "x~", 1
        while any(v.startswith(head + k) for v in used):                               # an earlier cut already made corners between faces of these names
            n += 1
            head = "x%d~" % n
        if len(ids) == 1:
            vname[ids[0]] = head + k
        else:
            for j, i in enumerate(sorted(ids, key=lambda i: tuple(V[i].tolist()))):
                vname[i] = "%s%s.%d" % (head, k, j)
                ambiguous.append(vname[i])                                             # type: ignore[arg-type]
    # -- pieces: connected triangles of one source face that lie in one plane
    edge: dict[tuple[int, int], int] = {}
    tl = T.tolist()
    for i, t in enumerate(tl):
        for k in range(3):
            edge[(t[k], t[(k + 1) % 3])] = i
    parent = list(range(len(tl)))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    beside: dict[int, set[str]] = defaultdict(set)
    planar_cos = 1 - 1e-9
    U = unit.tolist()
    for (p0, p1), i in edge.items():
        j = edge.get((p1, p0))
        if j is None:
            continue
        if names[i] is not None and names[i] == names[j] and sum(x * y for x, y in zip(U[i], U[j])) > planar_cos:
            parent[find(i)] = find(j)
    piece: dict[int, list[int]] = defaultdict(list)
    for i in range(len(tl)):
        piece[find(i)].append(i)
    for (p0, p1), i in edge.items():
        j = edge.get((p1, p0))
        if j is not None and find(i) != find(j):
            beside[find(i)].add(names[j] or "?")
    by_name: dict[str, list[int]] = defaultdict(list)
    for r in piece:
        by_name[names[r] or "?"].append(r)
    out = PolyMesh()
    for i, p in enumerate(V.tolist()):
        if i in around:
            out.vertex(vname[i], p)                                                    # type: ignore[arg-type]
    went: dict[str, list[str]] = defaultdict(list)
    unnamed = 0

    def emit(fid: str, tris: list[int], n: str) -> None:
        made = add_piece(out, fid, [[vname[c] for c in tl[i]] for i in tris], True)          # type: ignore[misc]
        went[n] += made
        if len(made) > 1:                                                              # not one simple polygon: its triangles have no name of their own
            ambiguous.extend(made)
    for n in sorted(by_name, key=lambda x: number.get(x, len(number))):
        roots = by_name[n]
        if n == "?":
            for r in sorted(roots):
                unnamed += len(piece[r])
                emit("?~%d" % unnamed, piece[r], n)
            continue
        if len(roots) == 1:
            emit(n, piece[roots[0]], n)
            continue
        groups: dict[str, list[int]] = defaultdict(list)
        for r in roots:
            groups[_key(beside[r])].append(r)
        for k, rs in sorted(groups.items()):
            if len(rs) == 1:
                emit("%s~%s" % (n, k), piece[rs[0]], n)
                continue
            rs.sort(key=lambda r: tuple(np.round(mid[piece[r]].mean(axis=0), 9).tolist()))
            for j, r in enumerate(rs):
                fid = "%s~%s.%d" % (n, k, j)
                ambiguous.append(fid)
                emit(fid, piece[r], n)
    remap = {fid: list(went.get(root(fid), [])) for fid in a.f}
    remap = {k: v for k, v in remap.items() if v != [k]}
    return out, {"faces": remap, "unresolved": None, "lineage": True, "ambiguous": ambiguous, "operand": operand, "prefix": prefix, "unnamed": unnamed}


def origin_of(el: str) -> str:
    """The source face behind a piece name: ``b4:side~1f0c.2/3`` gives ``b4:side``."""
    head = el.rsplit("/", 1)[0] if "~" in el and "/" in el.rsplit("~", 1)[-1] else el
    return head.rsplit("~", 1)[0] if "~" in head else head


def operand_of(el: str) -> str | None:
    """The operand body a face came from (``b4``), or None for the body's own face."""
    head, sep, _ = el.partition(":")
    head = head.split("'")[0]
    return head if sep and head[:1] == "b" and head[1:].isdigit() else None
