"""Typed numerical integrity at SPADRA's authoritative boundaries.

This is **not** a second parameter schema. SGEO's :mod:`parameters` module (dimension-checked quantities, bounds, ``read_only``, dependency graph, cycle detection)
remains the one authority for formulas and units. This module adds only what the command boundary was missing:

* :func:`scan`  walks any request payload and reports every value that is not a finite number or is larger than :data:`PAYLOAD_LIMIT`;
* :func:`quantity`  reads a number *or* a unit-bearing text (``"900 mm"``, ``"2 m + 300 mm"``) with SGEO's own evaluator, checks that its physical dimension is the
  one the parameter needs, and returns SI;
* :func:`issue`  is the one shape of a numerical finding: the operation, the offending parameter, the expected constraint, the actual value and what may be done about it;
* :data:`TOLERANCES`  the tolerance each kind of comparison uses, with the reason. Nothing here clips or rounds a user's number: a value is accepted as typed or refused.

``Project.execute`` calls :func:`require_finite` before any command runs, so a ``NaN``, an infinity or an overflowing number is refused by name at the door, in
the same transaction rules as every other refusal (nothing changes). Commands keep their own, tighter, range checks (``tools.validation.number``).
"""
from __future__ import annotations

import math
import re
from typing import Any, Iterator, Mapping

from ..tools.errors import BadRequest

MAX_MAGNITUDE = 1.0e12            # SGEO's default parameter bound, applied to every typed quantity in SI; project coordinates are limited to 1e9 drawing units by ``project._finite``
PAYLOAD_LIMIT = 1.0e18            # any number anywhere in a request. Deliberately far above MAX_MAGNITUDE: a derived value such as a volume in mm3 (6 m3 is 6e9 mm3, a 6 000 m3 building is 6e12) is legitimate
                                  # data, so this gate only stops overflow and garbage; unit sanity is checked where the unit is known (quantity, and each command's own range)
MAX_DEPTH = 24                    # a request is data, not a graph: deeper nesting is refused rather than walked
MAX_NODES = 400_000               # numbers and containers inspected per request (a 10,000-point polyline is 20,000)

#: Tolerance for each kind of comparison, and why that value. Used by verification code; user values are never rounded to these.
TOLERANCES: dict[str, tuple[float, str]] = {
    "length_m": (1e-6, "1 micrometre: far below construction tolerance (mm) and far above double-precision noise on 1e3 m coordinates (~1e-13 m)"),
    "angle_rad": (1e-9, "about 2e-4 arc-seconds: round-trip error of a rotation matrix on unit vectors is ~1e-15"),
    "volume_rel": (1e-9, "relative: the kernel's own volume checks use the same order; a Boolean's tessellation error is reported separately, never hidden in this"),
    "area_rel": (1e-9, "relative, as volume"),
    "dimension_locked_drawing": (1e-6, "drawing units: the existing dimension-lock verification tolerance (dimension_links.VERIFY_TOL)"),
}


def issue(code: str, operation: str, parameter: str, expected: str, actual: Any, remediation: str, *, severity: str = "error", **extra: Any) -> dict[str, Any]:
    """One numerical finding in the shape every diagnostic of the supervised pipeline uses (``code``/``severity``/``message`` as ``opgraph.diag`` plus the structured fields)."""
    shown = actual if isinstance(actual, (int, float, str, bool)) or actual is None else repr(actual)
    if isinstance(shown, float) and not math.isfinite(shown):
        shown = repr(shown)                                           # JSON cannot carry NaN or an infinity
    out = {"code": code, "severity": severity, "op": operation, "parameter": parameter, "expected": expected, "actual": shown, "remediation": remediation,
           "message": f"{operation}: {parameter} must be {expected}; it is {shown}"}
    out.update(extra)
    return out


def _walk(value: Any, path: str, depth: int, budget: list[int]) -> Iterator[tuple[str, Any]]:
    budget[0] -= 1
    if budget[0] < 0:
        raise BadRequest("The request holds too many values to check", details={"limit": MAX_NODES})
    if depth > MAX_DEPTH:
        raise BadRequest(f"The request is nested more than {MAX_DEPTH} levels deep at {path or '(root)'}", details={"parameter": path})
    if isinstance(value, Mapping):
        for k, v in value.items():
            yield from _walk(v, f"{path}.{k}" if path else str(k), depth + 1, budget)
    elif isinstance(value, (list, tuple)):
        for i, v in enumerate(value):
            yield from _walk(v, f"{path}[{i}]", depth + 1, budget)
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        yield path, value


def scan(params: Any, operation: str = "") -> list[dict[str, Any]]:
    """Every number in a payload that is not finite or exceeds :data:`PAYLOAD_LIMIT`, as structured issues (empty when the payload is sound). Booleans are not numbers."""
    out: list[dict[str, Any]] = []
    for path, v in _walk(params, "", 0, [MAX_NODES]):
        if isinstance(v, float) and not math.isfinite(v):
            out.append(issue("numeric.not_finite", operation, path, "a finite number", v, "Send a real number; NaN and infinity are never valid dimensions"))
        elif abs(v) > PAYLOAD_LIMIT:
            out.append(issue("numeric.overflow", operation, path, f"no larger than {PAYLOAD_LIMIT:g} in magnitude", v,
                             "Check the unit: a value this large is almost certainly millimetres sent as metres, or the reverse"))
    return out


