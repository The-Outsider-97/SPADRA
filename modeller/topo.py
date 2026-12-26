"""Topology references: durable pointers to a vertex, edge or face of a body, and what happens to them when the body is rebuilt.

Element ids come from the geometry's own construction (a box vertex is ``v1_0_2`` whatever the box's size), so a parameter change normally keeps every id and a
reference simply stays valid. When a *modifier* replaces faces it reports where each went (its remap); a reference follows that chain. Where an id disappears
without a remap (an edit that rebuilt the surface) the reference is **re-found by position** if exactly one element of the same kind lies within a tolerance of
where it was last seen, and is marked ``remapped``; if there is none or more than one it is marked ``lost`` and says why. A Boolean names every face of its result after
the face it came from (``lineage``), so a reference survives a cut, follows a face that was split only as far as the pieces can be told apart, and is lost when the face was cut away. A lost reference is never guessed:
whatever uses it (an anchor of a constraint, say) is refused with the reason, and the person can rebind it.
"""
from __future__ import annotations

import math
from typing import Any

from . import geom as G
from . import lineage as LN
from .errors import ModellerError, ModellerNotFound
from .model import Model
from .session import Session, op

KINDS = ("vertex", "edge", "face")


def _centre(mesh: G.PolyMesh, kind: str, el: str):
    if kind == "vertex":
        return tuple(mesh.v[el])
    if kind == "edge":
        a, b = el.split("|")
        return tuple((mesh.v[a][i] + mesh.v[b][i]) / 2 for i in range(3))
    return tuple(mesh.face_center(el))


def _exists(mesh: G.PolyMesh, kind: str, el: str) -> bool:
    if kind == "vertex":
        return el in mesh.v
    if kind == "edge":
        return el in mesh.edges()
    return el in mesh.f


def _candidates(mesh: G.PolyMesh, kind: str):
    if kind == "vertex":
        return list(mesh.v)
    if kind == "edge":
        return list(mesh.edges())
    return list(mesh.f)


def signature(mesh: G.PolyMesh, kind: str, el: str) -> dict[str, Any]:
    sig: dict[str, Any] = {"at": [round(c, 9) for c in _centre(mesh, kind, el)]}
    if kind == "face":
        sig["normal"] = [round(c, 6) for c in mesh.face_normal(el)]
        sig["area"] = round(mesh.face_area(el), 9)
    return sig


def _tolerance(mesh: G.PolyMesh) -> float:
    b = mesh.bounds()
    return 1e-3 * (G.length(G.sub(b[1], b[0])) if b else 1.0) + 1e-9


def _same_place(mesh: G.PolyMesh, kind: str, el: str, sig: dict, tol: float) -> bool:
    if math.dist(_centre(mesh, kind, el), tuple(sig["at"])) > tol:
        return False
    return kind != "face" or not sig.get("normal") or G.dot(mesh.face_normal(el), sig["normal"]) > 0.99


def _follow(model_refs_remaps: list, kind: str, el: str) -> tuple[list[str], str | None]:
    """Candidate ids after the modifiers' remaps (faces only), and a note if a step could not say. An empty list without a note means a Boolean cut the face away entirely."""
    cur = [el]
    note = None
    for mid, remap in model_refs_remaps:
        if kind == "face" and "faces" in remap:
            nxt: list[str] = []
            for f in cur:
                nxt += remap["faces"].get(f, [f])
            if not nxt and cur and not remap.get("lineage"):
                note = "%s replaced %s with nothing it can name" % (mid, el)
            cur = list(dict.fromkeys(nxt))
        if remap.get("unresolved"):
            note = remap["unresolved"]
    return cur, note


