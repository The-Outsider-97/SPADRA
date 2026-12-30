"""Requests to the assistant that change a Modeller model: request -> interpretation -> proposal -> dry run on a scratch copy -> approval -> one transaction.

The interpreter is a fixed set of patterns, **not a language model**, and says so; what an agent may do here is exactly what a person may do: every step is an
ordinary Modeller operation (or a template, which is built from ordinary operations), run through the same validated, transactional pipeline, so an agent
can never produce a model the editor could not, and an invalid result is refused rather than saved. A proposal never changes the model by being made. It
records the model revision it was made for; approving it after the model has moved on is refused. It is applied in full or not at all, becomes one undo step, and
is recorded in the model's provenance as coming from the assistant.
"""
from __future__ import annotations

import math
import re
import threading
import time
import uuid
from typing import Any

from src.utils.spatial_formats.common import units as U

from .errors import ModellerConflict, ModellerError, ModellerNotFound
from .model import Model
from .session import Session, jsonable

MAX_PROPOSALS = 50
INTENTS = [
    {"id": "facade", "kind": "proposal", "example": "Create a curved facade with 24 vertical divisions and a maximum panel size of 1,500 mm",
     "needs": "nothing; optionally the width and height (24 m wide, 12 m high). The number of columns is worked out so no panel exceeds the limit"},
    {"id": "set_param", "kind": "proposal", "example": "Set Twist to 120 degrees", "needs": "a parameter of the open model"},
    {"id": "check", "kind": "analysis", "example": "Check the model", "needs": "nothing"},
]
_NUM = r"(\d[\d,]*(?:\.\d+)?)"
_LEN = r"(mm|millimet(?:er|re)s?|cm|centimet(?:er|re)s?|m|met(?:er|re)s?)"


def _metres(value: str, unit: str | None, default: str) -> float:
    u = (unit or default).lower()
    key = "mm" if u.startswith("mm") or u.startswith("millim") else "cm" if u.startswith("cm") or u.startswith("centim") else "m"
    return float(value.replace(",", "")) * U.METERS_PER_UNIT[key]


def _length_after(text: str, *words: str) -> float | None:
    for w in words:
        m = re.search(r"%s\s*(?:size|width|length)?\s*(?:of|is|=|:|to|at|up to)?\s*%s\s*%s?" % (w, _NUM, _LEN), text) or re.search(r"%s\s*%s?\s*%s" % (_NUM, _LEN, w), text)
        if m:
            g = m.groups()
            return _metres(g[0], g[1], "mm") if not (g[1] is None and False) else None
    return None


class Proposals:
    def __init__(self) -> None:
        self.items: dict[str, dict[str, Any]] = {}
        self.messages: list[dict[str, Any]] = []
        self.lock = threading.RLock()

    def view(self) -> dict[str, Any]:
        return {"proposals": [self._public(p) for p in self.items.values()], "messages": self.messages[-100:], "language_model": False,
                "capabilities": INTENTS}

    @staticmethod
    def _public(p: dict) -> dict:
        return {k: v for k, v in p.items() if not k.startswith("_")}


def store(S: Session) -> Proposals:
    if not hasattr(S, "proposals"):
        S.proposals = Proposals()
    return S.proposals


# ------------------------------------------------------------------------------------------------------------ applying a group
def _apply(S: Session, steps: list[dict], source: str) -> list[Any]:
    """Run the steps on ``S`` as one transaction: all of them, or the model is exactly as it was. One undo entry results."""
    with S.lock:
        before, before_state = S.model.clone(), S.state
        undo, redo, last = list(S.undo), list(S.redo), S.last          # the history itself, not its length: it is capped, so once it is full its length says nothing
        results: list[Any] = []
        S.source = source
        try:
            for st in steps:
                if st["kind"] == "template":
                    from . import templates as T
                    T.TEMPLATES[st["template"]]["build"](S, dict(st.get("values") or {}))
                    results.append({"template": st["template"]})
                else:
                    out = S.run(st["op"], st.get("args") or {}, source=source)
                    results.append(out.get("result"))
        except Exception:
            S.model, S.state, S.last = before, before_state, last
            S.undo.clear()
            S.undo.extend(undo)
            S.redo = redo
            S.dirty = S.model.digest() != S.saved_digest
            raise
        finally:
            S.source = "manual"
        known = {id(m) for _, m in undo}
        added = [entry for entry in S.undo if id(entry[1]) not in known]
        if len(added) > 1:                                  # collapse the intermediate steps: one proposal, one undo
            kept = [entry for entry in S.undo if id(entry[1]) in known]
            S.undo.clear()
            S.undo.extend(kept)
            S.undo.append(("Assistant: " + steps[0].get("label", "proposal"), before))
        return jsonable(results)


def _scratch(S: Session) -> Session:
    sc = Session(S.model.clone())
    sc.source = "assistant"
    return sc


