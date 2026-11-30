"""Assistance modes and project-scoped learning controls.

Four modes, chosen per project and saved in the project file (``manifest["assistance"]``):

* ``disabled``  - optional AI assistance is off: no assistant requests, no agent-made proposals, no suggestions. Everything that protects the project
                  (command validation, rollback, the model check, geometry validation, the integrity checks on save and open) is not part of this and stays on.
* ``manual``    - the assistant answers when you ask a question or run an analysis. Nothing is offered unasked. This is the default, and it is what the assistant
                  did before modes existed.
* ``assisted``  - as manual, and suggestions for what you have selected: the findings of the existing model check and connection check on those elements.
* ``proactive`` - as assisted, and findings that appeared since the last look are raised even for elements you have not selected.

In **every** mode a suggestion is only text. A change to geometry or parameters is a proposal that waits for your approval (``assistant.py``); no mode adds a
way around that, and reading suggestions never changes the project (the revision does not move).

Learning controls (off until you turn them on, per project): while on, your own decisions in this project are counted per kind of finding or proposal
(approved, rejected, dismissed, acted on). Counts only: no text, nothing leaves the project file, no other project sees them, and no model is trained. The
counts have two visible effects and no others: a kind of finding you have dismissed at least ``MIN_EVIDENCE`` times and never acted on is listed last and is not
raised unasked in proactive mode (an error is never held back); and you can read the counts, forget one kind, or reset everything. The report says plainly
when there are too few decisions to say anything and does not claim an improvement it has not measured.

The mode and the counts are settings, not edits: changing them does not move the revision, is not undone by Undo, and does not make pending proposals stale.
"""
from __future__ import annotations

import hashlib
import time
from typing import Any, Mapping, Sequence

from ..tools.errors import BadRequest, Conflict
from ..tools.validation import text

MODES = ("disabled", "manual", "assisted", "proactive")
DEFAULT_MODE = "manual"
DESCRIPTIONS = {
    "disabled": "Optional assistance is off. Security, data-integrity checks and geometry validation stay active.",
    "manual": "The assistant answers when you ask a question or run an analysis.",
    "assisted": "Also suggests what is relevant to your current selection, for example a constraint or connection affected by a change.",
    "proactive": "Also watches for findings that appear after changes and raises them before you ask, for example an approaching regulation threshold.",
}
NOTHING_OFFERED = {"disabled": "Assistance is off for this project.", "manual": "Suggestions are off in Manual mode; ask the assistant or run an analysis."}
MIN_EVIDENCE = 3                    # decisions needed before the counts change anything
MAX_KINDS = 120
MAX_DISMISSED = 200
MAX_SUGGESTIONS = 40
DEFAULT_RETENTION_DAYS = 365
OUTCOMES = ("approved", "rejected", "cancelled", "dismissed", "acted")
_POSITIVE, _NEGATIVE = ("approved", "acted"), ("rejected", "dismissed")
_SEVERITY = {"error": 0, "warning": 1, "info": 2}
LEARNING_STATEMENT = ("Counts of your own decisions in this project only. Stored in this project file, shared with no other project, never sent to an agent, and no model is "
                      "trained from them. Turn learning off or reset it at any time.")


# ----------------------------------------------------------------------------------------------------------------------------- stored state
def _fresh_learning() -> dict[str, Any]:
    return {"enabled": False, "retention_days": DEFAULT_RETENTION_DAYS, "since": None, "kinds": {}}


def state(project: Any) -> dict[str, Any]:
    """The stored settings, completed with defaults and with anything unknown or out of range dropped (an older or hand-edited file opens as Manual)."""
    raw = project.manifest.get("assistance")
    raw = raw if isinstance(raw, Mapping) else {}
    mode = raw.get("mode") if raw.get("mode") in MODES else DEFAULT_MODE
    learning = _fresh_learning()
    got = raw.get("learning")
    if isinstance(got, Mapping):
        learning["enabled"] = got.get("enabled") is True
        days = got.get("retention_days")
        learning["retention_days"] = days if isinstance(days, int) and not isinstance(days, bool) and 1 <= days <= 3650 else DEFAULT_RETENTION_DAYS
        learning["since"] = got.get("since") if isinstance(got.get("since"), (int, float)) else None
        kinds = got.get("kinds")
        if isinstance(kinds, Mapping):
            for kind, row in list(kinds.items())[:MAX_KINDS]:
                if isinstance(kind, str) and isinstance(row, Mapping):
                    clean = {o: max(0, int(row.get(o, 0))) for o in OUTCOMES if isinstance(row.get(o, 0), int) and not isinstance(row.get(o, 0), bool)}
                    clean = {o: clean.get(o, 0) for o in OUTCOMES}
                    clean["last"] = row.get("last") if isinstance(row.get("last"), (int, float)) else 0.0
                    learning["kinds"][kind[:80]] = clean
    dismissed = raw.get("dismissed")
    dismissed = {k: v for k, v in list(dismissed.items())[-MAX_DISMISSED:] if isinstance(k, str) and isinstance(v, int)} if isinstance(dismissed, Mapping) else {}
    return {"format": 1, "mode": mode, "learning": learning, "dismissed": dismissed}


