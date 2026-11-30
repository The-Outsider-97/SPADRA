"""Operations on B-rep bodies: create (a primitive, an extruded or a revolved profile), fillet and chamfer straight edges exactly, and report the topology with exact
area and volume."""
from __future__ import annotations

from . import brep as BR
from . import geom as G
from .errors import ModellerError
from .model import Model, finite
from .modifiers import BASES
from .ops import _args_for, _req, _vec
from .session import Session, op

SHAPES = ("box", "cylinder", "cone", "sphere", "torus")


def _brep(m: Model, bid: str) -> tuple[dict, BR.Brep]:
    b = m.body(bid)
    if b["base"]["kind"] != "brep":
        raise ModellerError("this body is a %s, not a B-rep solid" % b["base"]["kind"], details={"body": bid})
    return b, BR.Brep(b["base"]["brep"])


def _size(a: dict, key: str, default=None) -> float:
    v = a.get(key, default)
    if v is None:
        raise ModellerError("'%s' is required" % key)
    return finite(v, key)


@op("create_brep", "Create B-rep solid")
def create_brep(m: Model, a: dict, S: Session):
    method = a.get("method", "primitive")
    if method == "primitive":
        shape, size = str(_req(a, "shape")), a.get("size") or {}
        if shape not in SHAPES:
            raise ModellerError("unknown shape %r (use %s)" % (shape, ", ".join(SHAPES)))
        sz = {k: finite(v, k) for k, v in size.items()}
        need = {"box": ("width", "depth", "height"), "cylinder": ("radius", "height"), "cone": ("radius", "height"), "sphere": ("radius",), "torus": ("major", "minor")}[shape]
        missing = [k for k in need if k not in sz]
        if missing:
            raise ModellerError("a %s needs %s" % (shape, ", ".join(missing)))
        br = {"box": lambda: BR.box(sz["width"], sz["depth"], sz["height"]), "cylinder": lambda: BR.cylinder(sz["radius"], sz["height"]),
              "cone": lambda: BR.cone(sz["radius"], sz.get("radius_top", 0.0), sz["height"]), "sphere": lambda: BR.sphere(sz["radius"]),
              "torus": lambda: BR.torus(sz["major"], sz["minor"])}[shape]()
    elif method == "extrude":
        br = BR.extrude(_req(a, "outline"), a.get("holes"), _size(a, "height"))
    elif method == "revolve":
        br = BR.revolve(_req(a, "profile"), _size(a, "angle", 360))
    else:
        raise ModellerError("unknown method %r (use primitive, extrude or revolve)" % method)
    rep = BR.validate(br)
    if not rep["ok"]:
        raise ModellerError("that solid is not valid: %s" % "; ".join(rep["errors"][:3]))
    given = {"segments": a["segments"]} if a.get("segments") is not None else {}
    oid = a.get("object") or m.add_object(str(a.get("name") or "B-rep solid"), parent=a.get("parent"), transform=({"pos": _vec(a, "position")} if a.get("position") else None))
    BR.to_mesh(br, int(given.get("segments", 48)))                             # refuses a bad sampling before anything is stored
    bid = m.add_body(oid, {"kind": "brep", "brep": br.to_dict(), "args": _args_for(BASES["brep"]["args"], given)}, name=str(a.get("body_name") or "B-rep solid"))
    return {"object": oid, "body": bid, "faces": len(br.f), "edges": len(br.e), "vertices": rep["vertices"], "euler": rep["euler"], "genus": rep["genus"]}


def _round(m: Model, a: dict, mode: str):
    b, br = _brep(m, _req(a, "body"))
    if a.get("edges"):
        edges = [str(e) for e in a["edges"]]
    elif a.get("faces"):
        edges = BR.edges_between(br, a["faces"])
    else:
        raise ModellerError("name the edges (their ids from brep_info) or the faces that meet at them")
    size = finite(_req(a, "size"), "size")
    out, rep = BR.round_edges(br, edges, mode, size)
    b["base"]["brep"] = out.to_dict()
    return {"body": b["id"], "edges": edges, "rounded": len(rep), "new_faces": [r["new_faces"][0] for r in rep], "details": rep}


@op("brep_fillet", "Fillet B-rep edges")
def brep_fillet(m: Model, a: dict, S: Session):
    """Round straight edges between two planar faces with an exact cylindrical face of radius ``size`` (see ``brep.round_edge`` for what is refused and why)."""
    return _round(m, a, "fillet")


@op("brep_chamfer", "Chamfer B-rep edges")
def brep_chamfer(m: Model, a: dict, S: Session):
    """Cut straight edges between two planar faces with an exact flat face, ``size`` along each face."""
    return _round(m, a, "chamfer")


@op("brep_info", "B-rep information", mutates=False)
def brep_info(m: Model, a: dict, S: Session):
    b, br = _brep(m, _req(a, "body"))
    rep = BR.validate(br)
    uses = br.edge_faces()
    edges = []
    for eid, e in br.e.items():
        c = e["curve"]
        length = G.length(G.sub(br.v[e["v"][1]], br.v[e["v"][0]])) if c["t"] == "line" else c["r"] * (c["a1"] - c["a0"])
        edges.append({"id": eid, "type": c["t"], "length": length, "faces": [f for f, _ in uses.get(eid, [])]})
    faces = [{"id": fid, "surface": f["surface"]["t"], "boundaries": len(f["loops"]), "edges": [e for lp in f["loops"] for e, _ in lp]} for fid, f in br.f.items()]
    props = BR.properties(br) if rep["ok"] else None
    return {"body": b["id"], "valid": rep["ok"], "errors": rep["errors"], "vertices": rep["vertices"], "euler": rep["euler"], "genus": rep["genus"], "shells": rep["shells"],
            "area": props["area"] if props else None, "volume": props["volume"] if props else None, "edges": edges, "faces": faces,
            "note": "area and volume are computed from the surface formulas, not from the sampled mesh"}