# ------------------------------------------------------------------------------------------------------------ interpretation
def _facade(S: Session, text: str) -> dict[str, Any]:
    t = text.lower().replace("façade", "facade")
    rows = re.search(r"%s\s*(?:vertical|rows?)" % _NUM, t) or re.search(r"(?:vertical|rows?)\s*(?:divisions?)?\s*(?:of|=|:)?\s*%s" % _NUM, t)
    cols = re.search(r"%s\s*(?:horizontal|columns?)" % _NUM, t)
    mx = re.search(r"max(?:imum)?\.?\s*panel\s*(?:size|width|length|dimension)?\s*(?:of|is|=|:|to|at)?\s*%s\s*%s?" % (_NUM, _LEN), t) or \
        re.search(r"panels?\s*(?:no|not)?\s*(?:larger|bigger|longer|wider)\s*than\s*%s\s*%s?" % (_NUM, _LEN), t)
    wid = re.search(r"%s\s*%s?\s*(?:wide|width|long)" % (_NUM, _LEN), t) or re.search(r"width\s*(?:of|=|:)?\s*%s\s*%s?" % (_NUM, _LEN), t)
    hei = re.search(r"%s\s*%s?\s*(?:high|tall|height)" % (_NUM, _LEN), t) or re.search(r"height\s*(?:of|=|:)?\s*%s\s*%s?" % (_NUM, _LEN), t)
    unit = S.model.d["unit"]
    to_model = lambda m_: m_ / U.METERS_PER_UNIT[unit]
    vals: dict[str, Any] = {}
    notes: list[str] = []
    if mx:
        g = mx.groups()
        vals["maxpanel"] = to_model(_metres(g[0], g[1], "mm"))
    else:
        notes.append("no maximum panel size was given: the template's 1,500 mm is used")
    if wid:
        g = wid.groups()
        vals["width"] = to_model(_metres(g[0], g[1], "m"))
    if hei:
        g = hei.groups()
        vals["height"] = to_model(_metres(g[0], g[1], "m"))
    if rows:
        vals["rows"] = int(float(rows.group(1).replace(",", "")))
    if cols:
        vals["columns"] = int(float(cols.group(1).replace(",", "")))
    return {"values": vals, "notes": notes, "fixed_columns": bool(cols), "fixed_rows": bool(rows)}


def _facade_proposal(S: Session, text: str) -> dict[str, Any]:
    spec = _facade(S, text)
    vals = dict(spec["values"])
    unit = S.model.d["unit"]
    width = vals.get("width", 24000 * U.METERS_PER_UNIT["mm"] / U.METERS_PER_UNIT[unit])
    limit = vals.get("maxpanel", 1500 * U.METERS_PER_UNIT["mm"] / U.METERS_PER_UNIT[unit])
    vals.setdefault("width", width)
    explanation: list[str] = []
    if "columns" not in vals:
        # the smallest number of columns whose panels, measured after the façade is curved, are all within the limit
        start = max(1, math.ceil(width / limit))
        for cols in range(start, start + 16):
            trial = _scratch(S)
            try:
                _apply(trial, [{"kind": "template", "template": "facade", "values": {**vals, "columns": cols}, "label": "Create curved facade"}], "assistant")
                vals["columns"] = cols
                explanation.append("%d columns are the fewest that keep every panel within the limit once the surface is curved (a flat grid needs %d)" % (cols, start))
                break
            except ModellerError as exc:
                last = exc
        else:
            raise ModellerError("no number of columns up to %d keeps the panels within the limit: %s" % (start + 15, last))
    return {"steps": [{"kind": "template", "template": "facade", "values": vals, "label": "Create curved facade"}], "notes": spec["notes"], "explanation": explanation,
            "title": "Create a curved façade (%s columns x %s rows)" % (vals["columns"], vals.get("rows", 24))}


def _set_param(S: Session, text: str) -> dict[str, Any] | None:
    m = re.match(r"\s*(?:please\s+)?(?:set|change|make)\s+(?:the\s+)?(?:parameter\s+)?([A-Za-z_][\w ]*?)\s*(?:to|=|equal to)\s*%s\s*(mm|cm|m|deg(?:rees?)?|°)?\b" % _NUM, text, re.I)
    if not m:
        return None
    want = m.group(1).strip().lower().replace(" ", "")
    params = S.model.d["params"]
    key = next((k for k in params if k.lower().replace(" ", "") == want), None)
    if key is None:
        raise ModellerNotFound("the model has no parameter %r (it has: %s)" % (m.group(1), ", ".join(sorted(params)) or "none")) 
    value, unit = float(m.group(2).replace(",", "")), (m.group(3) or "").lower()
    typ = params[key].get("type")
    if typ == "length":
        value = value * U.METERS_PER_UNIT.get(unit or S.model.d["unit"], U.METERS_PER_UNIT[S.model.d["unit"]]) / U.METERS_PER_UNIT[S.model.d["unit"]]
    elif unit in ("mm", "cm", "m"):
        raise ModellerError("%s is not a length: a unit of %s does not apply" % (key, unit))
    return {"steps": [{"kind": "op", "op": "set_param", "args": {"key": key, "value": value}, "label": "Set %s" % key}], "notes": [], "explanation": [],
            "title": "Set %s to %g" % (key, value)}


