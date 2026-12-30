"""Modeller's commands: the single vocabulary every edit uses, whether it comes from a click, the HTTP API or a SLAI proposal.

Each handler receives the *working copy* of the model and edits it; ``session.Session.run`` re-evaluates and validates the result and either commits it or
restores the previous model. Handlers therefore only have to be correct about what they change; they never need to undo their own work. Read-only
handlers (queries) are registered with ``mutates=False``.

Numeric arguments accept a number, a formula string, or ``{"expr": "..."}``; a formula binds the argument to the model's parameters.
"""
from __future__ import annotations

import math
from copy import deepcopy
from typing import Any

from . import construct as C
from . import geom as G
from . import modifiers as M
from . import params as PM
from . import render as RN
from . import xform as X
from .errors import ModellerError, ModellerNotFound
from .model import Model, is_expr, finite
from .session import Session, op


# ------------------------------------------------------------------------------------------------------------ arguments
def val(v: Any) -> Any:
    """A literal stays a literal; a string becomes a formula binding."""
    if isinstance(v, str):
        return {"expr": v}
    if isinstance(v, dict):
        if is_expr(v):
            return {"expr": v["expr"]}
        raise ModellerError("a value is a number, a formula string or {\"expr\": \"...\"}")
    if isinstance(v, (list, tuple)):
        return [val(x) for x in v]
    return v


def _vec(a: dict, k: str, default=None):
    v = a.get(k, default)
    if v is None:
        return None
    if not isinstance(v, (list, tuple)) or len(v) != 3:
        raise ModellerError("'%s' must be three numbers [x, y, z]" % k)
    return [finite(x, k) for x in v]


def _req(a: dict, k: str):
    if k not in a or a[k] is None:
        raise ModellerError("'%s' is required" % k)
    return a[k]


def _name(a: dict, key: str, default: str) -> str:
    """The name a request gives, or the default when it gives none."""
    v = a.get(key)
    if v is None or v == "":
        return default
    if not isinstance(v, str):
        raise ModellerError("'%s' must be a text" % key, details={"parameter": key, "actual": type(v).__name__})
    return v


def _set_fields(entity: dict, a: dict, keys: tuple[str, ...]) -> None:
    """Write the plain properties of an object or a body. They are saved with the model, so a value of another kind is refused here instead of being found on the next open."""
    for k in keys:
        if k not in a:
            continue
        v = a[k]
        if k in ("visible", "locked"):
            if not isinstance(v, bool):
                raise ModellerError("'%s' is true or false" % k, details={"parameter": k, "actual": type(v).__name__})
        elif not isinstance(v, str) and (v is not None or k in ("name", "category")):
            raise ModellerError("'%s' must be a text" % k, details={"parameter": k, "actual": type(v).__name__})
        entity[k] = v


def _placement(a: dict) -> dict:
    """The object transform a creation request asks for: a ``position`` and ``rotation`` (degrees about x, y, z), or a construction-plane ``frame``
    {origin, u, n} (the plane's first axis and its normal): the shape is placed at ``origin`` with its x along ``u`` and its z along ``n``."""
    t: dict = {}
    fr = a.get("frame")
    if fr is not None:
        if a.get("position") is not None or a.get("rotation") is not None:
            raise ModellerError("give either a 'frame' or a 'position' and 'rotation', not both")
        if not isinstance(fr, dict):
            raise ModellerError("'frame' is {origin, u, n}: the plane's origin, its first axis and its normal")
        try:
            t["pos"] = _vec(fr, "origin")
            t["rot"] = X.euler_from_axes(_vec(fr, "u"), _vec(fr, "n"))
        except (TypeError, ValueError) as e:
            raise ModellerError("the construction plane is not valid: %s" % e)
        if t["pos"] is None:
            raise ModellerError("a frame needs an origin")
        return t
    if a.get("position") is not None:
        t["pos"] = _vec(a, "position")
    if a.get("rotation") is not None:
        t["rot"] = _vec(a, "rotation")
    return t


