"""A Modeller editing session: every edit is a transaction, undoable, and either completes or leaves the model exactly as it was.

``Session.run(op, args)`` is the single mutation entry point (manual edits, the HTTP API and SLAI proposals all come through it). It clones the model, runs
the operation, re-checks the model's structure, re-evaluates every parameter and body (unchanged steps come from the cache), validates the bodies that changed
and only then commits (push undo, bump the revision, mark dirty). Any exception, from a bad argument to a formula cycle to a Boolean that cannot run, restores
the clone: the last valid model always survives. Read-only operations never touch undo or the dirty flag.

``preview`` runs the same pipeline on a copy and discards it: a drag can call it on every pointer move without writing a single undo entry, and ``run`` is
called once on release. ``expected_revision`` lets a caller refuse to act on a model that has changed since it looked (a stale proposal, a second window).
"""
from __future__ import annotations

import json
import threading
import time
from collections import deque
from typing import Any, Callable

from src.utils.spatial_formats.common.ids import new_id

from ...tools.errors import AppError

from . import geom as G
from . import params as PM
from . import solver as SV
from . import validate as V
from .errors import ModellerConflict, ModellerError, ModellerNotFound
from .model import Model, is_expr
from .modifiers import Evaluator

MAX_UNDO = 100
MAX_UNDO_WEIGHT = 6_000_000          # rough count of vertices/faces the undo history may hold in all
MAX_SESSIONS = 16

Handler = Callable[[Model, dict, "Session"], Any]
OPERATIONS: dict[str, tuple[Handler, bool, str]] = {}      # name -> (handler, mutates, label)


def op(name: str, label: str | None = None, *, mutates: bool = True):
    def deco(fn: Handler) -> Handler:
        OPERATIONS[name] = (fn, mutates, label or name.replace("_", " ").capitalize())
        return fn
    return deco


def _weight(m: Model) -> int:
    w = 50 + 5 * len(m.d["modifiers"]) + 5 * len(m.d["params"])
    for b in m.d["bodies"].values():
        mesh = b["base"].get("mesh")
        if mesh:
            w += len(mesh["v"]) + len(mesh["f"])
    return w


def _allow_invalid(args: dict) -> bool:
    """Whether the caller accepts a result that fails validation. Only a plain yes counts."""
    v = args.get("allow_invalid")
    if v is not None and not isinstance(v, bool):
        raise ModellerError("allow_invalid is true or false", details={"parameter": "allow_invalid", "actual": type(v).__name__})
    return bool(v)


class Evaluated:
    """What the last committed model evaluates to."""

    def __init__(self) -> None:
        self.ev: PM.Evaluation | None = None
        self.bodies: dict[str, Any] = {}
        self.reports: dict[str, dict] = {}
        self.solve: dict | None = None
        self.refs: dict | None = None


