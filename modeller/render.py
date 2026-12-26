"""Derived viewport geometry: what the client draws. Always computed from the evaluated model, never stored as authoritative data."""
from __future__ import annotations

from typing import Any

from . import geom as G
from . import xform as X
from .model import Model


def body_payload(model: Model, bid: str, res, report: dict | None, *, detail: bool = True) -> dict[str, Any]:
    b = model.d["bodies"][bid]
    mesh = res.mesh
    out: dict[str, Any] = {"id": bid, "object": b["object"], "name": b["name"], "visible": b.get("visible", True), "steps": res.steps, "exact": res.exact,
                           "class": (report or {}).get("class"), "representation": (report or {}).get("representation"),
                           "colour": ((model.d.get("materials") or {}).get(b.get("material") or "") or {}).get("colour")}
    if report:
        out["report"] = {k: report.get(k) for k in ("class", "ok", "volume", "area", "open_edges", "non_manifold_edges", "components", "self_intersections", "volume_deviation",
                                                       "area_deviation", "representation", "analytic", "tolerance")}
        out["issues"] = report["issues"]
    if not detail or mesh is None:
        return out
    t = G.triangulate(mesh)
    face_ids = list(mesh.f)
    fi = {f: i for i, f in enumerate(face_ids)}
    index = {v: i for i, v in enumerate(t["vertex_ids"])}
    seen: set[str] = set()
    edges: list[int] = []
    for fid in mesh.f:
        for loop in mesh.loops(fid):
            for i, a in enumerate(loop):
                e = G.edge_id(a, loop[(i + 1) % len(loop)])
                if e not in seen:
                    seen.add(e)
                    edges.extend((index[a], index[loop[(i + 1) % len(loop)]]))
    out.update({"positions": [round(c, 9) for v in t["vertices"] for c in v], "indices": [i for tri in t["triangles"] for i in tri],
                "tri_faces": [fi[f] for f in t["triangle_faces"]], "face_ids": face_ids, "vertex_ids": t["vertex_ids"], "edges": edges,
                "bounds": mesh.bounds()})
    return out


def recovered(model: Model, o: dict) -> dict[str, Any] | None:
    """What is left of a recovered part's feature list: which body and step each feature is, which parameters size it, and whether it is switched on."""
    rec = (o.get("meta") or {}).get("reconstruction")
    if not isinstance(rec, dict) or not rec.get("features"):
        return None
    d, rows = model.d, []
    for f in rec["features"]:
        step = d["modifiers"].get(f["modifier"]) if f.get("modifier") else None
        if f["body"] not in d["bodies"] or (f.get("modifier") and step is None):
            continue                                                                   # deleted since, or baked into a mesh
        rows.append({"feature": f["feature"], "role": f["role"], "op": f["op"], "body": f["body"], "modifier": f.get("modifier"), "enabled": bool(step["enabled"]) if step else True,
                     "params": [model.d["params"][k]["name"] for k in _param_keys(model, f.get("params") or {})], "sketch": d["bodies"][f["body"]]["base"]["kind"] in ("sketch_extrude", "sketch_revolve"),
                     "from": ((o["meta"].get("sketch_sources") or {}).get(f["body"]) or {}).get("sketch_name")})
    return {"state": rec.get("state"), "validated": bool(rec.get("validated")), "override": rec.get("override"), "features": rows} if rows else None


def _param_keys(model: Model, names: dict) -> list[str]:
    from . import params as PM
    keys = [PM.key_of(n, "document", None) for n in names.values()]
    return [k for k in keys if k in model.d["params"]]


def scene(model: Model, state, *, detail: bool = True) -> dict[str, Any]:
    d = model.d
    objs = []
    for oid, o in d["objects"].items():
        objs.append({"id": oid, "name": o["name"], "parent": o["parent"], "visible": o["visible"], "locked": o["locked"], "category": o["category"], "material": o["material"],
                     "colour": (d["materials"].get(o["material"]) or {}).get("colour") if o["material"] else None, "bodies": list(o["bodies"]), "matrix": X.flat(X.world(d["objects"], oid)), "transform": o["transform"], "group": o.get("group"), "profile_source": (o.get("meta") or {}).get("profile_source"),
                     "recovered": recovered(model, o)})
    bodies = [body_payload(model, bid, res, state.reports.get(bid), detail=detail) for bid, res in state.bodies.items()]
    return {"revision": d["revision"], "name": d["name"], "unit": d["unit"], "objects": objs, "bodies": bodies, "view": d["view"]}