LITERAL_TYPES = ("choice", "text", "faces", "ids", "points", "body", "offsets")


SCALAR_TYPES = ("length", "position", "angle", "number", "integer")


def _scalar(name: str, typ: str, v: Any, default: Any) -> Any:
    """A size is a finite number or a formula. A tick, a list or not-a-number is refused here by name, before anything is built from it."""
    if typ in SCALAR_TYPES and not M.is_expr(v) and not (v is None and default is None) and (isinstance(v, bool) or not isinstance(v, (int, float)) or not abs(v) < 1e12):
        raise ModellerError("'%s' must be a finite number or a formula" % name, details={"arg": name})
    return v


def _args_for(kind_args: dict, given: dict | None) -> dict:
    out = {}
    for k, v in (given or {}).items():
        if k not in kind_args:
            raise ModellerError("unknown argument %r (known: %s)" % (k, ", ".join(sorted(kind_args))))
        typ, default = kind_args[k]
        out[k] = v if (typ in LITERAL_TYPES or typ.startswith("choice")) else _scalar(k, typ, val(v), default)      # a choice, a name or an id is never a formula
    return out


# ---------------------------------------------------------------------------------------------------------------- objects
@op("new_object", "New object")
def new_object(m: Model, a: dict, S: Session):
    t = {}
    for k, key in (("position", "pos"), ("rotation", "rot"), ("scale", "scale")):
        if a.get(k) is not None:
            t[key] = _vec(a, k)
    if "scale" in t and any(abs(x) < 1e-9 for x in t["scale"]):
        raise ModellerError("a scale cannot be zero")
    oid = m.add_object(_name(a, "name", "Object"), parent=a.get("parent"), transform=t, category=a.get("category") or "generic")
    return {"object": oid}


def _body_args(kind: str, given: dict | None) -> dict:
    reg = G.PRIMITIVES.get(kind, {}).get("args")
    if reg is None:
        raise ModellerError("unknown primitive %r" % kind, details={"known": sorted(G.PRIMITIVES)})
    return _args_for(reg, given)


@op("create_primitive", "Create primitive")
def create_primitive(m: Model, a: dict, S: Session):
    kind = _req(a, "kind")
    args = _body_args(kind, a.get("args"))
    oid = a.get("object")
    if oid is None:
        t = _placement(a)
        oid = m.add_object(_name(a, "name", G.PRIMITIVES[kind]["label"]), parent=a.get("parent"), transform=t, category=a.get("category") or "generic")
    else:
        m.object(oid)
    bid = m.add_body(oid, {"kind": kind, "args": args}, name=_name(a, "body_name", G.PRIMITIVES[kind]["label"]))
    return {"object": oid, "body": bid}


@op("create_mesh", "Create polygon mesh")
def create_mesh(m: Model, a: dict, S: Session):
    verts, faces = _req(a, "vertices"), _req(a, "faces")
    if not isinstance(verts, list) or not isinstance(faces, list) or len(verts) > 200_000 or len(faces) > 200_000:
        raise ModellerError("a mesh is a list of vertices and a list of faces (up to 200,000 each)")
    pm = G.PolyMesh()
    for i, p in enumerate(verts):
        if not isinstance(p, (list, tuple)) or len(p) != 3:
            raise ModellerError("vertex %d must be [x, y, z]" % i)
        pm.vertex("v%d" % i, [finite(c, "vertex %d" % i) for c in p])
    for i, f in enumerate(faces):
        if not isinstance(f, (list, tuple)) or any(not isinstance(k, int) or isinstance(k, bool) or not 0 <= k < len(verts) for k in f):
            raise ModellerError("face %d must list vertex numbers that exist" % i, details={"face": i})
        pm.face("f%d" % i, ["v%d" % k for k in f])
    oid = a.get("object") or m.add_object(_name(a, "name", "Mesh"), parent=a.get("parent"), transform=({"pos": _vec(a, "position")} if a.get("position") else None))
    bid = m.add_body(oid, {"kind": "mesh", "mesh": pm.to_dict()}, name=_name(a, "body_name", "Mesh"))
    return {"object": oid, "body": bid}