def resolve(model: Model, state: Any) -> dict[str, dict[str, Any]]:
    """Bring every reference up to date against the evaluated bodies; mutates the references (new element id and signature) and returns their status."""
    out: dict[str, dict[str, Any]] = {}
    for rid, ref in model.d["references"].items():
        bid, kind, el = ref["body"], ref["kind"], ref["element"]
        res = state.bodies.get(bid)
        st: dict[str, Any] = {"id": rid, "state": "ok", "note": None}
        if res is None or res.mesh is None:
            st.update(state="lost", note="body %s no longer exists" % bid)
            ref["state"] = "lost"
            out[rid] = st
            continue
        mesh = res.mesh
        tol = _tolerance(mesh)
        # a numbered name (one of several pieces nothing tells apart) can now belong to another piece: it is only trusted while the element is still where it was
        moved = LN.is_ambiguous(el) and _exists(mesh, kind, el) and not _same_place(mesh, kind, el, ref["sig"], tol)
        if _exists(mesh, kind, el) and not moved and not any(kind == "face" and el in rm.get("faces", {}) and rm["faces"][el] != [el] for _, rm in res.remaps):
            ref["sig"] = signature(mesh, kind, el)
            ref["state"] = "ok"
            out[rid] = st
            continue
        cands, note = _follow(res.remaps, kind, el)
        if kind == "face" and not cands and note is None:
            ref["state"] = "lost"
            st.update(state="lost", note="%s was cut away completely" % el, deleted=True)
            out[rid] = st
            continue
        cands = [c for c in cands if _exists(mesh, kind, c)]
        if moved:
            cands, note = [], "%s is one of several pieces that cannot be told apart, and it is no longer where it was" % el
        last = tuple(ref["sig"]["at"])
        if len(cands) > 1 and note is None:
            ref["state"] = "lost"
            st.update(state="lost", note="%s was split into %d pieces (%s%s): rebind to the one you mean" % (el, len(cands), ", ".join(cands[:6]), ", ..." if len(cands) > 6 else ""),
                      candidates=cands[:64])
            out[rid] = st
            continue
        if len(cands) == 1 and note is None:
            new = cands[0]
            st.update(state="remapped", note="followed the modifier that replaced %s" % el)
        else:
            near = [c for c in _candidates(mesh, kind) if math.dist(_centre(mesh, kind, c), last) <= tol]
            if kind == "face" and len(near) > 1:                                        # several faces share a centre only if they overlap: use the normal to tell them apart
                n0 = ref["sig"].get("normal")
                near = [c for c in near if n0 and G.dot(mesh.face_normal(c), n0) > 0.99] or near
            if len(near) == 1:
                new = near[0]
                st.update(state="remapped", note=(note + "; " if note else "") + "found again by position")
            else:
                ref["state"] = "lost"
                why = note or ("%s no longer exists and %s" % (el, "nothing is where it was" if not near else "%d elements are where it was" % len(near)))
                st.update(state="lost", note=why)
                out[rid] = st
                continue
        ref["element"], ref["sig"], ref["state"] = new, signature(mesh, kind, new), "remapped"
        st["element"] = new
        out[rid] = st
    return out


def position(model: Model, state: Any, rid: str) -> tuple[float, float, float]:
    """Where a reference currently is, in its body's object space. Raises, with the reason, if it is lost."""
    ref = model.d["references"].get(rid)
    if ref is None:
        raise ModellerNotFound("there is no reference %s" % rid)
    if ref.get("state") == "lost":
        raise ModellerError("reference %s (%s %s of %s) is lost: rebind it to another element" % (rid, ref["kind"], ref["element"], ref["body"]), details={"reference": rid})
    res = state.bodies.get(ref["body"])
    if res is None or not _exists(res.mesh, ref["kind"], ref["element"]):
        raise ModellerError("reference %s no longer points at anything" % rid, details={"reference": rid})
    return _centre(res.mesh, ref["kind"], ref["element"])


# ----------------------------------------------------------------------------------------------------------------- operations
@op("make_reference", "Add reference")
def make_reference(m: Model, a: dict, S: Session):
    kind, bid, el = a.get("kind"), a.get("body"), a.get("element")
    if kind not in KINDS:
        raise ModellerError("a reference is to a vertex, edge or face")
    m.body(bid)
    res = S.state.bodies.get(bid)
    if res is None or not _exists(res.mesh, kind, el):
        raise ModellerError("body %s has no %s %s" % (bid, kind, el), details={"body": bid, "element": el})
    rid = m.next_id("r")
    m.d["references"][rid] = {"id": rid, "kind": kind, "body": bid, "element": el, "sig": signature(res.mesh, kind, el), "state": "ok", "name": str(a.get("name") or "%s %s" % (kind, el))}
    return {"reference": rid}


@op("rebind_reference", "Rebind reference")
def rebind_reference(m: Model, a: dict, S: Session):
    ref = m.d["references"].get(a.get("id"))
    if ref is None:
        raise ModellerNotFound("there is no reference %s" % a.get("id"))
    res = S.state.bodies.get(ref["body"])
    el = a.get("element")
    if res is None or not _exists(res.mesh, ref["kind"], el):
        raise ModellerError("body %s has no %s %s" % (ref["body"], ref["kind"], el))
    ref["element"], ref["sig"], ref["state"] = el, signature(res.mesh, ref["kind"], el), "ok"
    return {"reference": ref["id"]}


@op("remove_reference", "Remove reference")
def remove_reference(m: Model, a: dict, S: Session):
    rid = a.get("id")
    if rid not in m.d["references"]:
        raise ModellerNotFound("there is no reference %s" % rid)
    for table in ("constraints", "dimensions"):
        for cid, rec in m.d[table].items():
            for slot in ("a", "b"):
                p = (rec.get(slot) or {}).get("point")
                if isinstance(p, dict) and p.get("ref") == rid:
                    raise ModellerError("%s %s anchors to this reference: remove it first" % (table[:-1], cid), details={"constraint": cid})
    del m.d["references"][rid]
    return {"removed": rid}


@op("references", "References", mutates=False)
def q_references(m: Model, a: dict, S: Session):
    status = S.state.refs or {}
    return {"items": [{**{k: v for k, v in r.items() if k != "sig"}, "status": status.get(rid, {"state": r.get("state", "ok"), "note": None})} for rid, r in m.d["references"].items()]}
