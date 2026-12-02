"""Deterministic evidence and regression checks shared by regulation preview and approval."""
from __future__ import annotations

import hashlib
import json
import math
from typing import Any, Mapping

_RESOLVED = frozenset({"compliant", "approaching_limit"})
_RANK = {"compliant": 0, "approaching_limit": 1, "non_compliant": 2}


def digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")).hexdigest()


def fingerprint(report: Mapping[str, Any]) -> str:
    """Bind approval to exact rule evidence, not revision or timing on a scratch copy."""
    return digest({"state": report.get("state"), "complete": report.get("complete"), "config": report.get("config"),
                   "dataset": report.get("dataset"), "findings": sorted(report.get("findings", []), key=lambda f: f["id"])})


def model_errors(check: Mapping[str, Any]) -> list[list[str]]:
    return sorted([str(i.get(k, "")) for k in ("category", "ref", "message")] for i in check.get("issues", []) if i.get("severity") == "error")


def _finite_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def regressions(before: Mapping[str, Any], after: Mapping[str, Any], target: str) -> list[str]:
    """Fail closed if a correction loses evidence, worsens another check or fails its target."""
    if any(r.get("state") != "ok" or r.get("complete") is not True for r in (before, after)):
        return ["Regulation report is unavailable or incomplete"]
    if before.get("dataset") != after.get("dataset") or before.get("config") != after.get("config"):
        return ["Regulation dataset or applicability context changed"]
    old = {f["id"]: f for f in before["findings"]}
    new = {f["id"]: f for f in after["findings"]}
    if target not in old or target not in new or new[target].get("status") not in _RESOLVED:
        return ["Correction does not resolve the finding"]
    out: list[str] = []
    for fid, f in old.items():
        if fid == target:
            continue
        g = new.get(fid)
        if g is None:
            out.append(f"Finding {fid} disappeared")
            continue
        a, b = f.get("status"), g.get("status")
        if a != b and (b not in _RANK or (a in _RANK and _RANK[b] > _RANK[a])):
            out.append(f"Finding {fid} worsened or lost applicability: {a} -> {b}")
        elif b in ("non_compliant", "approaching_limit"):
            h1, h2 = f.get("headroom"), g.get("headroom")
            if a in _RANK and (not _finite_number(h1) or not _finite_number(h2) or h2 < h1 - 1e-9):
                out.append(f"Finding {fid} has less headroom")
    for fid, g in new.items():
        if fid not in old and g.get("status") not in ("compliant", "not_applicable"):
            out.append(f"New unresolved or adverse finding {fid}")
    return out