def _write(project: Any, st: Mapping[str, Any]) -> None:
    project.manifest["assistance"] = {"format": 1, "mode": st["mode"], "learning": st["learning"], "dismissed": dict(st["dismissed"])}
    project.dirty = True                                           # saved with the project, but not an edit: no revision, no undo entry


def mode_of(project: Any) -> str:
    return state(project)["mode"]


def require_enabled(project: Any, what: str = "use the assistant") -> None:
    if mode_of(project) == "disabled":
        raise Conflict(f"Assistance is off for this project, so it cannot {what}", hint="Choose Manual, Assisted or Proactive to turn it on")


def summary(project: Any) -> dict[str, Any]:
    st = state(project)
    return {"mode": st["mode"], "learning": st["learning"]["enabled"]}


def get(project: Any) -> dict[str, Any]:
    st = state(project)
    return {"mode": st["mode"], "default": DEFAULT_MODE, "modes": [{"id": m, "description": DESCRIPTIONS[m]} for m in MODES],
            "approval": "In every mode a change to geometry or parameters needs your approval; suggestions are text only.",
            "learning": learning_report(project), "dismissed": len(st["dismissed"])}


def set_mode(project: Any, mode: Any) -> dict[str, Any]:
    if mode not in MODES:
        raise BadRequest(f"Unknown assistance mode '{mode}'", details={"modes": list(MODES)})
    st = state(project)
    changed = st["mode"] != mode
    st["mode"] = mode
    _write(project, st)
    withdrawn = 0
    if mode == "disabled" and changed:
        from .assistant import ASSISTANT                                            # lazy: assistant.py imports this module
        withdrawn = ASSISTANT.withdraw_pending(project, "Assistance was turned off for this project.")
    if changed:
        project._assistance_baseline = None                                      # what counts as "new" starts again from the next look
    out = get(project)
    out["withdrawn_proposals"] = withdrawn
    return out


# ------------------------------------------------------------------------------------------------------------------------------ suggestions
def _item(source: str, check: str, ref: str, severity: str, message: str, fixable: bool, revision: int) -> dict[str, Any]:
    key = hashlib.sha1(f"{source}|{check}|{ref}|{message}".encode("utf-8")).hexdigest()[:16]
    return {"key": key, "kind": f"{source}:{check}", "source": source, "ref": ref, "severity": severity if severity in _SEVERITY else "info",
            "message": message, "fixable": fixable, "revision": revision}


def _findings(project: Any) -> tuple[list[dict[str, Any]], list[str]]:
    """Every finding of the project's own checks at this revision, cached per revision. The second value names a check that could not run, never silently."""
    cached = project._cache.get("assistance_findings")
    if cached and cached[0] == project.revision:
        return cached[1], cached[2]
    revision, items, unavailable = project.revision, [], []
    try:
        for i in project.check()["issues"]:
            items.append(_item("model check", str(i.get("category") or "check"), str(i.get("ref") or ""), str(i.get("severity") or "info"), str(i.get("message") or ""), False, revision))
    except Exception as exc:                                                         # noqa: BLE001  - reported, not hidden
        unavailable.append(f"model check: {type(exc).__name__}: {str(exc)[:120]}")
    try:
        from . import connections as CX
        for f in CX.DIAGNOSER.diagnose(project, None, list(CX.DOMAINS))["findings"]:
            items.append(_item("connections", str(f.get("check") or f.get("domain") or "connection"), str(f.get("ref") or ""), str(f.get("severity") or "info"),
                               str(f.get("message") or ""), bool(f.get("fix")), revision))
    except Exception as exc:                                                         # noqa: BLE001
        unavailable.append(f"connection check: {type(exc).__name__}: {str(exc)[:120]}")
    seen, unique = set(), []
    for it in items:
        if it["key"] not in seen:
            seen.add(it["key"])
            unique.append(it)
    project._cache["assistance_findings"] = (revision, unique, unavailable)
    return unique, unavailable


