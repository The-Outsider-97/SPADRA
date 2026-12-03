"""Hand-off between Modeller and a SPADRA project.

Two phases, so a failure can never damage the project (the same contract as Profiler's):

1. ``prepare`` runs entirely inside Modeller. It applies per-instance parameter values to a *copy*, evaluates, refuses unless every body to send is a usable
   surface or solid (the validator's reasons are returned), and flattens the result to plain world-space triangle meshes in metres, with provenance (which
   Modeller object and body made each piece) and a content digest. The result is a plain JSON ``payload``.
2. ``create`` / ``update`` (called from SPADRA commands, which run inside ``Project.execute`` and roll back on any exception) turn the payload into project objects.

Link modes: ``static`` keeps the geometry only; ``embedded`` also stores a compressed copy of the model inside each object (edit it later without any file);
``linked`` stores the file's path, digest and revision so objects can be brought up to date when the file changes. Each object remembers the group it was sent
with, its Modeller object and body, and the per-instance parameter values it was built with.
"""
from __future__ import annotations

import hashlib
import math
import uuid
from pathlib import Path
from typing import Any, Mapping, Sequence

from src.utils.spatial_formats.common import units as U

from . import geom as G
from . import params as PM
from . import sgeo_io as IO
from . import xform as X
from .errors import ModellerError, ModellerNotFound
from .model import Model
from .session import Session

LINK_KEY = "modeller"
GROUP_KEY = "modeller_group"
OFFSET_KEY = "modeller_offset"                       # how far, in metres, the person has moved this object away from where the Modeller put it
LINK_VERSION = 1
MODES = ("static", "embedded", "linked")
OK_CLASSES = ("closed_solid",)
OPEN_OK = ("closed_solid", "open_surface")
MAX_TRIANGLES = 400_000


# ------------------------------------------------------------------------------------------------------------ parameters
def exposed_parameters(model: Model) -> list[dict[str, Any]]:
    """The parameters a person may set per instance: numeric parameters that are plain values (not formulas), in scope instance / type, or - when the model declares
    none of those - the document-level ones."""
    rows = []
    for key, p in model.d["params"].items():
        if p["type"] not in PM.NUMERIC or p.get("expression") or p.get("read_only"):
            continue
        rows.append({"key": key, "name": p["name"], "type": p["type"], "value": p["value"], "scope": p["scope"], "min": p.get("min"), "max": p.get("max"),
                     "group": p.get("group", ""), "description": p.get("description", "")})
    marked = [r for r in rows if r["scope"] in ("instance", "type")]
    return marked or [r for r in rows if r["scope"] in ("document", "shared")]


def instantiate(model: Model, overrides: Mapping[str, Any] | None) -> Model:
    """A copy of the model with per-instance values applied (the original is never touched)."""
    c = model.clone()
    allowed = {r["key"] for r in exposed_parameters(model)}
    for key, val in (overrides or {}).items():
        if key not in c.d["params"]:
            raise ModellerNotFound("the model has no parameter %r" % key)
        p = c.d["params"][key]
        if p.get("expression"):
            raise ModellerError("parameter %r is a formula: override the parameters it depends on" % key)
        if key not in allowed:
            raise ModellerError("parameter %r is not one a copy may change (only instance or type parameters can be set per copy)" % key)
        PM.set_value(c, key, val)
    return c


# -------------------------------------------------------------------------------------------------------------- geometry
def _placed(mesh_world: dict, to_m: float, at: Sequence[float], rotation: float, unit_to_m: float) -> list[list[float]]:
    c, s = math.cos(math.radians(rotation)), math.sin(math.radians(rotation))
    out = []
    for x, y, z in mesh_world["vertices"]:
        x, y, z = x * unit_to_m, y * unit_to_m, z * unit_to_m
        out.append([c * x - s * y + at[0] * to_m, s * x + c * y + at[1] * to_m, z + at[2] * to_m])
    return out