@op("create_profile_body", "Create from profile")
def create_profile_body(m: Model, a: dict, S: Session):
    profile = _req(a, "profile")
    C.profile_mesh(profile)                                                  # validates the rings and the plane
    oid = a.get("object") or m.add_object(_name(a, "name", "Extrusion"), parent=a.get("parent"), transform=({"pos": _vec(a, "position")} if a.get("position") else None))
    bid = m.add_body(oid, {"kind": "profile", "profile": deepcopy(profile)}, name=_name(a, "body_name", "Profile"))
    out = {"object": oid, "body": bid}
    if a.get("extrude") is not None:
        out["modifier"] = m.add_modifier(bid, "extrude", {"distance": val(a["extrude"])}, name="Extrude")
    return out


@op("create_loft", "Create loft")
def create_loft(m: Model, a: dict, S: Session):
    secs = _req(a, "sections")
    C.loft(secs)                                                             # validates
    oid = a.get("object") or m.add_object(_name(a, "name", "Loft"), parent=a.get("parent"))
    bid = m.add_body(oid, {"kind": "loft", "sections": deepcopy(secs), "args": _args_for(M.BASES["loft"]["args"], a.get("args"))}, name=_name(a, "body_name", "Loft"))
    return {"object": oid, "body": bid}


@op("create_sweep", "Create sweep")
def create_sweep(m: Model, a: dict, S: Session):
    prof, path = _req(a, "profile"), _req(a, "path")
    C.sweep(prof, path)
    oid = a.get("object") or m.add_object(_name(a, "name", "Sweep"), parent=a.get("parent"))
    bid = m.add_body(oid, {"kind": "sweep", "profile": deepcopy(prof), "path": deepcopy(path), "args": _args_for(M.BASES["sweep"]["args"], a.get("args"))},
                     name=_name(a, "body_name", "Sweep"))
    return {"object": oid, "body": bid}


@op("set_dimension", "Change dimension")
def set_dimension(m: Model, a: dict, S: Session):
    b = m.body(_req(a, "body"))
    kind = b["base"]["kind"]
    reg = G.PRIMITIVES.get(kind, {}).get("args") or M.BASES.get(kind, {}).get("args")
    if not reg:
        raise ModellerError("a %s has no dimensions to change" % kind)
    name = _req(a, "name")
    if name not in reg:
        raise ModellerError("a %s has no dimension %r (it has: %s)" % (kind, name, ", ".join(sorted(reg))))
    b["base"].setdefault("args", {})[name] = _scalar(name, reg[name][0], val(_req(a, "value")), reg[name][1])
    return {"body": b["id"], "name": name}


@op("set_transform", "Transform object")
def set_transform(m: Model, a: dict, S: Session):
    o = m.object(_req(a, "object"))
    if o["locked"] and not a.get("force"):
        raise ModellerError("%s is locked: unlock it first" % o["name"], details={"object": o["id"], "locked": True})
    t = o["transform"]
    if a.get("position") is not None:
        t["pos"] = _vec(a, "position")
    if a.get("rotation") is not None:
        t["rot"] = _vec(a, "rotation")
    if a.get("scale") is not None:
        sc = _vec(a, "scale")
        if any(abs(x) < 1e-9 for x in sc):
            raise ModellerError("a scale cannot be zero")
        t["scale"] = sc
    if a.get("delta") is not None:
        d = _vec(a, "delta")
        t["pos"] = [t["pos"][i] + d[i] for i in range(3)]
    return {"object": o["id"]}