def _stats(row: Mapping[str, Any] | None) -> dict[str, Any]:
    row = row or {}
    good, bad = sum(int(row.get(o, 0)) for o in _POSITIVE), sum(int(row.get(o, 0)) for o in _NEGATIVE)
    n = good + bad
    return {"decisions": n, "useful": good, "not_useful": bad, "useful_rate": round(good / n, 3) if n >= MIN_EVIDENCE else None,
            "evidence": "enough" if n >= MIN_EVIDENCE else f"too few decisions ({n} of {MIN_EVIDENCE})"}


def _usually_dismissed(learning: Mapping[str, Any], kind: str, severity: str = "warning") -> bool:
    if not learning["enabled"] or severity == "error":                              # what the counts say never touches an error
        return False
    row = learning["kinds"].get(kind)
    return bool(row) and row["dismissed"] >= MIN_EVIDENCE and row["acted"] == 0 and row["approved"] == 0


def suggestions(project: Any, selection: Sequence[str] | None = None) -> dict[str, Any]:
    """What the current mode offers: nothing in Disabled and Manual; the findings on the selection in Assisted; those plus new findings anywhere in Proactive.
    Read-only: the project is not changed and the revision does not move."""
    st = state(project)
    mode = st["mode"]
    base = {"mode": mode, "revision": project.revision, "suggestions": [], "unavailable": [], "adapted": [],
            "approval": "These are suggestions only. Changing geometry or parameters always needs your approval."}
    if mode in NOTHING_OFFERED:
        return {**base, "note": NOTHING_OFFERED[mode]}
    ids = {s for s in (selection or []) if isinstance(s, str)}
    items, unavailable = _findings(project)
    base["unavailable"] = list(unavailable)
    learning = st["learning"]
    dismissed = st["dismissed"]
    new_keys: set[str] = set()
    note = ""
    if mode == "proactive":
        now = {i["key"] for i in items}
        baseline = getattr(project, "_assistance_baseline", None)
        if baseline is None:
            project._assistance_baseline = {"revision": project.revision, "keys": now, "new": set()}
            note = "Watching from this point: findings that appear after your next change are raised here."
        elif baseline["revision"] == project.revision:
            new_keys = set(baseline["new"])
        else:
            new_keys = now - baseline["keys"]
            project._assistance_baseline = {"revision": project.revision, "keys": now, "new": new_keys}
    out, adapted = [], []
    for it in items:
        if it["key"] in dismissed:
            continue
        selected, is_new = it["ref"] in ids, it["key"] in new_keys
        if not selected and not is_new:
            continue
        row = dict(it, selected=selected, new=is_new, usually_dismissed=_usually_dismissed(learning, it["kind"], it["severity"]))
        if row["usually_dismissed"]:
            if not selected:
                adapted.append({"kind": it["kind"], "effect": "not raised unasked", "reason": f"you dismissed this kind {learning['kinds'][it['kind']]['dismissed']} times and never acted on it"})
                continue
            adapted.append({"kind": it["kind"], "effect": "listed last", "reason": f"you dismissed this kind {learning['kinds'][it['kind']]['dismissed']} times and never acted on it"})
        out.append(row)
    out.sort(key=lambda r: (r["usually_dismissed"], _SEVERITY[r["severity"]], not r["selected"], r["kind"], r["ref"]))
    return {**base, "suggestions": out[:MAX_SUGGESTIONS], "truncated": max(0, len(out) - MAX_SUGGESTIONS), "adapted": adapted[:20], "note": note}


def feedback(project: Any, key: Any, outcome: Any) -> dict[str, Any]:
    """The person's verdict on one suggestion: dismiss it (it stays hidden until its message changes) or say they acted on it; ``restore`` brings every dismissed one back."""
    if outcome == "restore":
        st = state(project)
        n = len(st["dismissed"])
        st["dismissed"] = {}
        _write(project, st)
        return {"restored": n}
    if outcome not in ("dismissed", "acted"):
        raise BadRequest("outcome must be 'dismissed', 'acted' or 'restore'")
    key = text(key, "key", 40)
    items, _ = _findings(project)
    found = next((i for i in items if i["key"] == key), None)
    st = state(project)
    if outcome == "dismissed":
        st["dismissed"][key] = project.revision
        while len(st["dismissed"]) > MAX_DISMISSED:
            st["dismissed"].pop(next(iter(st["dismissed"])))
    if found is not None:
        _count(st["learning"], found["kind"], outcome)
    _write(project, st)
    return {"key": key, "outcome": outcome, "counted": bool(found is not None and st["learning"]["enabled"])}


