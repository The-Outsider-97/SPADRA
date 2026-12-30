"""The Modeller authoring model: the one canonical, editable description of an object. No rendering, no HTTP, no files (see ``sgeo_io``).

Everything a person authored lives here as plain JSON-able data (``to_dict``/``from_dict``): parameters, objects, bodies, base shapes with their dimensions,
the ordered modifier stack of each body, constraints, linked profiles and revisions. Evaluated meshes are *derived* (``evaluate``) and never the only copy.

Identities are short, readable and deterministic: a counter stored in the model (``seq``) hands out ``o1`` (object), ``b1`` (body), ``m1`` (modifier),
``c1`` (constraint), so a model saved, reopened and edited keeps its ids, and ids stay valid names inside formulas.

A numeric argument is either a literal (a number in the model unit, degrees for angles) or ``{"expr": "FloorCount * FloorHeight"}``: a formula over the
model's parameters, evaluated by SGEO's safe expression engine (see ``params``).
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from copy import deepcopy
from typing import Any

from src.utils.spatial_formats.common.ids import new_id

from .errors import ModellerError, ModellerNotFound

SCHEMA = "modeller.model.v1"
UNITS = ("mm", "cm", "m", "in", "ft")
MAX_OBJECTS = 2000
MAX_BODIES = 4000
MAX_MODIFIERS = 64                   # per body
NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,63}$")
DEFAULT_TRANSFORM = {"pos": [0.0, 0.0, 0.0], "rot": [0.0, 0.0, 0.0], "scale": [1.0, 1.0, 1.0]}


LEGACY_NAMES = "legacy_face_names"      # set only on a model saved before Boolean faces had lineage names *and* that refers to such a face by its old number
_NUMBERED = re.compile(r"^(bool:\d+|x\d+)(\|(bool:\d+|x\d+))?$")


def _uses_numbered_faces(d: dict) -> bool:
    """Whether anything stored points at a Boolean result by triangle number: a modifier's faces, a persistent reference or an anchor."""
    boolean = any(m["kind"] == "boolean" for m in d.get("modifiers", {}).values()) or bool(d.get("voids"))

    def walk(x: Any) -> bool:
        if isinstance(x, str):
            return bool(_NUMBERED.match(x))
        if isinstance(x, dict):
            return any(walk(v) for v in x.values())
        return isinstance(x, list) and any(walk(v) for v in x)
    return boolean and any(walk(d.get(k)) for k in ("modifiers", "references", "constraints", "dimensions"))


def is_expr(v: Any) -> bool:
    return isinstance(v, dict) and set(v) == {"expr"} and isinstance(v["expr"], str)