@op("move_objects", "Move objects")
def move_objects(m: Model, a: dict, S: Session):
    """Move whole objects by one displacement given in world coordinates: what dragging them with the pointer sends. All of them move or none does (a locked object
    refuses the lot, naming it), and the move is one undo step. An object whose parent is also in the list follows the parent, so it is not moved twice; an object
    inside a turned or scaled parent is moved by the displacement as that parent sees it."""
    ids = a.get("objects")
    if not isinstance(ids, (list, tuple)) or not ids or not all(isinstance(i, str) for i in ids):
        raise ModellerError("'objects' must list at least one object id")
    delta = _vec(a, "delta")
    if delta is None:
        raise ModellerError("'delta' is required: the world displacement [x, y, z]")
    chosen = list(dict.fromkeys(ids))
    objects = [m.object(i) for i in chosen]
    if not a.get("force"):
        locked = [o for o in objects if o["locked"]]
        if locked:
            names = ", ".join(o["name"] for o in locked)
            raise ModellerError("%s %s locked: unlock %s first" % (names, "is" if len(locked) == 1 else "are", "it" if len(locked) == 1 else "them"),
                                details={"locked": [o["id"] for o in locked]})
    picked, moved = set(chosen), 0
    for o in objects:
        up, follows = o["parent"], False
        while up is not None:                                                  # an ancestor that is moved too carries this object along
            if up in picked:
                follows = True
                break
            up = m.d["objects"][up]["parent"]
        if follows:
            continue
        local = list(delta)
        if o["parent"] is not None:                                            # the displacement as the parent's own axes see it (a direction: no translation)
            try:
                inv = X.invert_affine(X.world(m.d["objects"], o["parent"]))
            except ValueError as exc:
                raise ModellerError("%s sits in a parent that is scaled flat, so a move cannot be carried into it" % o["name"]) from exc
            local = [sum(inv[i][j] * delta[j] for j in range(3)) for i in range(3)]
        pos = o["transform"]["pos"]
        o["transform"]["pos"] = [pos[i] + local[i] for i in range(3)]
        moved += 1
    return {"moved": moved, "objects": chosen}


@op("define_material", "Define material")
def define_material(m: Model, a: dict, S: Session):
    """Name a material and give it a display colour (``#rrggbb``). Objects and bodies point at a material by name (``set_object``, ``set_body``); the viewer paints
    them in its colour. Optional, used by the game export: ``opacity`` (0 to 1, default 1) and ``emissive`` (``#rrggbb``, a colour the material glows with)."""
    name = str(_req(a, "name")).strip()
    colour = str(_req(a, "colour")).strip()

    def hexed(c: str) -> str:
        if len(c) != 7 or c[0] != "#" or any(x not in "0123456789abcdefABCDEF" for x in c[1:]):
            raise ModellerError("a colour is written #rrggbb, for example #F4B400")
        return c.upper()
    if not name or len(name) > 80:
        raise ModellerError("a material needs a name of 1 to 80 characters")
    spec: dict[str, Any] = {"colour": hexed(colour)}
    if a.get("opacity") is not None:
        opacity = finite(a["opacity"], "opacity")
        if not 0.0 <= opacity <= 1.0:
            raise ModellerError("opacity is between 0 (invisible) and 1 (solid)")
        if opacity != 1.0:
            spec["opacity"] = opacity
    if a.get("emissive") is not None:
        spec["emissive"] = hexed(str(a["emissive"]).strip())
    if name not in m.d["materials"] and len(m.d["materials"]) >= 200:
        raise ModellerError("a model holds at most 200 materials")
    m.d["materials"][name] = spec
    return {"material": name}