# ---------------------------------------------------------------------------------------------------------------------------------- learning
def _prune(learning: dict[str, Any]) -> None:
    horizon = time.time() - learning["retention_days"] * 86400
    for kind in [k for k, row in learning["kinds"].items() if row["last"] < horizon]:
        del learning["kinds"][kind]


def _count(learning: dict[str, Any], kind: str, outcome: str) -> None:
    if not learning["enabled"] or outcome not in OUTCOMES:
        return
    _prune(learning)
    if kind not in learning["kinds"] and len(learning["kinds"]) >= MAX_KINDS:
        oldest = min(learning["kinds"], key=lambda k: learning["kinds"][k]["last"])
        del learning["kinds"][oldest]
    row = learning["kinds"].setdefault(kind[:80], {**{o: 0 for o in OUTCOMES}, "last": 0.0})
    row[outcome] += 1
    row["last"] = time.time()


def learn_proposal(project: Any, proposal: Mapping[str, Any], outcome: str) -> None:
    """Called by the assistant when the person decides a proposal. Never raises: counting must not change what the decision does."""
    try:
        st = state(project)
        if not st["learning"]["enabled"]:
            return
        task = str(proposal.get("task") or "proposal").split(":", 1)[0].strip()[:60] or "proposal"
        _count(st["learning"], f"proposal:{task}", outcome)
        _write(project, st)
    except Exception:                                                              # noqa: BLE001
        return


def learning_report(project: Any) -> dict[str, Any]:
    st = state(project)
    learning = st["learning"]
    _prune(learning)
    kinds = [{"kind": k, **{o: row[o] for o in OUTCOMES}, **_stats(row), "last": row["last"],
              "effect": ("listed last, not raised unasked (errors are still shown)" if _usually_dismissed(learning, k) and k.startswith(("model check:", "connections:")) else None)}
             for k, row in sorted(learning["kinds"].items())]
    return {"enabled": learning["enabled"], "since": learning["since"], "retention_days": learning["retention_days"], "min_evidence": MIN_EVIDENCE, "kinds": kinds,
            "statement": LEARNING_STATEMENT, "improvement_measured": False,
            "note": "These are counts of your decisions. They show what you accepted or dismissed; they do not show that suggestions have become better, and no such claim is made."}


def learning_set(project: Any, *, enabled: Any = None, retention_days: Any = None, forget: Any = None, reset: Any = None) -> dict[str, Any]:
    """Turn counting on or off, set how long a count is kept, forget one kind, or erase everything counted. Turning it off keeps the counts (so it can be
    resumed) but they have no effect while off; reset erases them."""
    st = state(project)
    learning = st["learning"]
    if enabled is not None:
        if not isinstance(enabled, bool):
            raise BadRequest("enabled must be true or false")
        if enabled and not learning["enabled"]:
            learning["since"] = time.time()
        learning["enabled"] = enabled
    if retention_days is not None:
        if not isinstance(retention_days, int) or isinstance(retention_days, bool) or not 1 <= retention_days <= 3650:
            raise BadRequest("retention_days must be a whole number from 1 to 3650")
        learning["retention_days"] = retention_days
    if forget is not None:
        kind = text(forget, "forget", 80)
        if kind not in learning["kinds"]:
            raise BadRequest(f"Nothing is counted for '{kind}'")
        del learning["kinds"][kind]
    if reset is True:
        learning["kinds"] = {}
        learning["since"] = time.time() if learning["enabled"] else None
        st["dismissed"] = {}
    _write(project, st)
    return learning_report(project)


def on_copy(manifest: dict[str, Any]) -> None:
    """A Save As copy is a different project: it keeps the mode but starts with no counts and no dismissals (they were this project's decisions)."""
    raw = manifest.get("assistance")
    if isinstance(raw, dict):
        raw["learning"] = _fresh_learning()
        raw["dismissed"] = {}