def prepare(S: Session, options: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Build the hand-off payload for a session's model. ``options``: ``mode``, ``overrides``, ``objects`` (limit to these Modeller objects), ``at`` [x, y, z]
    (project units), ``rotation`` (degrees about Z), ``allow_open`` (accept open surfaces), ``material``, ``level``, ``project_unit``, ``name``, ``file`` (for linked)."""
    o = dict(options or {})
    mode = o.get("mode", "embedded")
    if mode not in MODES:
        raise ModellerError("mode is one of %s" % ", ".join(MODES))
    with S.lock:
        model = instantiate(S.model, o.get("overrides"))
        T = Session(model) if o.get("overrides") else S
        d = model.d
        wanted = o.get("objects")
        unit_to_m = U.METERS_PER_UNIT[d["unit"]]
        proj_unit = o.get("project_unit", d["unit"])
        to_m = U.METERS_PER_UNIT[proj_unit]
        at = o.get("at") or [0.0, 0.0, 0.0]
        if len(at) == 2:
            at = [at[0], at[1], 0.0]
        rotation = float(o.get("rotation", 0.0))
        warnings: list[str] = []
        pieces: list[dict[str, Any]] = []
        problems: list[str] = []
        total = 0
        for bid, res in T.state.bodies.items():
            b = d["bodies"][bid]
            obj = d["objects"][b["object"]]
            if wanted is not None and b["object"] not in wanted:
                continue
            if not obj["visible"] or not b.get("visible", True):
                continue
            rep = T.state.reports[bid]
            cls = rep["class"]
            if cls == "empty":
                warnings.append("%s has no geometry and was not sent" % b["name"])
                continue
            allowed = OPEN_OK if o.get("allow_open") else OK_CLASSES
            if cls not in allowed:
                why = "; ".join(i["message"] for i in rep["issues"] if i["severity"] == "error") or cls.replace("_", " ")
                problems.append("%s is %s: %s" % (b["name"], cls.replace("_", " "), why))
                continue
            mat = X.world(d["objects"], b["object"])
            mesh = res.mesh.transformed(lambda p, m=mat: X.apply(m, p))
            if X.det3(mat) < 0:
                mesh.flip()
            t = G.triangulate(mesh)
            total += len(t["triangles"])
            if total > MAX_TRIANGLES:
                raise ModellerError("this is %d triangles; a project object set is limited to %d" % (total, MAX_TRIANGLES))
            if rep["representation"] != "polyhedral":
                warnings.append("%s is a tessellated approximation of a smooth shape (%s)" % (b["name"], rep["representation"].replace("_", " ")))
            pieces.append({"body": bid, "name": b["name"], "object": b["object"], "object_name": obj["name"], "category": obj["category"], "class": cls,
                           "vertices": _placed(t, to_m, at, rotation, unit_to_m), "faces": [list(f) for f in t["triangles"]], "volume": rep.get("volume"),
                           "material": b.get("material") or obj.get("material"),
                           "colour": ((d.get("materials") or {}).get(b.get("material") or obj.get("material") or "") or {}).get("colour")})
        if problems:
            raise ModellerError("not ready to send: " + " | ".join(problems), details={"problems": problems})
        if not pieces:
            raise ModellerError("there is nothing to send: the model has no visible geometry")
        digest = hashlib.sha256(repr([(p["body"], p["vertices"], p["faces"]) for p in pieces]).encode()).hexdigest()
        link: dict[str, Any] = {"tool": "modeller", "version": LINK_VERSION, "mode": mode, "model_id": d["id"], "model_name": d["name"], "revision": S.model.d["revision"],
                                "digest": S.model.digest(), "overrides": dict(o.get("overrides") or {}), "placement": {"at": list(at), "rotation": rotation},
                                "options": {k: o[k] for k in ("objects", "allow_open", "material", "level") if k in o}}
        if mode == "embedded":
            link["embedded"] = IO.encode_model(S.model)
        elif mode == "linked":
            path = o.get("file") or S.path
            if not path:
                raise ModellerError("save the model to a file first: a linked object follows a file")
            if S.dirty:
                warnings.append("the model has unsaved changes: the linked file does not contain them yet")
            link["file"] = str(path)
        return {"pieces": pieces, "link": link, "warnings": warnings, "linked_geometry_digest": digest, "name": o.get("name") or d["name"],
                "material": o.get("material"), "level": o.get("level")}


# --------------------------------------------------------------------------------------------------------------- plan outline
def _hull(points: list[tuple[float, float]]) -> list[list[float]]:
    """The convex outline of some points (Andrew's monotone chain), counter-clockwise, as [x, y] pairs."""
    pts = sorted(set(points))
    if len(pts) < 3:
        return [list(p) for p in pts]

    def half(seq: list[tuple[float, float]]) -> list[tuple[float, float]]:
        out: list[tuple[float, float]] = []
        for p in seq:
            while len(out) >= 2 and (out[-1][0] - out[-2][0]) * (p[1] - out[-2][1]) - (out[-1][1] - out[-2][1]) * (p[0] - out[-2][0]) <= 0:
                out.pop()
            out.append(p)
        return out
    lower, upper = half(pts), half(pts[::-1])
    return [list(p) for p in lower[:-1] + upper[:-1]]


def plan_outline(vertices: list[Any], faces: list[Any], factor: float) -> tuple[list[list[float]], list[list[list[float]]]]:
    """How a Modeller object looks on a plan: ``(outline, parts)``. ``parts`` is one convex outline for every separate solid piece of the mesh (each petal, each
    leaf), which is what is painted; ``outline`` is the convex outline of the whole, which is what is picked. Coordinates are scaled by ``factor``."""
    parent = list(range(len(vertices)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    for f in faces:
        a = find(int(f[0]))
        for k in f[1:3]:
            b = find(int(k))
            if a != b:
                parent[b] = a
    groups: dict[int, list[tuple[float, float]]] = {}
    used = {int(i) for f in faces for i in f[:3]}
    for i in used:
        groups.setdefault(find(i), []).append((vertices[i][0] * factor, vertices[i][1] * factor))
    parts = [h for h in (_hull(g) for g in groups.values()) if len(h) >= 3]
    whole = _hull([p for g in groups.values() for p in g])
    return whole, parts


# --------------------------------------------------------------------------------------------------------------- project side
def _level(project, requested: str | None) -> str:
    if requested:
        return requested
    levels = project.manifest.get("levels") or []
    if not levels:
        raise ModellerError("the project has no level to place the object on")
    return levels[0]["id"]


def _attach_piece(project, oid: str, payload: Mapping[str, Any], piece: Mapping[str, Any], group: str) -> None:
    from .. import elements as E
    link = dict(payload["link"])
    link.update({"group": group, "object": piece["object"], "body": piece["body"], "geometry_digest": payload["linked_geometry_digest"]})
    values = {"category": "generic", "type": "Modeller", "level": _level(project, payload.get("level")),
              "material": piece.get("material") or payload.get("material") or "Concrete", LINK_KEY: link, GROUP_KEY: group}
    if piece.get("colour"):
        values["color"] = str(piece["colour"]).lower()          # the colour the model gave this body's material, so the project draws it that colour
    E._attach(project, oid, values)


def create(project, payload: Mapping[str, Any]) -> dict[str, Any]:
    from .. import elements as E
    from ...tools.errors import BadRequest
    group = uuid.uuid4().hex[:12]
    out: dict[str, Any] = {"ids": [], "group": group, "warnings": list(payload.get("warnings", []))}
    try:
        for piece in payload["pieces"]:
            name = payload["name"] if len(payload["pieces"]) == 1 else "%s - %s" % (payload["name"], piece["name"])
            oid = project.model.add_box(width=1.0, depth=1.0, height=1.0, name=name)
            _attach_piece(project, oid, payload, piece, group)
            E._set_mesh(project, oid, (piece["vertices"], piece["faces"]))
            out["ids"].append(oid)
    except BadRequest as exc:
        raise ModellerError("SPADRA refused the model: %s" % exc.message, details={"refused_by": "spadra"})
    out["id"] = out["ids"][0]
    return out


def is_modeller_object(meta: Mapping[str, Any]) -> bool:
    from .. import elements as E
    return isinstance(E.m(meta, LINK_KEY), Mapping)


def offset_of(meta: Mapping[str, Any]) -> list[float]:
    from .. import elements as E
    off = E.m(meta, OFFSET_KEY)
    return [float(v) for v in off] if isinstance(off, (list, tuple)) and len(off) == 3 else [0.0, 0.0, 0.0]


def move(project, oid: str, dx: float, dy: float, dz: float) -> None:
    """Move a sent object in SPADRA. The offset is remembered, so sending the model again puts the new shape where the person moved it to."""
    from .. import elements as E
    off = offset_of(E.meta_of(project, oid))
    project.model.move(oid, dx, dy, dz)
    E._attach(project, oid, {OFFSET_KEY: [off[0] + dx, off[1] + dy, off[2] + dz]})


def group_ids(project, group: str) -> list[str]:
    from .. import elements as E
    return list(project.model.query_ids(metadata={"%s:%s" % (E.NS, GROUP_KEY): group}, limit=10_000))


def update(project, oid: str, payload: Mapping[str, Any]) -> dict[str, Any]:
    """Bring the objects made from a model up to date. Pieces are matched by Modeller body; a body that is no longer in the model leaves its object untouched
    (reported); a new body gets a new object. A refusal anywhere propagates, so the surrounding command rolls everything back."""
    from .. import elements as E
    from ...tools.errors import BadRequest
    link = E.m(E.meta_of(project, oid), LINK_KEY)
    if not isinstance(link, Mapping) or link.get("tool") != "modeller":
        raise ModellerError("this object was not made from a Modeller model")
    group = link["group"]
    members = group_ids(project, group)
    by_body = {}
    for mid in members:
        ml = E.m(E.meta_of(project, mid), LINK_KEY)
        if isinstance(ml, Mapping):
            by_body[ml.get("body")] = mid
    out: dict[str, Any] = {"updated": [], "created": [], "orphaned": [], "warnings": list(payload.get("warnings", [])), "group": group}
    seen = set()
    try:
        for piece in payload["pieces"]:
            seen.add(piece["body"])
            target = by_body.get(piece["body"])
            if target is None:
                name = "%s - %s" % (payload["name"], piece["name"])
                target = project.model.add_box(width=1.0, depth=1.0, height=1.0, name=name)
                out["created"].append(target)
            else:
                out["updated"].append(target)
            _attach_piece(project, target, payload, piece, group)
            ox, oy, oz = offset_of(E.meta_of(project, target))
            E._set_mesh(project, target, ([(v[0] + ox, v[1] + oy, v[2] + oz) for v in piece["vertices"]], piece["faces"]))
    except BadRequest as exc:
        raise ModellerError("SPADRA refused the model: %s" % exc.message, details={"refused_by": "spadra"})
    for body, mid in by_body.items():
        if body not in seen:
            out["orphaned"].append(mid)
            out["warnings"].append("%s was made from a body that is no longer in the model; it was left as it is" % mid)
    out["ids"] = out["updated"] + out["created"]
    return out


def source_session(link: Mapping[str, Any]) -> Session:
    """An open-model session for the model an object was made from: its file (``linked``) or the copy stored in it (``embedded``)."""
    if link.get("tool") != "modeller":
        raise ModellerError("this object has no Modeller link")
    if link.get("mode") == "linked":
        path = link.get("file")
        if not path or not Path(path).is_file():
            raise ModellerNotFound("the linked model file is missing: %s" % path)
        return IO.open_file(path)[0]
    if link.get("mode") == "embedded":
        return IO.session_from_blob(link.get("embedded"))
    raise ModellerError("this object keeps only the shape of its model (Static): send it again as Embedded or Linked to change its parameters from here")


def source_changed(link: Mapping[str, Any]) -> dict[str, Any]:
    info: dict[str, Any] = {"mode": link.get("mode")}
    if link.get("mode") == "linked":
        path = link.get("file")
        if not path or not Path(path).is_file():
            raise ModellerNotFound("the linked model file is missing: %s" % path)
        S, _ = IO.open_file(path)
        info.update(changed=S.model.digest() != link.get("digest"), revision=S.model.d["revision"])
    return info


def resync_element(project, oid: str, *, overrides: Mapping[str, Any] | None = None, options: Mapping[str, Any] | None = None) -> dict[str, Any]:
    from .. import elements as E
    link = E.m(E.meta_of(project, oid), LINK_KEY)
    if not isinstance(link, Mapping) or link.get("tool") != "modeller":
        raise ModellerError("this object was not made from a Modeller model")
    S = source_session(link)
    merged = {**(link.get("overrides") or {}), **(overrides or {})}
    place = link.get("placement") or {}
    opts = {**(link.get("options") or {}), **(options or {}), "mode": link.get("mode", "embedded"), "overrides": merged, "at": place.get("at"), "rotation": place.get("rotation", 0.0),
            "project_unit": project.manifest["unit"]}
    if link.get("mode") == "linked":
        opts["file"] = link.get("file")
    return update(project, oid, prepare(S, opts))