@op("set_object", "Edit object")
def set_object(m: Model, a: dict, S: Session):
    o = m.object(_req(a, "object"))
    _set_fields(o, a, ("name", "category", "material", "visible", "locked", "group"))
    if "parent" in a:
        par = a["parent"]
        if par is not None:
            m.object(par)
            if par == o["id"] or par in m.descendants(o["id"]):
                raise ModellerError("an object cannot be placed inside itself or inside something that is inside it")
        o["parent"] = par
    return {"object": o["id"]}


@op("set_body", "Edit body")
def set_body(m: Model, a: dict, S: Session):
    b = m.body(_req(a, "body"))
    _set_fields(b, a, ("name", "visible", "material"))
    return {"body": b["id"]}


def _guard_removal(m: Model, bids: list[str]) -> None:
    """Refuse to remove bodies that something else still depends on: a void's cutter, a modifier operand, or the source of a linked copy."""
    gone = set(bids)
    for v in list(m.d["voids"].values()):
        if v["cutter"] in gone and not set(v["targets"]) <= gone:
            raise ModellerError("body %s cuts a void in other bodies: remove the void first" % v["cutter"], details={"void": v["id"]})
    for mod in m.d["modifiers"].values():
        if mod["body"] in gone:
            continue
        for k, val_ in mod["args"].items():
            if isinstance(val_, str) and val_ in gone:
                raise ModellerError("modifier %s of body %s uses body %s: remove or change it first" % (mod["id"], mod["body"], val_), details={"modifier": mod["id"]})
    from .meshedit import link_users
    users = link_users(m, bids)
    if users:
        raise ModellerError("body %s has linked copies (%s): make them unique or delete them first" % (", ".join(sorted(gone & {b["base"].get("source") for b in m.d["bodies"].values()})),
                                                                                                 ", ".join(users)), details={"linked": users})


@op("delete_object", "Delete object")
def delete_object(m: Model, a: dict, S: Session):
    oid = _req(a, "object")
    m.object(oid)
    branch = [oid] + m.descendants(oid)
    from .solver import refs
    for table in ("constraints", "dimensions"):
        for cid, rec in m.d[table].items():
            if refs(rec) & set(branch):
                raise ModellerError("%s %s refers to this object: remove it first" % ("constraint" if table == "constraints" else "dimension", cid), details={"constraint": cid})
    _guard_removal(m, [b for o in branch for b in m.d["objects"][o]["bodies"]])
    return {"removed": m.remove_object(oid)}


@op("delete_body", "Delete body")
def delete_body(m: Model, a: dict, S: Session):
    bid = _req(a, "body")
    m.body(bid)
    _guard_removal(m, [bid])
    m.remove_body(bid)
    return {"removed": bid}


@op("duplicate_object", "Duplicate object")
def duplicate_object(m: Model, a: dict, S: Session):
    src = m.object(_req(a, "object"))
    mapping: dict[str, str] = {}

    def clone(oid: str, parent: str | None) -> str:
        o = m.d["objects"][oid]
        new = m.add_object(o["name"] + (" copy" if oid == src["id"] else ""), parent=parent, transform=deepcopy(o["transform"]), category=o["category"])
        m.d["objects"][new].update({"material": o["material"], "meta": deepcopy(o["meta"]), "visible": o["visible"]})
        mapping[oid] = new
        for bid in o["bodies"]:
            b = m.d["bodies"][bid]
            nb = m.add_body(new, deepcopy(b["base"]), name=b["name"])
            m.d["bodies"][nb]["material"] = b["material"]
            for field in ("visible", "source_definition", "pins"):
                if field in b:
                    m.body(nb)[field] = deepcopy(b[field])
            mapping[bid] = nb
            for mid in b["stack"]:
                mod = m.d["modifiers"][mid]
                nm = m.add_modifier(nb, mod["kind"], mod["args"], name=mod["name"])
                m.d["modifiers"][nm]["enabled"] = mod["enabled"]
                mapping[mid] = nm
        for child in [k for k, v in m.d["objects"].items() if v["parent"] == oid and k not in mapping.values()]:
            clone(child, new)
        return new
    new = clone(src["id"], src["parent"])
    if a.get("offset") is not None:
        d = _vec(a, "offset")
        t = m.d["objects"][new]["transform"]
        t["pos"] = [t["pos"][i] + d[i] for i in range(3)]
    # operands that pointed inside the copied branch point at the copies
    for old, nw in mapping.items():
        if nw in m.d["modifiers"]:
            for k, v in m.d["modifiers"][nw]["args"].items():
                if isinstance(v, str) and v in mapping:
                    m.d["modifiers"][nw]["args"][k] = mapping[v]
    return {"object": new, "map": mapping}