def require_finite(params: Any, operation: str) -> None:
    """Raise ``BadRequest`` naming the first offending parameter (and listing the rest) before any command touches the project."""
    found = scan(params, operation)
    if found:
        first = found[0]
        raise BadRequest(first["message"], hint=first["remediation"], details={"issues": found[:20], "count": len(found), "operation": operation})


def _evaluate(text: str) -> Any:
    from src.utils.spatial_formats.sgeo import parameters as SP
    from src.utils.spatial_formats.common.errors import SpatialFormatError
    try:
        return SP, SP.evaluate_expression(text, {})
    except SpatialFormatError as exc:
        raise BadRequest(str(exc)) from exc


def quantity(value: Any, dimension: str, parameter: str, *, operation: str = "", default_unit: str = "m", lo: float | None = None, hi: float | None = None,
             positive: bool = False) -> float:
    """``value`` in SI (metres, radians, m², m³) as a number of the physical ``dimension`` (``length``, ``angle``, ``area``, ``volume``, ``dimensionless``).

    A plain number is read in ``default_unit`` (``mm``, ``cm``, ``m``, ``deg``, ``rad``); a text is evaluated by SGEO's expression engine, so ``"900 mm"`` and ``"2 m + 30 cm"`` are
    lengths and ``"2 m + 5 deg"`` is refused as a dimension mismatch. Booleans, NaN, infinities, results beyond :data:`MAX_MAGNITUDE`, and (with ``positive``) zero or negative values
    are refused with a structured error that names the parameter; nothing is clipped.
    """
    def fail(expected: str, actual: Any, fix: str, code: str = "numeric.invalid") -> BadRequest:
        i = issue(code, operation, parameter, expected, actual, fix)
        return BadRequest(i["message"], hint=fix, details={"issues": [i], "operation": operation})

    if isinstance(value, bool) or value is None:
        raise fail(f"a {dimension} (a number or text such as '900 mm')", value, "Send a number or a quantity with a unit")
    if isinstance(value, (int, float)):
        if not math.isfinite(value):
            raise fail("a finite number", value, "NaN and infinity are never valid dimensions", "numeric.not_finite")
        unit = {"mm": 0.001, "cm": 0.01, "m": 1.0, "in": 0.0254, "ft": 0.3048, "deg": math.pi / 180.0, "rad": 1.0, "": 1.0}
        if default_unit not in unit:
            raise fail("a known default unit", default_unit, "Use mm, cm, m, in, ft, deg or rad")
        si = float(value) * unit[default_unit]
        got = dimension
    elif isinstance(value, str):
        try:
            SP, q = _evaluate(value)
        except BadRequest as exc:                                                    # SGEO's own message (unit mismatch, unknown unit, syntax) becomes a structured issue
            raise fail(f"a {dimension} written with valid units", f"{value!r}: {exc}", "Fix the expression: every term needs a compatible unit", "numeric.expression") from exc
        got = SP.dimension_name(q.dimension)
        si = float(q.value)
        if got != dimension and not (dimension == "dimensionless" and got in ("number", "dimensionless")):
            raise fail(f"a {dimension}", f"{value!r} is a {got}", f"Give a {dimension}, for example with the right unit", "numeric.dimension_mismatch")
    else:
        raise fail(f"a {dimension}", type(value).__name__, "Send a number or a quantity with a unit")
    if not math.isfinite(si) or abs(si) > MAX_MAGNITUDE:
        raise fail(f"finite and no larger than {MAX_MAGNITUDE:g}", si, "Check the unit", "numeric.overflow")
    if positive and si <= 0.0:
        raise fail("greater than zero", si, "A zero or negative size is not a dimension", "numeric.not_positive")
    if lo is not None and si < lo:
        raise fail(f"at least {lo:g}", si, "Choose a larger value", "numeric.range")
    if hi is not None and si > hi:
        raise fail(f"at most {hi:g}", si, "Choose a smaller value", "numeric.range")
    return si


def same(a: float, b: float, kind: str = "length_m") -> bool:
    """Whether two SI values agree within the documented tolerance for ``kind`` (relative kinds scale with the larger magnitude)."""
    tol = TOLERANCES[kind][0]
    if kind.endswith("_rel"):
        return abs(a - b) <= tol * max(abs(a), abs(b), 1e-300)
    return abs(a - b) <= tol


_NEED = re.compile(r"^(?P<label>[A-Za-z_][\w .\[\]-]*?) (?P<need>(?:must|cannot|needs|should|is|has)\b.*)$", re.S)
_AXES = {"x": 0, "y": 1, "z": 2}