class Session:
    def __init__(self, model: Model, *, path: str | None = None, user: str = "user") -> None:
        self.id = new_id()
        self.model = model
        self.path = path
        self.user = user
        self.created = time.time()
        self.lock = threading.RLock()
        self.undo: deque[tuple[str, Model]] = deque(maxlen=MAX_UNDO)
        self.redo: list[tuple[str, Model]] = []
        self.last: tuple[str, dict] | None = None
        self.dirty = False
        self.saved_digest: str | None = model.digest()
        self.autosave_digest: str | None = None
        self.meta: dict[str, Any] = {}
        self.evaluator = Evaluator()
        self._vcache: dict[str, dict] = {}
        self.state = Evaluated()
        self.state = self._evaluate(model, None)          # a model that cannot be evaluated is refused at the door (open/new)

    # ------------------------------------------------------------------------------------------------------ evaluation
    def _evaluate(self, model: Model, previous: Evaluated | None, *, validate: bool = True, allow_new_errors: bool = False, solve: bool = True) -> Evaluated:
        ev = PM.evaluate(model)
        out = Evaluated()
        out.ev = ev
        for bid in model.d["bodies"]:
            out.bodies[bid] = self.evaluator.body(model, bid, ev)
        if model.d["references"]:
            from . import topo as TP                                 # imported here: topo registers operations on this module
            out.refs = TP.resolve(model, out)
        if solve and (model.d["constraints"] or model.d["dimensions"]):
            out.solve = SV.solve(model, out, ev)                     # moves objects to meet the constraints; raises, naming them, if they cannot all be met
            if out.solve["moved"]:
                for bid in model.d["bodies"]:                        # operands are keyed by their place relative to each other, so only affected bodies recompute
                    out.bodies[bid] = self.evaluator.body(model, bid, ev)
        if validate:
            for bid, res in out.bodies.items():
                rep = self._report(model, bid, res, ev)
                out.reports[bid] = rep
                if previous is not None and not allow_new_errors:
                    old = previous.reports.get(bid)
                    old_err = {i["id"] for i in old["issues"] if i["severity"] == "error"} if old else set()
                    new_err = [i for i in rep["issues"] if i["severity"] == "error" and i["id"] not in old_err]
                    if new_err:
                        raise ModellerError("this edit would make %s invalid: %s" % (model.d["bodies"][bid]["name"], "; ".join(i["message"] for i in new_err)),
                                            details={"body": bid, "issues": new_err})
        return out

    def _report(self, model: Model, bid: str, res, ev: PM.Evaluation) -> dict:
        key = "%s|%s|%s" % (res.key, model.d["tolerance"], res.exact)
        rep = self._vcache.get(key)
        if rep is None:
            base = model.d["bodies"][bid]["base"]
            analytic = None
            reg = G.PRIMITIVES.get(base["kind"], {}).get("args")
            if reg and not model.d["bodies"][bid]["stack"] and not model.d["voids"]:
                a = {n: (ev.args[(bid, n)] if is_expr((base.get("args") or {}).get(n)) else (base.get("args") or {}).get(n, d)) for n, (t, d) in reg.items()}
                try:
                    analytic = G.analytic_reference(base["kind"], a) or None
                except (KeyError, TypeError):
                    analytic = None
            rep = V.check(res.mesh, tolerance=model.d["tolerance"], exact=res.exact, analytic=analytic)
            if len(self._vcache) > 2048:
                self._vcache.clear()
            self._vcache[key] = rep
        return rep

    # ------------------------------------------------------------------------------------------------------ mutation
    def run(self, name: str, args: dict | None = None, *, expected_revision: int | None = None, source: str = "manual") -> dict[str, Any]:
        args = dict(args or {})
        spec = OPERATIONS.get(name)
        if spec is None:
            raise ModellerError("unknown operation %r" % name, details={"known": sorted(OPERATIONS)})
        fn, mutates, label = spec
        with self.lock:
            if expected_revision is not None and expected_revision != self.model.d["revision"]:
                raise ModellerConflict("the model changed since this was prepared (revision %d, now %d): review it again" % (expected_revision, self.model.d["revision"]),
                                       details={"expected": expected_revision, "actual": self.model.d["revision"]})
            if not mutates:
                try:
                    return {"result": jsonable(fn(self.model, args, self))}
                except AppError:
                    raise
                except (TypeError, ValueError, KeyError, IndexError, AttributeError, OverflowError) as exc:      # a question asked with the wrong kind of value, not a crash
                    raise ModellerError("%s cannot use these arguments: %s" % (label, exc), details={"error": type(exc).__name__}) from exc
            allow = _allow_invalid(args)
            before = self.model.clone()
            before_state = self.state
            try:
                result = fn(self.model, args, self)
                self.model.check_structure()
                state = self._evaluate(self.model, before_state, allow_new_errors=allow)
                _meshedit.check_pins(before, before_state, self.model, state)
                changed = self.model.digest() != before.digest()                  # also the last check: a model holding a NaN or an infinity has no digest and is refused
                reply = jsonable(result)
            except AppError:                                                       # refused with a reason of its own (not found, a conflict, a missing library): kept as it is
                self.model = before
                raise
            except Exception as exc:                                              # an internal error must not leave a half-edited model behind
                self.model = before
                raise ModellerError("%s failed: %s" % (label, exc), details={"error": type(exc).__name__}) from exc
            if not changed:
                self.model = before
                return {"result": reply, "changed": False, "revision": self.model.d["revision"]}
            self.undo.append((label, before))
            while sum(_weight(m) for _, m in self.undo) > MAX_UNDO_WEIGHT and len(self.undo) > 1:
                self.undo.popleft()
            self.redo.clear()
            self.model.d["revision"] += 1
            source = source if source != "manual" else getattr(self, "source", "manual")
            if source != "manual":
                self.model.d["provenance"].append({"revision": self.model.d["revision"], "operation": name, "source": source, "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())})
                del self.model.d["provenance"][:-500]
            self.state = state
            self.dirty = self.model.digest() != self.saved_digest
            self.last = (name, args)
            return {"result": reply, "changed": True, "revision": self.model.d["revision"], "label": label}

    def preview(self, name: str, args: dict | None = None) -> dict[str, Any]:
        """Run an operation on a copy and return what the model *would* look like. Nothing is committed, recorded or marked dirty."""
        spec = OPERATIONS.get(name)
        if spec is None or not spec[1]:
            raise ModellerError("%r cannot be previewed" % name)
        allow = _allow_invalid(args or {})
        with self.lock:
            trial = self.model.clone()
            try:
                result = spec[0](trial, dict(args or {}), self)
                trial.check_structure()
                state = self._evaluate(trial, self.state, allow_new_errors=allow)
                _meshedit.check_pins(self.model, self.state, trial, state)
                trial.digest()                                                     # what cannot be committed cannot be previewed either
            except AppError:
                raise
            except Exception as exc:
                raise ModellerError("%s failed: %s" % (spec[2], exc), details={"error": type(exc).__name__}) from exc
            return {"result": jsonable(result), "model": trial, "state": state}

    def _swap(self, target: Model) -> None:
        self.model = target
        self.state = self._evaluate(self.model, None, validate=True, allow_new_errors=True, solve=False)
        self.dirty = self.model.digest() != self.saved_digest

    def undo_one(self) -> str:
        with self.lock:
            if not self.undo:
                raise ModellerError("there is nothing to undo")
            label, prev = self.undo.pop()
            rev = self.model.d["revision"]
            self.redo.append((label, self.model))
            self._swap(prev)
            self.model.d["revision"] = rev + 1
            return label

    def redo_one(self) -> str:
        with self.lock:
            if not self.redo:
                raise ModellerError("there is nothing to redo")
            label, nxt = self.redo.pop()
            rev = self.model.d["revision"]
            self.undo.append((label, self.model))
            self._swap(nxt)
            self.model.d["revision"] = rev + 1
            return label

    def mark_saved(self) -> None:
        self.saved_digest = self.model.digest()
        self.dirty = False

    # ----------------------------------------------------------------------------------------------------------- status
    def status(self) -> dict[str, Any]:
        d = self.model.d
        return {"id": self.id, "model_id": d["id"], "name": d["name"], "revision": d["revision"], "dirty": self.dirty, "path": self.path,
                "can_undo": bool(self.undo), "can_redo": bool(self.redo), "undo_label": self.undo[-1][0] if self.undo else None,
                "redo_label": self.redo[-1][0] if self.redo else None, "unit": d["unit"],
                "entities": {"objects": len(d["objects"]), "bodies": len(d["bodies"]), "modifiers": len(d["modifiers"]), "parameters": len(d["params"])},
                "can_repeat": self.last is not None}

    def stats(self) -> dict[str, Any]:
        return {**self.evaluator.stats, "cached": len(self.evaluator.cache)}


def _default(o: Any):
    if isinstance(o, (set, frozenset)):
        return sorted(o)
    if isinstance(o, tuple):
        return list(o)
    if isinstance(o, G.PolyMesh):
        return o.to_dict()
    raise TypeError("not JSON serialisable: %r" % type(o))


def jsonable(x: Any) -> Any:
    return json.loads(json.dumps(x, default=_default))


class SessionStore:
    def __init__(self) -> None:
        self._s: dict[str, Session] = {}
        self._lock = threading.RLock()

    def add(self, s: Session) -> Session:
        with self._lock:
            if len(self._s) >= MAX_SESSIONS:
                raise ModellerError("too many open models (%d): close one first" % MAX_SESSIONS)
            self._s[s.id] = s
            return s

    def get(self, sid: str) -> Session:
        with self._lock:
            s = self._s.get(sid)
        if s is None:
            raise ModellerNotFound("no open model %s" % sid)
        return s

    def close(self, sid: str) -> None:
        with self._lock:
            s = self._s.pop(sid, None)
        if s is not None:
            s.evaluator.clear()
            s._vcache.clear()
            s.undo.clear()
            s.redo.clear()

    def all(self) -> list[Session]:
        with self._lock:
            return list(self._s.values())


STORE = SessionStore()


from . import ops as _ops  # noqa: E402,F401  (registers every operation; at the bottom because ops imports this module)
from . import meshedit as _meshedit  # noqa: E402,F401
from . import constraints as _constraints  # noqa: E402,F401
from . import topo as _topo  # noqa: E402,F401
from . import snap as _snap  # noqa: E402,F401
from . import interop as _interop  # noqa: E402,F401
from . import procedural as _procedural  # noqa: E402,F401
from . import nurbs_ops as _nurbs_ops  # noqa: E402,F401
from . import recon_apply as _recon_apply  # noqa: E402,F401
from . import brep_ops as _brep_ops  # noqa: E402,F401
from . import readiness as _readiness  # noqa: E402,F401