# -------------------------------------------------------------------------------------------------------------- modifiers
@op("add_modifier", "Add modifier")
def add_modifier(m: Model, a: dict, S: Session):
    kind = _req(a, "kind")
    spec = M.MODIFIERS.get(kind)
    if spec is None:
        raise ModellerError("unknown modifier %r" % kind, details={"known": sorted(M.MODIFIERS)})
    mid = m.add_modifier(_req(a, "body"), kind, _args_for(spec["args"], a.get("args")), name=a.get("name") or spec["label"], index=a.get("index"))
    return {"modifier": mid}


@op("edit_modifier", "Edit modifier")
def edit_modifier(m: Model, a: dict, S: Session):
    mod = m.modifier(_req(a, "modifier"))
    spec = M.MODIFIERS[mod["kind"]]
    for k, v in _args_for(spec["args"], a.get("args")).items():
        mod["args"][k] = v
    for k in ("name", "enabled"):
        if k in a:
            mod[k] = a[k]
    return {"modifier": mod["id"]}


@op("move_modifier", "Reorder modifier")
def move_modifier(m: Model, a: dict, S: Session):
    mod = m.modifier(_req(a, "modifier"))
    stack = m.body(mod["body"])["stack"]
    i = int(_req(a, "index"))
    if not 0 <= i < len(stack):
        raise ModellerError("the stack has positions 0 to %d" % (len(stack) - 1))
    stack.remove(mod["id"])
    stack.insert(i, mod["id"])
    return {"modifier": mod["id"], "index": i}


@op("duplicate_modifier", "Duplicate modifier")
def duplicate_modifier(m: Model, a: dict, S: Session):
    mod = m.modifier(_req(a, "modifier"))
    stack = m.body(mod["body"])["stack"]
    nm = m.add_modifier(mod["body"], mod["kind"], mod["args"], name=mod["name"] + " copy", index=stack.index(mod["id"]) + 1)
    return {"modifier": nm}


@op("remove_modifier", "Remove modifier")
def remove_modifier(m: Model, a: dict, S: Session):
    mid = _req(a, "modifier")
    m.modifier(mid)
    m.remove_modifier(mid)
    return {"removed": mid}


# ------------------------------------------------------------------------------------------------------------- parameters
@op("define_param", "Add parameter")
def define_param(m: Model, a: dict, S: Session):
    key = PM.define(m, _req(a, "name"), _req(a, "type"), value=a.get("value"), expression=a.get("expression"), scope=a.get("scope", "document"), owner=a.get("owner"),
                    min=a.get("min"), max=a.get("max"), description=a.get("description", ""), group=a.get("group", ""), read_only=bool(a.get("read_only")), rule=a.get("rule"))
    return {"key": key}


@op("set_param", "Change parameter")
def set_param(m: Model, a: dict, S: Session):
    key = _req(a, "key")
    if "expression" in a and a["expression"] is not None:
        PM.set_expression(m, key, a["expression"])
    else:
        PM.set_value(m, key, _req(a, "value"))
    for k in ("description", "group", "min", "max"):
        if k in a:
            m.d["params"][key][k] = a[k]
    return {"key": key}


@op("rename_param", "Rename parameter")
def rename_param(m: Model, a: dict, S: Session):
    return {"key": PM.rename(m, _req(a, "key"), _req(a, "name"))}