def ask(S: Session, request: str) -> dict[str, Any]:
    st = store(S)
    request = (request or "").strip()
    if not request or len(request) > 2000:
        raise ModellerError("write a request of up to 2,000 characters")
    t = request.lower()
    with st.lock:
        msg = {"id": uuid.uuid4().hex[:10], "request": request, "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "language_model": False}
        try:
            if re.search(r"\b(check|validate|inspect)\b", t) and not re.search(r"\b(set|create|make|change)\b", t):
                d = S.run("diagnostics", {})["result"]
                bad = {b: [i["message"] for i in x["issues"] if i["severity"] == "error"] for b, x in d["bodies"].items()}
                msg.update(kind="analysis", body="%d bodies; %s" % (len(bad), "all are valid" if not any(bad.values()) else "problems: %s" % "; ".join("%s: %s" % (b, ", ".join(v)) for b, v in bad.items() if v)))
                st.messages.append(msg)
                return msg
            plan = _set_param(S, request) if re.match(r"\s*(?:please\s+)?(?:set|change|make)\b", t) and "facade" not in t and "façade" not in t else None
            if plan is None and ("facade" in t or "façade" in t) and re.search(r"\b(create|make|add|build|generate|design)\b", t):
                plan = _facade_proposal(S, request)
            if plan is None:
                msg.update(kind="unsupported", body="That request is outside what the Modeller assistant can do here. It is a fixed set of patterns, not a language model. It can: " +
                           "; ".join(i["example"] for i in INTENTS) + ".", capabilities=INTENTS)
                st.messages.append(msg)
                return msg
            # dry run on a scratch copy: what the model would be, and whether it is valid
            trial = _scratch(S)
            _apply(trial, plan["steps"], "assistant")
            diag = trial.run("diagnostics", {})["result"]["bodies"]
            bad = {b: [i["message"] for i in x["issues"] if i["severity"] == "error"] for b, x in diag.items()}
            if any(bad.values()):
                raise ModellerError("the result would not be valid: " + "; ".join("%s: %s" % (b, ", ".join(v)) for b, v in bad.items() if v))
            summary: dict[str, Any] = {"bodies": len(trial.model.d["bodies"]), "revision_after": trial.model.d["revision"]}
            try:
                for b in trial.model.d["bodies"]:
                    rep = trial.run("panel_report", {"body": b})["result"]
                    summary["panels"] = {"count": rep["count"], "longest_edge": rep["longest_edge"], "max_warp": rep["max_warp"], "limit": rep["limits"]["max_panel"], "unit": S.model.d["unit"]}
            except ModellerError:
                pass
            pid = uuid.uuid4().hex[:10]
            p = {"id": pid, "state": "pending", "title": plan["title"], "request": request, "steps": plan["steps"], "notes": plan["notes"], "explanation": plan["explanation"],
                 "revision": S.model.d["revision"], "result": summary, "created": msg["at"], "risk": "normal"}
            st.items[pid] = p
            while len(st.items) > MAX_PROPOSALS:
                st.items.pop(next(iter(st.items)))
            msg.update(kind="proposal", body="%s. Nothing has changed yet: review and approve it." % plan["title"], proposal=pid, result=summary, notes=plan["notes"], explanation=plan["explanation"])
        except (ModellerError, ModellerNotFound) as exc:
            msg.update(kind="failed", body=exc.args[0] if exc.args else str(exc))
        st.messages.append(msg)
        return msg


def _get(S: Session, pid: str) -> dict[str, Any]:
    p = store(S).items.get(pid)
    if p is None:
        raise ModellerNotFound("there is no proposal %s" % pid)
    return p


def approve(S: Session, pid: str, *, expected_revision: int | None = None) -> dict[str, Any]:
    st = store(S)
    with st.lock, S.lock:
        p = _get(S, pid)
        if p["state"] != "pending":
            raise ModellerError("this proposal is %s" % p["state"])
        if S.model.d["revision"] != p["revision"] or (expected_revision is not None and expected_revision != p["revision"]):
            p["state"] = "stale"
            raise ModellerConflict("the model changed since this was proposed (revision %d, now %d): ask again" % (p["revision"], S.model.d["revision"]),
                                   details={"expected": p["revision"], "actual": S.model.d["revision"]})
        try:
            res = _apply(S, p["steps"], "assistant")
        except ModellerError as exc:
            p["state"] = "failed"
            p["error"] = exc.args[0] if exc.args else str(exc)
            raise
        p["state"] = "applied"
        p["applied_revision"] = S.model.d["revision"]
        return {"proposal": Proposals._public(p), "results": res}


def reject(S: Session, pid: str) -> dict[str, Any]:
    p = _get(S, pid)
    if p["state"] != "pending":
        raise ModellerError("this proposal is %s" % p["state"])
    p["state"] = "rejected"
    return Proposals._public(p)
