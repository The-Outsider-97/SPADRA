"""Corrective proposals for a non-compliant finding.

A correction is computed from the rule's own expression, tried on a throw-away copy of the project, and offered as a *proposal* (``assistant.propose_commands``) that a person
reviews and applies. Nothing here changes the project. Applying is the assistant's all-or-nothing run, which this module backs with two promises:

* before anything is offered, the correction is run on a copy and the engine is run again: the finding must be resolved there, no other element may become non-compliant and the model
  check may not gain an error; otherwise no proposal is made and the reason is given;
* after it is applied, the same engine is run on the real project (``post_check``): if the finding is not resolved, or something else got worse, the assistant undoes the change.
"""
from __future__ import annotations

import math
from collections import Counter
from typing import Any, Mapping

from ...tools.errors import BadRequest, Conflict, NotFound
from . import datasets as DS
from . import engine as EN
from . import expr as X
from . import facts as FC
from . import safety as SAFE

_UNIT_PER_M = {"m": 1.0, "mm": 1000.0, "cm": 100.0}


def _dataset(project: Any, report: Mapping[str, Any]) -> DS.Dataset:
    pin = (report.get("config") or {}).get("dataset")
    ds, why = DS.select(report["config"]["jurisdiction"], report["config"].get("reference_date"), pin=pin)
    if ds is None or not ds.usable or ds.verification == "failed":
        raise Conflict(why or "The regulation dataset is not usable")
    if ds.describe() != report.get("dataset"):
        raise Conflict("The regulation dataset changed; check again")
    return ds


def _rule(ds: DS.Dataset, rule_id: str) -> Mapping[str, Any]:
    for r in ds.data["rules"]:
        if r["id"] == rule_id:
            return r
    raise NotFound("The dataset has no such rule")


def compute(project: Any, report: Mapping[str, Any], finding: Mapping[str, Any], correction_id: str | None = None) -> dict[str, Any]:
    """The correction for a finding: which parameter, from what, to what (in the parameter's own unit). Raises ``Conflict`` with a reason when there is none."""
    if report.get("state") != "ok":
        raise Conflict("Regulation assistance is not ready: " + str(report.get("reason") or report.get("state")))
    if report.get("complete") is not True:
        raise Conflict("The regulation report is incomplete; no automatic correction is safe")
    if finding["status"] != "non_compliant":
        raise Conflict(f"Only a non-compliant finding has a correction; this one is {finding['status'].replace('_', ' ')}")
    if not finding["correctable"]:
        raise Conflict(finding.get("correction_note") or "This finding has no correction")
    ds = _dataset(project, report)
    rule = _rule(ds, finding["rule"])
    options = [c for c in rule.get("corrections") or [] if "non_compliant" in (c.get("for") or ["non_compliant"])]
    if correction_id:
        options = [c for c in options if c["id"] == correction_id]
    if not options:
        raise Conflict("The rule defines no such correction")
    corr = options[0]
    idx = FC.Index(project)
    ef = FC.door_facts(idx, finding["element"]) if finding["category"] == "door" else None
    if ef is None:
        raise Conflict("Corrections are only defined for doors")
    facts = {**FC.project_facts(report["config"]), **ef.values}
    try:
        target_m = X.evaluate(corr["new_value"], facts, ds.tables)
    except (X.Missing, X.ExprError) as exc:
        raise Conflict(f"The correction cannot be computed ({exc})") from exc
    from ..assistant import ASSISTANT
    row = ASSISTANT._all_rows(project.properties({"model": finding["element"]})).get(corr["key"])
    if row is None or row.get("type") != "number" or row.get("unit") not in _UNIT_PER_M:
        raise Conflict(f"The element has no editable numeric '{corr['key']}' parameter in a known unit")
    factor = _UNIT_PER_M[row["unit"]]
    new_value = round(float(target_m) * factor, 6)
    current = float(row["value"])
    if not math.isfinite(new_value) or not math.isfinite(current):
        raise Conflict("The correction does not have finite numeric values")
    if new_value <= current + 1e-9:
        raise Conflict(f"The rule's correction ({new_value:g} {row['unit']}) is not larger than the current {corr['key']} ({current:g} {row['unit']}), so it would not resolve this finding")
    return {"id": corr["id"], "label": corr.get("label", corr["id"]), "key": corr["key"], "unit": row["unit"], "from": current, "to": new_value, "side_effects": corr.get("side_effects"),
            "step": {"op": "model.set_property", "params": {"id": finding["element"], "key": corr["key"], "value": new_value}}}