@op("delete_param", "Delete parameter")
def delete_param(m: Model, a: dict, S: Session):
    PM.delete(m, _req(a, "key"))
    return {"removed": a["key"]}


@op("bind", "Bind to formula")
def bind(m: Model, a: dict, S: Session):
    """Bind (or unbind with a number) one argument of a body's base shape or of a modifier."""
    owner = _req(a, "owner")
    arg = _req(a, "arg")
    if owner in m.d["modifiers"]:
        reg = M.MODIFIERS[m.d["modifiers"][owner]["kind"]]["args"]
        target = m.d["modifiers"][owner]["args"]
    elif owner in m.d["bodies"]:
        base = m.d["bodies"][owner]["base"]
        reg = G.PRIMITIVES.get(base["kind"], {}).get("args") or M.BASES.get(base["kind"], {}).get("args") or {}
        target = base.setdefault("args", {})
    else:
        raise ModellerNotFound("there is no body or modifier %s" % owner)
    if arg not in reg:
        raise ModellerError("%s has no argument %r (it has: %s)" % (owner, arg, ", ".join(sorted(reg))))
    t = reg[arg][0]
    if t in ("choice", "text", "faces", "ids", "points", "body", "offsets") or t.startswith("choice:"):
        raise ModellerError("%r is not a numeric argument; it cannot be bound to a formula" % arg)
    target[arg] = val(_req(a, "value"))
    return {"owner": owner, "arg": arg}


@op("set_color_rule", "Colour rule")
def set_color_rule(m: Model, a: dict, S: Session):
    key = PM.define(m, _req(a, "name"), "color", value=a.get("value", "#808080"), rule=_req(a, "rule"), scope=a.get("scope", "document"), owner=a.get("owner"))
    return {"key": key}


# ------------------------------------------------------------------------------------------------------------------ voids
@op("add_void", "Add void")
def add_void(m: Model, a: dict, S: Session):
    cutter, targets = _req(a, "cutter"), list(_req(a, "targets"))
    m.body(cutter)
    for t in targets:
        m.body(t)
        if t == cutter:
            raise ModellerError("a body cannot cut a void in itself")
    if not targets:
        raise ModellerError("name at least one body the void may cut")
    vid = m.next_id("v")
    m.d["voids"][vid] = {"id": vid, "cutter": cutter, "targets": targets, "enabled": True}
    return {"void": vid}


@op("edit_void", "Edit void")
def edit_void(m: Model, a: dict, S: Session):
    v = m.d["voids"].get(_req(a, "void"))
    if v is None:
        raise ModellerNotFound("there is no void %s" % a["void"])
    if "targets" in a:
        for t in a["targets"]:
            m.body(t)
        v["targets"] = list(a["targets"])
    if "enabled" in a:
        v["enabled"] = bool(a["enabled"])
    return {"void": v["id"]}


@op("remove_void", "Detach void")
def remove_void(m: Model, a: dict, S: Session):
    if _req(a, "void") not in m.d["voids"]:
        raise ModellerNotFound("there is no void %s" % a["void"])
    del m.d["voids"][a["void"]]
    return {"removed": a["void"]}


# -------------------------------------------------------------------------------------------------------------- model-level
@op("set_model", "Edit model")
def set_model(m: Model, a: dict, S: Session):
    if "name" in a:
        m.d["name"] = _name(a, "name", "Model")[:120]
    if "tolerance" in a:
        t = finite(a["tolerance"], "tolerance")
        if not 1e-12 <= t <= 1.0:
            raise ModellerError("the tolerance is between 1e-12 and 1")
        m.d["tolerance"] = t
    if "view" in a and isinstance(a["view"], dict):
        m.d["view"].update({k: v for k, v in a["view"].items() if k in ("grid", "snap", "layout", "snap_kinds")})
    return {}