class Model:
    """An editable 3D model. Every mutating method either completes or raises; ``session.Session`` clones first so a failure leaves nothing behind."""

    def __init__(self, name: str = "Model", unit: str = "mm") -> None:
        if unit not in UNITS:
            raise ModellerError("unsupported unit %r (use one of %s)" % (unit, ", ".join(UNITS)))
        self.d: dict[str, Any] = {
            "schema": SCHEMA, "id": new_id(), "name": name, "unit": unit, "revision": 0, "seq": 0, "tolerance": 1e-6,
            "params": {}, "objects": {}, "bodies": {}, "modifiers": {}, "constraints": {}, "links": {}, "references": {}, "dimensions": {},
            "voids": {}, "materials": {}, "provenance": [],
            "view": {"grid": 100.0, "snap": True, "layout": "single"},
        }

    # ------------------------------------------------------------------------------------------------------------ persistence
    def to_dict(self) -> dict[str, Any]:
        return deepcopy(self.d)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Model":
        if not isinstance(data, dict) or data.get("schema") != SCHEMA:
            raise ModellerError("this is not a Modeller model (schema %r)" % (data.get("schema") if isinstance(data, dict) else None))
        m = cls.__new__(cls)
        m.d = deepcopy(data)
        base = cls().d
        for k, v in base.items():
            m.d.setdefault(k, deepcopy(v))
        if not m.d.get(LEGACY_NAMES) and _uses_numbered_faces(m.d):
            m.d[LEGACY_NAMES] = True
        for k in ("objects", "bodies", "modifiers", "constraints", "dimensions", "voids"):
            # stored JSON has sorted keys, where "o10" comes before "o2": put each table back in the order its ids were handed out
            m.d[k] = dict(sorted(m.d[k].items(), key=lambda kv: (len(kv[0]), kv[0])))
        m.check_structure()
        return m

    def clone(self) -> "Model":
        m = Model.__new__(Model)
        m.d = deepcopy(self.d)
        return m

    def digest(self) -> str:
        """Hash of everything authored (the revision counter and provenance log are not part of the model's content)."""
        body = {k: v for k, v in self.d.items() if k not in ("revision", "provenance", LEGACY_NAMES)}
        return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()

    # ------------------------------------------------------------------------------------------------------------- identities
    @property
    def unit(self) -> str:
        return self.d["unit"]

    def next_id(self, prefix: str) -> str:
        self.d["seq"] += 1
        return "%s%d" % (prefix, self.d["seq"])

    # ---------------------------------------------------------------------------------------------------------------- lookups
    def object(self, oid: str) -> dict:
        o = self.d["objects"].get(oid) if isinstance(oid, str) else None
        if o is None:
            raise ModellerNotFound("there is no object %s" % oid)
        return o

    def body(self, bid: str) -> dict:
        b = self.d["bodies"].get(bid) if isinstance(bid, str) else None
        if b is None:
            raise ModellerNotFound("there is no body %s" % bid)
        return b

    def modifier(self, mid: str) -> dict:
        m = self.d["modifiers"].get(mid) if isinstance(mid, str) else None
        if m is None:
            raise ModellerNotFound("there is no modifier %s" % mid)
        return m

    # --------------------------------------------------------------------------------------------------------------- creation
    def add_object(self, name: str = "Object", *, parent: str | None = None, transform: dict | None = None, category: str = "generic") -> str:
        if len(self.d["objects"]) >= MAX_OBJECTS:
            raise ModellerError("a model holds at most %d objects" % MAX_OBJECTS)
        if parent is not None:
            self.object(parent)
        oid = self.next_id("o")
        t = deepcopy(DEFAULT_TRANSFORM)
        if transform:
            t.update({k: [float(x) for x in v] for k, v in transform.items() if k in t})
        self.d["objects"][oid] = {"id": oid, "name": name, "parent": parent, "transform": t, "visible": True, "locked": False, "category": category,
                                  "material": None, "bodies": [], "group": None, "meta": {}}
        return oid

    def add_body(self, oid: str, base: dict, name: str = "Body") -> str:
        o = self.object(oid)
        if len(self.d["bodies"]) >= MAX_BODIES:
            raise ModellerError("a model holds at most %d bodies" % MAX_BODIES)
        bid = self.next_id("b")
        self.d["bodies"][bid] = {"id": bid, "object": oid, "name": name, "base": deepcopy(base), "stack": [], "visible": True, "material": None}
        o["bodies"].append(bid)
        return bid

    def add_modifier(self, bid: str, kind: str, args: dict, *, name: str | None = None, index: int | None = None) -> str:
        b = self.body(bid)
        if len(b["stack"]) >= MAX_MODIFIERS:
            raise ModellerError("a body holds at most %d modifiers" % MAX_MODIFIERS)
        mid = self.next_id("m")
        self.d["modifiers"][mid] = {"id": mid, "body": bid, "kind": kind, "name": name or kind.replace("_", " ").title(), "enabled": True, "args": deepcopy(args)}
        if index is None or index >= len(b["stack"]):
            b["stack"].append(mid)
        else:
            b["stack"].insert(max(0, index), mid)
        return mid

    def remove_modifier(self, mid: str) -> None:
        m = self.modifier(mid)
        self.body(m["body"])["stack"].remove(mid)
        del self.d["modifiers"][mid]

    def remove_body(self, bid: str) -> None:
        b = self.body(bid)
        for mid in list(b["stack"]):
            del self.d["modifiers"][mid]
        self.object(b["object"])["bodies"].remove(bid)
        del self.d["bodies"][bid]

    def remove_object(self, oid: str) -> list[str]:
        """Remove the object, its bodies and everything below it in the hierarchy; returns every removed object id."""
        self.object(oid)
        gone = [oid] + [k for k in self.descendants(oid)]
        for g in gone:
            for bid in list(self.d["objects"][g]["bodies"]):
                self.remove_body(bid)
            del self.d["objects"][g]
        return gone

    def descendants(self, oid: str) -> list[str]:
        out: list[str] = []
        stack = [oid]
        while stack:
            cur = stack.pop()
            for k, o in self.d["objects"].items():
                if o["parent"] == cur:
                    out.append(k)
                    stack.append(k)
        return out

    # ------------------------------------------------------------------------------------------------------------- consistency
    def check_structure(self) -> None:
        """Raise ``ModellerError`` if the model's own bookkeeping is inconsistent (dangling ids, hierarchy cycles). Cheap; run after every edit."""
        d = self.d
        for oid, o in d["objects"].items():
            if o["id"] != oid:
                raise ModellerError("object %s is stored under the wrong id" % oid)
            if o["parent"] is not None and o["parent"] not in d["objects"]:
                raise ModellerError("object %s has a parent that does not exist" % oid)
            seen, cur = {oid}, o["parent"]
            while cur is not None:
                if cur in seen:
                    raise ModellerError("the object hierarchy contains a cycle at %s" % cur)
                seen.add(cur)
                cur = d["objects"][cur]["parent"]
            for bid in o["bodies"]:
                if bid not in d["bodies"] or d["bodies"][bid]["object"] != oid:
                    raise ModellerError("object %s lists body %s which does not belong to it" % (oid, bid))
        for bid, b in d["bodies"].items():
            if b["object"] not in d["objects"] or bid not in d["objects"][b["object"]]["bodies"]:
                raise ModellerError("body %s is not owned by an existing object" % bid)
            for mid in b["stack"]:
                if mid not in d["modifiers"] or d["modifiers"][mid]["body"] != bid:
                    raise ModellerError("body %s lists modifier %s which does not belong to it" % (bid, mid))
        for mid, m in d["modifiers"].items():
            if m["body"] not in d["bodies"] or mid not in d["bodies"][m["body"]]["stack"]:
                raise ModellerError("modifier %s is not in any stack" % mid)


def sanitize_name(name: str) -> str:
    if not isinstance(name, str) or not NAME_RE.match(name):
        raise ModellerError("a parameter name starts with a letter and uses letters, digits and '_' only (%r)" % (name,))
    return name


def finite(v: Any, what: str) -> float:
    try:
        x = float(None if isinstance(v, bool) else v)                  # a tick is not a size: True would otherwise count as 1
    except (TypeError, ValueError, OverflowError):
        raise ModellerError("%s must be a number" % what)
    if not math.isfinite(x):
        raise ModellerError("%s must be finite" % what)
    return x