def preview(project: Any, finding_id: str, correction_id: str | None = None) -> dict[str, Any]:
    """Try the correction on a copy and say what would happen. Raises ``Conflict`` when it should not be offered. Changes nothing."""
    report = EN.evaluate(project, use_cache=False)
    finding = EN.finding(report, finding_id)
    if finding is None:
        raise NotFound("There is no such finding at this revision; check again")
    corr = compute(project, report, finding, correction_id)
    baseline_errors = SAFE.model_errors(project.check())
    scratch = project.scratch()
    try:
        scratch.execute(corr["step"]["op"], corr["step"]["params"])
    except Exception as exc:                                                       # noqa: BLE001 - the project refuses it: say why
        raise Conflict(f"The project would refuse this correction: {getattr(exc, 'message', None) or exc}") from exc
    after = EN.evaluate(scratch, use_cache=False)
    problems = SAFE.regressions(report, after, finding_id)
    after_errors = SAFE.model_errors(scratch.check())
    if Counter(map(tuple, after_errors)) - Counter(map(tuple, baseline_errors)):
        problems.append("The correction introduces model-check errors")
    if problems:
        raise Conflict("Tried on a copy, the correction is not safe: " + "; ".join(problems[:5]))
    again = EN.finding(after, finding_id)
    return {"finding": finding, "correction": corr, "predicted": {k: again[k] for k in ("status", "value", "limit", "headroom", "explanation")},
            "report_revision": report["revision"], "dataset": report["dataset"], "config": report["config"],
            "before_sha256": SAFE.fingerprint(report), "after_sha256": SAFE.fingerprint(after),
            "model_errors_after_sha256": SAFE.digest(after_errors), "model_errors_before_sha256": SAFE.digest(baseline_errors)}


def propose(project: Any, finding_id: str, correction_id: str | None = None) -> dict[str, Any]:
    """Make the proposal (the assistant's message with the proposal in it). Raises ``Conflict`` when the correction should not be offered."""
    from ..assistant import ASSISTANT
    pre = preview(project, finding_id, correction_id)
    f, c = pre["finding"], pre["correction"]
    unit = c["unit"]
    title = f"{c['label']}: {f['element_name']} {c['key']} {c['from']:g} → {c['to']:g} {unit}"
    why = (f"{f['explanation']} Setting the {c['key']} to {c['to']:g} {unit} is predicted to give: {pre['predicted']['explanation']}"
           + (f" Side effects to check: {c['side_effects']}" if c.get("side_effects") else ""))
    evidence = {"finding": f["id"], "rule": f["rule"], "citation": f["citation"],
                "dataset": {k: pre["dataset"].get(k) for k in ("id", "version", "sha256", "verification", "source_url", "checked")},
                "context": {k: pre["config"].get(k) for k in ("jurisdiction", "project_status", "building_function", "reference_date", "accept_unverified")},
                "element": f["element"], "value": f["value"], "limit": f["limit"], "unit": f["unit"], "correction": c["id"],
                "parameter": {k: c[k] for k in ("key", "from", "to", "unit")}, "predicted": pre["predicted"],
                "before_sha256": pre["before_sha256"], "after_sha256": pre["after_sha256"]}
    return ASSISTANT.propose_commands(project, source="regulation", title=title, explanation=why, steps=[c["step"]], targets=[f["element"]], evidence=evidence,
                                      evidence_kind="regulation.finding", risk="medium", post_check={"kind": "regulation", "finding": f["id"],
                                          "before_sha256": pre["before_sha256"], "after_sha256": pre["after_sha256"],
                                          "model_errors_before_sha256": pre["model_errors_before_sha256"],
                                          "model_errors_after_sha256": pre["model_errors_after_sha256"]})


def preflight(project: Any, proposal: Mapping[str, Any]) -> None:
    """Do not execute an approval if the dataset or model evidence changed outside the revision fence."""
    chk = proposal["post_check"]
    report = EN.evaluate(project, use_cache=False)
    if report.get("complete") is not True or SAFE.fingerprint(report) != chk.get("before_sha256"):
        raise Conflict("The regulation evidence changed or is incomplete; request a fresh correction")
    if SAFE.digest(SAFE.model_errors(project.check())) != chk.get("model_errors_before_sha256"):
        raise Conflict("The model-check evidence changed; request a fresh correction")


def post_check(project: Any, proposal: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Require the full predicted report and model-check errors to match inside the rollback boundary."""
    chk = proposal["post_check"]
    report = EN.evaluate(project, use_cache=False)
    again = EN.finding(report, chk["finding"])
    ev = proposal.get("evidence") or {}
    ok = again is not None and again["status"] in ("compliant", "approaching_limit")
    actual_sha = SAFE.fingerprint(report)
    errors_sha = SAFE.digest(SAFE.model_errors(project.check()))
    return [
        {"label": f"{ev.get('citation', 'regulation')} finding resolved", "wanted": "compliant", "found": again["status"] if again else "finding no longer exists", "ok": bool(ok), "strict": True},
        {"label": "complete predicted regulation evidence", "wanted": chk.get("after_sha256"), "found": actual_sha,
         "ok": report.get("complete") is True and actual_sha == chk.get("after_sha256"), "strict": True},
        {"label": "model-check errors match safe preview", "wanted": chk.get("model_errors_after_sha256"), "found": errors_sha,
         "ok": errors_sha == chk.get("model_errors_after_sha256"), "strict": True},
    ]