# ---------------------------------------------------------------------------------------------------------------- queries
@op("scene", "Scene", mutates=False)
def q_scene(m: Model, a: dict, S: Session):
    return RN.scene(m, S.state, detail=bool(a.get("detail", True)))


@op("params", "Parameters", mutates=False)
def q_params(m: Model, a: dict, S: Session):
    return {"parameters": PM.table(m, S.state.ev), "types": list(PM.TYPES), "scopes": list(PM.SCOPES)}


@op("diagnostics", "Diagnostics", mutates=False)
def q_diag(m: Model, a: dict, S: Session):
    return {"bodies": {bid: {k: v for k, v in rep.items() if k != "bounds"} for bid, rep in S.state.reports.items()}}


@op("catalog", "Catalogue", mutates=False)
def q_catalog(m: Model, a: dict, S: Session):
    return {"primitives": {k: {"label": v["label"], "args": [{"name": n, "type": t, "default": d} for n, (t, d) in v["args"].items()]} for k, v in G.PRIMITIVES.items()},
            "polyhedra": list(G.POLYHEDRA), "modifiers": M.catalog(), "bases": {k: v["label"] for k, v in M.BASES.items()}, "planes": list(C.PLANES)}


@op("stack", "Modifier stack", mutates=False)
def q_stack(m: Model, a: dict, S: Session):
    b = m.body(_req(a, "body"))
    res = S.state.bodies[b["id"]]
    steps = {s["id"]: s for s in res.steps}
    return {"body": b["id"], "base": {**b["base"], "mesh": None} if "mesh" in b["base"] else b["base"], "steps": res.steps,
            "modifiers": [{**m.d["modifiers"][mid], "state": steps.get(mid)} for mid in b["stack"]]}


@op("check_formula", "Check formula", mutates=False)
def q_check_formula(m: Model, a: dict, S: Session):
    from src.utils.spatial_formats.sgeo import parameters as P
    from src.utils.spatial_formats.common.errors import ValidationError
    expr = _req(a, "expression")
    try:
        deps = sorted(P.expression_dependencies(expr))
        trial = m.clone()
        owner = a.get("owner")
        key = PM.define(trial, "_probe", a.get("type", "number"), expression=expr, scope="document")
        ev = PM.evaluate(trial)
        return {"valid": True, "value": ev.values[key], "depends_on": deps}
    except (ValidationError, ModellerError) as exc:
        return {"valid": False, "error": str(exc)}


@op("measure", "Measure", mutates=False)
def q_measure(m: Model, a: dict, S: Session):
    """Measured geometry of a body: bounds, volume, area, and the longest panel dimension (largest face diagonal) - what a requirement is checked against."""
    bid = _req(a, "body")
    res = S.state.bodies.get(bid)
    if res is None:
        raise ModellerNotFound("there is no body %s" % bid)
    mesh = res.mesh
    longest = 0.0
    for fid, loop in mesh.f.items():
        pts = mesh.points(loop)
        for i in range(len(pts)):
            for j in range(i + 1, len(pts)):
                longest = max(longest, G.length(G.sub(pts[i], pts[j])))
    b = mesh.bounds()
    rep = S.state.reports[bid]
    return {"body": bid, "faces": len(mesh.f), "vertices": len(mesh.v), "bounds": b, "size": [b[1][i] - b[0][i] for i in range(3)] if b else None, "volume": rep.get("volume"),
            "area": rep.get("area"), "max_face_dimension": longest, "class": rep["class"], "unit": m.unit}


# Operations the plug-in registry expects to be present before it reports Modeller as ready.
REQUIRED = ("new_object", "create_primitive", "create_mesh", "create_profile_body", "create_loft", "create_sweep", "set_transform", "delete_object", "add_modifier",
            "edit_modifier", "remove_modifier", "define_param", "set_param", "bind", "add_void", "scene", "params", "diagnostics", "measure")