def _leaves(value: Any, path: str = "", depth: int = 0) -> Iterator[tuple[str, Any]]:
    if depth > MAX_DEPTH:
        return
    if isinstance(value, Mapping):
        for k, v in value.items():
            yield from _leaves(v, f"{path}.{k}" if path else str(k), depth + 1)
    elif isinstance(value, (list, tuple)):
        for i, v in enumerate(value):
            yield from _leaves(v, f"{path}[{i}]", depth + 1)
    else:
        yield path, value


def describe(exc: BaseException, operation: str, params: Any) -> BaseException:
    """Give a validation error raised by a command the same structured shape as the gateway's own (operation, parameter, expected, actual, remediation).

    The command's message is kept as ``expected`` word for word; the parameter is found by the label the command used (``end.x`` is ``end[0]``, ``height`` is the request's ``height``).
    When the label matches nothing in the request the parameter is reported as the label itself, never guessed."""
    details = getattr(exc, "details", None)
    if isinstance(details, Mapping) and details.get("issues"):
        return exc
    msg = str(exc)
    m = _NEED.match(msg)
    label = m.group("label") if m else ""
    need = m.group("need") if m else msg
    found: tuple[str, Any] | None = None
    if label:
        base, _, comp = label.partition(".")
        want = {label}
        if comp in _AXES:
            want.add(f"{base}[{_AXES[comp]}]")
        for p, v in _leaves(params):
            if p in want or p.rsplit(".", 1)[-1] in want or (comp == "" and re.sub(r"\[\d+\]", "", p).rsplit(".", 1)[-1] == label):
                found = (p, v)
                break
    actual = repr(found[1])[:80] if found else "(not found in the request)"
    i = issue("input.invalid", operation, found[0] if found else (label or "(request)"), need, actual, getattr(exc, "hint", None) or "Correct the value and send the command again")
    try:
        exc.details = {**(dict(details) if isinstance(details, Mapping) else {}), "issues": [i], "operation": operation}
    except AttributeError:
        pass
    return exc


class Tracked(dict):
    """A request's parameters that remember which keys a command looked at. Commands read the parameters they know and silently ignore the rest, so a misspelt key (``hieght``)
    changes nothing and nothing says so; in strict mode :func:`require_all_read` turns that into a refusal that names the key and the nearest one the command did read. Iterating,
    copying or unpacking the parameters counts as reading all of them (a command that does that has taken responsibility for every key)."""

    def __init__(self, data: Mapping[str, Any]) -> None:
        super().__init__(data)
        self.read: set[str] = set()

    def __getitem__(self, key: Any) -> Any:
        self.read.add(key)
        return super().__getitem__(key)

    def get(self, key: Any, default: Any = None) -> Any:
        self.read.add(key)
        return super().get(key, default)

    def __contains__(self, key: Any) -> bool:
        self.read.add(key)
        return super().__contains__(key)

    def pop(self, key: Any, *default: Any) -> Any:
        self.read.add(key)
        return super().pop(key, *default)

    def setdefault(self, key: Any, default: Any = None) -> Any:
        self.read.add(key)
        return super().setdefault(key, default)

    def _all(self) -> None:
        self.read.update(dict.keys(self))

    def __iter__(self):
        self._all()
        return super().__iter__()

    def keys(self):
        self._all()
        return super().keys()

    def items(self):
        self._all()
        return super().items()

    def values(self):
        self._all()
        return super().values()

    def copy(self):
        self._all()
        return dict(dict.items(self))

    def unread(self) -> list[str]:
        return [k for k in dict.keys(self) if k not in self.read]


def _near(params: Tracked, key: Any) -> str | None:
    import difflib
    found = difflib.get_close_matches(str(key), sorted(str(k) for k in params.read), n=1, cutoff=0.6)
    return found[0] if found else None


def unread(params: Tracked) -> list[dict[str, str]]:
    """The parameters a command was given and never looked at, each with the nearest one it did read. Outside strict mode they are reported beside the result instead of refused."""
    return [{"parameter": str(k), **({"suggestion": near} if (near := _near(params, k)) else {})} for k in params.unread()][:20]


def require_all_read(params: Tracked, operation: str) -> None:
    """Refuse a request that carries a key the command never looked at (strict mode). The message names the key and, when one is close, the parameter the command did read."""
    unknown = params.unread()
    if not unknown:
        return
    read = sorted(str(k) for k in params.read)
    found = []
    for k in unknown:
        near = _near(params, k)
        found.append(issue("input.unknown_parameter", operation, str(k), "a parameter this command reads" + (f" (it read: {', '.join(read)})" if read else ""), "present but not read",
                           f"Did you mean '{near}'?" if near else "Remove it, or check the spelling against the command's parameters"))
    first = found[0]
    raise BadRequest(f"{operation}: '{first['parameter']}' is not a parameter this command reads" + (f" ({len(found)} such)" if len(found) > 1 else ""), hint=first["remediation"],
                     details={"issues": found[:20], "count": len(found), "operation": operation})
