"""Smart Arrange: where the viewports of a sheet go so that nothing covers anything else.

The layout is planned before anything is changed. ``plan_arrangement`` reads the sheet and returns what each viewport would do, what could not be done and why,
and which changes the person could make to get there; ``arrange`` applies exactly that plan, atomically, or changes nothing. A plan never changes a scale, a
rotation, the contents of a viewport or the sheet it is on: positions are the only thing it writes.

What a viewport occupies is its **extent** (``sheetviews.measure``): the drawing, the annotations drawn around it (level lines, grid and section bubbles, room tags),
its title, and its rotation. The paper is not empty either: the title block, the revision table, the notes and the sheet-name element are **reserved**, and the
frame and its inset bound the area that can be used. Every planned position is verified against all of that before the plan is offered, with a spatial index so
that a sheet with many viewports stays fast.

Strategies
  automatic  keep every viewport that is already clear of everything; move only the ones in conflict, each to the nearest free place; if that does not fit, repack
             with ``compact``, then ``grid``, then ``hierarchy``, and take the first that fits.
  grid       rows and columns with aligned edges, in the order the viewports read on the sheet now.
  compact    the fewest used square millimetres: several orderings are tried and the most compact packing wins.
  hierarchy  rows by kind of drawing: plans (by level), elevations, sections, other views, 3D, schedules, reports.
  selection  only the chosen viewports are moved, into the free space around the rest.
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass, field
from typing import Any, Mapping

from ..tools.errors import BadRequest, Conflict
from . import sheetviews as SV
from .sheetviews import FRAME, GAP, INSET, Rect

STRATEGIES = ("automatic", "grid", "compact", "hierarchy", "selection")
LEGACY_MODES = ("auto", "all")
SPACING = (0.0, 100.0)
EPS = 2e-3                                         # mm: positions are written to 0.001 mm, so a gap this much short of its minimum is no violation
CELL = 120.0                                       # side of a cell of the spatial index, mm


# ------------------------------------------------------------------------------------------------------------------------------- geometry
def _hits(a: Rect, b: Rect, hgap: float = 0.0, vgap: float = 0.0, eps: float = 0.0) -> bool:
    """Whether two rectangles are closer than the gaps (or overlap)."""
    return a[0] < b[2] + hgap - eps and b[0] < a[2] + hgap - eps and a[1] < b[3] + vgap - eps and b[1] < a[3] + vgap - eps


def _inside(r: Rect, area: Rect, eps: float = EPS) -> bool:
    return r[0] >= area[0] - eps and r[1] >= area[1] - eps and r[2] <= area[2] + eps and r[3] <= area[3] + eps


class Index:
    """A grid hash of rectangles, so that "does this hit anything" does not look at every rectangle."""

    def __init__(self) -> None:
        self.cells: dict[tuple[int, int], list[tuple[Rect, Any]]] = {}

    @staticmethod
    def _span(r: Rect, pad: float = 0.0) -> tuple[range, range]:
        return (range(math.floor((r[0] - pad) / CELL), math.floor((r[2] + pad) / CELL) + 1), range(math.floor((r[1] - pad) / CELL), math.floor((r[3] + pad) / CELL) + 1))

    def add(self, rect: Rect, tag: Any = None) -> None:
        xs, ys = self._span(rect)
        for i in xs:
            for j in ys:
                self.cells.setdefault((i, j), []).append((rect, tag))

    def hits(self, rect: Rect, hgap: float = 0.0, vgap: float = 0.0, eps: float = 0.0) -> list[Any]:
        xs, ys = self._span(rect, max(hgap, vgap))
        seen: dict[int, Any] = {}
        for i in xs:
            for j in ys:
                for other, tag in self.cells.get((i, j), ()):
                    if id(other) not in seen and _hits(rect, other, hgap, vgap, eps):
                        seen[id(other)] = tag
        return list(seen.values())


def first_fit(size: tuple[float, float], area: Rect, index: Index, obstacles: list[Rect], hgap: float, vgap: float) -> tuple[float, float] | None:
    """The top-most, then left-most place for a rectangle of this size inside ``area``, at least the gaps clear of every obstacle."""
    w, h = size
    xs = sorted({area[0]} | {r[2] + hgap for r in obstacles})
    ys = sorted({area[3] - h} | {r[1] - vgap - h for r in obstacles}, reverse=True)
    for y in ys:
        if y < area[1] - 1e-9:
            continue
        for x in xs:
            if x + w > area[2] + 1e-9:
                continue
            if not index.hits((x, y, x + w, y + h), hgap, vgap):
                return round(x, 3), round(y, 3)
    return None


def nearest_fit(size: tuple[float, float], area: Rect, index: Index, obstacles: list[Rect], hgap: float, vgap: float, target: tuple[float, float]) -> tuple[float, float] | None:
    """The free place for a rectangle that is closest to where it is now (its lower left corner is compared); ties go to the higher, then the more left one."""
    w, h = size
    xs = {min(max(target[0], area[0]), area[2] - w), area[0], area[2] - w}
    ys = {min(max(target[1], area[1]), area[3] - h), area[1], area[3] - h}
    for r in obstacles:
        xs |= {r[2] + hgap, r[0] - hgap - w}
        ys |= {r[3] + vgap, r[1] - vgap - h}
    best: tuple[float, float, float] | None = None
    for y in ys:
        if y < area[1] - 1e-9 or y + h > area[3] + 1e-9:
            continue
        for x in xs:
            if x < area[0] - 1e-9 or x + w > area[2] + 1e-9:
                continue
            d = math.hypot(x - target[0], y - target[1])
            if best is not None and (d, -y, x) >= best:
                continue
            if not index.hits((x, y, x + w, y + h), hgap, vgap):
                best = (d, -y, x)
    return None if best is None else (round(best[2], 3), round(-best[1], 3))


# ------------------------------------------------------------------------------------------------------------------------------- the sheet
@dataclass
class Item:
    vp: dict[str, Any]
    index: int                                     # position in the sheet's list of viewports (its stacking order)
    name: str
    rect: Rect                                     # what it occupies now
    w: float
    h: float
    locked: bool
    manual: bool
    group: tuple[int, float, str] = (3, 0.0, "")

    @property
    def id(self) -> str:
        return self.vp["id"]

    @property
    def area(self) -> float:
        return self.w * self.h


@dataclass
class Setup:
    sheet: Mapping[str, Any]
    width: float
    height: float
    area: Rect                                     # where something may be put
    frame: Rect                                    # beyond this nothing may reach
    reserved: list[tuple[str, Rect]]
    items: list[Item]
    undrawn: list[str]                             # viewports whose view, picture or report is gone: they take no room and are never moved
    hgap: float
    vgap: float


class Unfit(Exception):
    def __init__(self, failed: list[Item], placed: dict[str, tuple[float, float]]) -> None:
        super().__init__("does not fit")
        self.failed, self.placed = failed, placed


def reserved_regions(project: Any, sheet: Mapping[str, Any], width: float, height: float) -> list[tuple[str, Rect]]:
    """What the paper already carries: the title block, the revision table, the sheet-name element and every note."""
    names = ["title block", "revision table"]
    out = [(names[i] if i < len(names) else "title block", r) for i, r in enumerate(SV.furniture(sheet, width, height))]
    name = SV.name_rect(sheet, width, height)
    if name is not None:
        out.append(("sheet name", name))
    out += [(f"note {n + 1}", r) for n, r in enumerate(SV.note_rects(sheet))]
    return out


def _group(project: Any, vp: Mapping[str, Any]) -> tuple[int, float, str]:
    """Where a viewport belongs in a hierarchy of drawings: by kind of drawing, and plans by the level they show."""
    kind = SV.kind_of(vp)
    if kind == "snapshot":
        return 5, 0.0, str(vp.get("title") or "")
    if kind == "report":
        return 7, 0.0, str(vp.get("title") or "")
    if kind == "model":
        return 4, 0.0, project.view(vp["view_id"])["name"]
    view = project.view(vp["view_id"])
    levels = {l["id"]: float(l["elevation"]) for l in project.manifest["levels"]}
    order = {"plan": 0, "elevation": 1, "section": 2, "schedule": 6}.get(view["kind"], 3)
    return order, levels.get(view.get("level_id"), 0.0), view["name"]


def setup(project: Any, sheet: Mapping[str, Any], hgap: float, vgap: float) -> Setup:
    from .project import paper_size
    width, height = paper_size(sheet["paper"])
    items: list[Item] = []
    undrawn: list[str] = []
    for n, vp in enumerate(sheet.get("viewports", [])):
        if not SV._drawn(project, vp):
            undrawn.append(vp["id"])
            continue
        r = SV.rect_of(project, vp)
        view_name = vp.get("title") or ("3D snapshot" if SV.kind_of(vp) == "snapshot" else "Report" if SV.kind_of(vp) == "report" else project.view(vp["view_id"])["name"])
        items.append(Item(vp, n, str(view_name), r, round(r[2] - r[0], 6), round(r[3] - r[1], 6), bool(vp.get("locked")), bool(vp.get("manual")), _group(project, vp)))
    return Setup(sheet, width, height, SV.usable(sheet, width, height), (FRAME, FRAME, width - FRAME, height - FRAME), reserved_regions(project, sheet, width, height), items, undrawn, hgap, vgap)


# --------------------------------------------------------------------------------------------------------------------------------- problems
def problems(project: Any, sheet: Mapping[str, Any], *, hgap: float = 0.0, vgap: float = 0.0, only: set[str] | None = None) -> list[dict[str, Any]]:
    """Everything wrong with where things are now: viewports that overlap, that cover a reserved region, or that reach beyond the printable frame. With ``only``,
    just what involves those viewports."""
    st = setup(project, sheet, hgap, vgap)
    out: list[dict[str, Any]] = []
    index = Index()
    for it in st.items:
        index.add(it.rect, it)
    seen: set[tuple[str, str]] = set()
    for it in st.items:
        if only is not None and it.id not in only:
            continue
        if not _inside(it.rect, st.frame):
            out.append({"kind": "outside", "viewport": it.id, "name": it.name, "message": f"{it.name} reaches beyond the printable frame"})
        for other in index.hits(it.rect, hgap, vgap, EPS):
            if other is it:
                continue
            key = tuple(sorted((it.id, other.id)))
            if key in seen:
                continue
            seen.add(key)
            what = "overlaps" if _hits(it.rect, other.rect, 0, 0, EPS) else "is closer than the minimum spacing to"
            out.append({"kind": "overlap" if what == "overlaps" else "spacing", "viewport": it.id, "other": other.id, "name": it.name, "other_name": other.name,
                        "message": f"{it.name} {what} {other.name}"})
        for label, r in st.reserved:
            if _hits(it.rect, r, 0, 0, EPS):
                out.append({"kind": "reserved", "viewport": it.id, "name": it.name, "region": label, "message": f"{it.name} covers the {label}"})
    return out


# ---------------------------------------------------------------------------------------------------------------------------------- packing
def _index_of(rects: list[Rect]) -> Index:
    index = Index()
    for r in rects:
        index.add(r)
    return index


def _place_all(st: Setup, order: list[Item], fixed: list[Rect], *, near: bool = False) -> dict[str, tuple[float, float]]:
    """Put each item in turn into the first (or, with ``near``, the nearest) free place. Raises ``Unfit`` with what could not be placed."""
    obstacles = list(fixed)
    index = _index_of(obstacles)
    placed: dict[str, tuple[float, float]] = {}
    failed: list[Item] = []
    for it in order:
        spot = (nearest_fit((it.w, it.h), st.area, index, obstacles, st.hgap, st.vgap, (it.rect[0], it.rect[1])) if near
                else first_fit((it.w, it.h), st.area, index, obstacles, st.hgap, st.vgap))
        if spot is None:
            failed.append(it)
            continue
        placed[it.id] = spot
        r = (spot[0], spot[1], spot[0] + it.w, spot[1] + it.h)
        obstacles.append(r)
        index.add(r)
    if failed:
        raise Unfit(failed, placed)
    return placed


def _fixed_rects(st: Setup, fixed_items: list[Item]) -> list[Rect]:
    return [r for _, r in st.reserved] + [it.rect for it in fixed_items]


def _extent_of(st: Setup, placed: Mapping[str, tuple[float, float]], items: list[Item]) -> float:
    """The area of the box around the placed items: what a more compact packing makes smaller."""
    rects = [(placed[i.id][0], placed[i.id][1], placed[i.id][0] + i.w, placed[i.id][1] + i.h) for i in items if i.id in placed]
    if not rects:
        return 0.0
    u = SV._union(rects)
    return (u[2] - u[0]) * (u[3] - u[1])


def strategy_compact(st: Setup, movable: list[Item], fixed_items: list[Item]) -> dict[str, tuple[float, float]]:
    fixed = _fixed_rects(st, fixed_items)
    orders = {"area": lambda i: (-i.area, i.index), "height": lambda i: (-i.h, -i.w, i.index), "width": lambda i: (-i.w, -i.h, i.index),
              "reading": lambda i: (-round(i.rect[3] / 50.0), i.rect[0], i.index)}
    best: tuple[float, str, dict[str, tuple[float, float]]] | None = None
    failure: Unfit | None = None
    for name, key in orders.items():
        try:
            placed = _place_all(st, sorted(movable, key=key), fixed)
        except Unfit as exc:
            if failure is None or len(exc.failed) < len(failure.failed):
                failure = exc
            continue
        score = (round(_extent_of(st, placed, movable), 2), name)
        if best is None or score < best[:2]:
            best = (score[0], name, placed)
    if best is None:
        assert failure is not None
        raise failure
    return best[2]


def _reading_order(items: list[Item]) -> list[Item]:
    """The order a person reads the sheet now: rows from the top, each left to right."""
    if not items:
        return []
    tol = max(10.0, sorted(i.h for i in items)[len(items) // 2] * 0.5)
    return sorted(items, key=lambda i: (-round(i.rect[3] / tol), i.rect[0], i.index))


def strategy_grid(st: Setup, movable: list[Item], fixed_items: list[Item]) -> dict[str, tuple[float, float]]:
    """Columns and rows whose edges line up. Every column count is tried; the one that fits with the least empty cells wins. If the reserved regions cut across the
    grid, cells that would hit them are left empty."""
    fixed = _fixed_rects(st, fixed_items)
    index = _index_of(fixed)
    order = _reading_order(movable)
    if not order:
        return {}
    sizes = {i.id: (i.w, i.h) for i in order}
    best: tuple[tuple[int, int, float, int], dict[str, tuple[float, float]]] | None = None      # fewest empty cells, then the shape closest to the paper's
    for cols in range(1, len(order) + 1):
        for skip in (False, True):
            result = _grid_try(st, order, cols, skip, index)
            if result is None:
                continue
            placed, empty = result
            box = SV._union([(x, y, x + sizes[i][0], y + sizes[i][1]) for i, (x, y) in placed.items()])
            score = (empty, int(skip), round(abs(math.log(max(1e-6, (box[2] - box[0]) / max(1e-6, box[3] - box[1])) / ((st.area[2] - st.area[0]) / (st.area[3] - st.area[1])))), 3), cols)
            if best is None or score < best[0]:
                best = (score, placed)
    if best is None:
        raise Unfit(order, {})
    return best[1]


def _grid_try(st: Setup, order: list[Item], cols: int, skip: bool, index: Index) -> tuple[dict[str, tuple[float, float]], int] | None:
    area = st.area
    placed: dict[str, tuple[float, float]] = {}
    if not skip:
        rows = [order[i:i + cols] for i in range(0, len(order), cols)]
        widths = [max((r[c].w for r in rows if c < len(r)), default=0.0) for c in range(cols)]
        y = area[3]
        for row in rows:
            rh = max(i.h for i in row)
            x = area[0]
            for c, it in enumerate(row):
                rect = (x, y - it.h, x + it.w, y)
                if rect[2] > area[2] + 1e-9 or rect[1] < area[1] - 1e-9 or index.hits(rect, st.hgap, st.vgap):
                    return None
                placed[it.id] = (round(rect[0], 3), round(rect[1], 3))
                x += widths[c] + st.hgap
            y -= rh + st.vgap
        return placed, 0
    cw, ch = max(i.w for i in order), max(i.h for i in order)
    cells = []
    y = area[3]
    while y - ch >= area[1] - 1e-9 and len(cells) < 4000:
        for c in range(cols):
            x = area[0] + c * (cw + st.hgap)
            if x + cw <= area[2] + 1e-9:
                cells.append((x, y - ch))
        y -= ch + st.vgap
    queue = list(order)
    empty = 0
    for x, y0 in cells:
        if not queue:
            break
        it = queue[0]
        if index.hits((x, y0, x + cw, y0 + ch), st.hgap, st.vgap):
            empty += 1
            continue
        placed[it.id] = (round(x, 3), round(y0 + ch - it.h, 3))
        queue.pop(0)
    return (placed, empty) if not queue else None


def strategy_hierarchy(st: Setup, movable: list[Item], fixed_items: list[Item]) -> dict[str, tuple[float, float]]:
    """One shelf (or more, when it is too wide) per kind of drawing, from the top of the sheet down."""
    fixed = _fixed_rects(st, fixed_items)
    index = _index_of(fixed)
    area = st.area
    placed: dict[str, tuple[float, float]] = {}
    failed: list[Item] = []
    top, shelf, x = area[3], 0.0, area[0]
    last_group = None
    for it in sorted(movable, key=lambda i: (i.group, i.index)):
        if last_group is not None and it.group[0] != last_group:
            top, shelf, x = top - shelf - st.vgap, 0.0, area[0]
        last_group = it.group[0]
        while True:
            rect = (x, top - it.h, x + it.w, top)
            if rect[3] - it.h < area[1] - 1e-9:
                failed.append(it)
                break
            if rect[2] > area[2] + 1e-9:
                if x == area[0]:                                                       # wider than the paper: no shelf holds it
                    failed.append(it)
                    break
                top, shelf, x = top - shelf - st.vgap, 0.0, area[0]
                continue
            hit = _rects_hit(fixed, rect, st)
            if hit:
                x = max(r[2] for r in hit) + st.hgap
                continue
            placed[it.id] = (round(rect[0], 3), round(rect[1], 3))
            index.add(rect)
            fixed.append(rect)
            x += it.w + st.hgap
            shelf = max(shelf, it.h)
            break
    if failed:
        raise Unfit(failed, placed)
    return placed


def _rects_hit(rects: list[Rect], rect: Rect, st: Setup) -> list[Rect]:
    return [r for r in rects if _hits(rect, r, st.hgap, st.vgap)]


def strategy_resolve(st: Setup, movable: list[Item], fixed_items: list[Item]) -> dict[str, tuple[float, float]]:
    """Keep every viewport that is already clear; move the others, each to the nearest free place."""
    fixed = _fixed_rects(st, fixed_items)
    index = _index_of(fixed)
    obstacles = list(fixed)
    keep: list[Item] = []
    moving: list[Item] = []
    for it in sorted(movable, key=lambda i: (not i.manual, -i.area, i.index)):
        if _inside(it.rect, st.frame) and not index.hits(it.rect, st.hgap, st.vgap, EPS):
            keep.append(it)
            index.add(it.rect)
            obstacles.append(it.rect)
        else:
            moving.append(it)
    placed = {it.id: (it.rect[0], it.rect[1]) for it in keep}
    if not moving:
        return placed
    rest = _place_all(st, sorted(moving, key=lambda i: (-i.area, i.index)), obstacles, near=True)
    return {**placed, **rest}


RUNNERS = {"compact": strategy_compact, "grid": strategy_grid, "hierarchy": strategy_hierarchy, "resolve": strategy_resolve}


# --------------------------------------------------------------------------------------------------------------------------------- the plan
def _parse(p: Mapping[str, Any]) -> dict[str, Any]:
    """The request, checked: a strategy (or, from before there were strategies, a mode), the viewports to arrange, and the spacing."""
    from ..tools.validation import number
    strategy = p.get("strategy")
    mode = p.get("mode")
    if strategy is None:
        if mode is None:
            strategy = "automatic"
        elif mode in LEGACY_MODES:
            strategy = "legacy"
        else:
            raise BadRequest("mode must be 'auto' or 'all'")
    elif strategy not in STRATEGIES:
        raise BadRequest(f"strategy must be one of: {', '.join(STRATEGIES)}")
    sel = p.get("selection")
    if sel is not None and (not isinstance(sel, list) or not all(isinstance(i, str) for i in sel)):
        raise BadRequest("selection must be a list of viewport ids")
    if strategy == "selection" and not sel:
        raise BadRequest("Choose the viewports to arrange")
    spacing = p.get("spacing")
    if spacing is not None and not isinstance(spacing, (int, float, list, tuple, dict)):
        raise BadRequest("spacing is a number, or [horizontal, vertical]")
    if isinstance(spacing, dict):
        h, v = spacing.get("horizontal", GAP), spacing.get("vertical", GAP)
    elif isinstance(spacing, (list, tuple)):
        if len(spacing) != 2:
            raise BadRequest("spacing is a number, or [horizontal, vertical]")
        h, v = spacing
    else:
        h = v = GAP if spacing is None else spacing
    return {"strategy": strategy, "mode": mode or "auto", "selection": list(dict.fromkeys(sel)) if sel else [], "hgap": float(number(h, "horizontal spacing", *SPACING)),
            "vgap": float(number(v, "vertical spacing", *SPACING)), "rescale": bool(p.get("rescale", False))}


def _digest(sheet_id: str, request: Mapping[str, Any], before: list[tuple[Any, ...]], after: Mapping[str, tuple[float, float]]) -> str:
    blob = json.dumps({"sheet": sheet_id, "request": {k: request[k] for k in ("strategy", "mode", "selection", "hgap", "vgap", "rescale")}, "before": before,
                       "after": sorted((k, round(v[0], 3), round(v[1], 3)) for k, v in after.items())}, sort_keys=True)
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


def _attempt(project: Any, sheet: Mapping[str, Any], request: Mapping[str, Any]) -> tuple[Setup, str, dict[str, tuple[float, float]] | None, Unfit | None, list[Item], list[Item], list[str]]:
    """Run the chosen strategy. Returns the setup, the strategy that produced the layout, the new places (None when nothing fits), the failure, the viewports that
    could move and the ones that stay, and notes on what was done."""
    st = setup(project, sheet, request["hgap"], request["vgap"])
    strategy = request["strategy"]
    notes: list[str] = []
    ids = {i.id for i in st.items}
    if strategy == "selection":
        unknown = [i for i in request["selection"] if i not in ids]
        if unknown:
            raise BadRequest("Some of the chosen viewports are not on this sheet (or have nothing to show)", details={"viewports": unknown})
        chosen = set(request["selection"])
        movable = [i for i in st.items if i.id in chosen and not i.locked]
        notes += [f"{i.name} is locked and stays where it is" for i in st.items if i.id in chosen and i.locked]
        fixed_items = [i for i in st.items if i not in movable]
        chain = ["compact", "resolve"]
    elif strategy == "legacy":
        manual_stays = request["mode"] == "auto"
        movable = [i for i in st.items if not i.locked and not (manual_stays and i.manual)]
        fixed_items = [i for i in st.items if i not in movable]
        chain = ["compact"]
    else:
        movable = [i for i in st.items if not i.locked]
        fixed_items = [i for i in st.items if i.locked]
        chain = {"automatic": ["resolve", "compact", "grid", "hierarchy"], "grid": ["grid"], "compact": ["compact"], "hierarchy": ["hierarchy"]}[strategy]
    first_failure: Unfit | None = None
    for name in chain:
        try:
            placed = RUNNERS[name](st, movable, fixed_items)
        except Unfit as exc:
            if first_failure is None or len(exc.failed) < len(first_failure.failed):
                first_failure = exc
            continue
        if name != chain[0]:
            notes.append(f"{chain[0].capitalize()} did not fit, so the layout was made with {name}")
        return st, name, placed, None, movable, fixed_items, notes
    return st, chain[-1], None, first_failure, movable, fixed_items, notes


def _verify(project: Any, st: Setup, placed: Mapping[str, tuple[float, float]], moved: set[str], fixed_items: list[Item]) -> list[dict[str, Any]]:
    """Check the planned places against everything on the paper. Returns the problems it finds, which must be none for a plan to be offered."""
    rects = {i.id: (placed[i.id][0], placed[i.id][1], placed[i.id][0] + i.w, placed[i.id][1] + i.h) if i.id in placed else i.rect for i in st.items}
    index = Index()
    for i in st.items:
        index.add(rects[i.id], i)
    out = []
    for i in st.items:
        if i.id not in moved:
            continue
        r = rects[i.id]
        if not _inside(r, st.area):
            out.append({"kind": "outside", "viewport": i.id, "message": f"{i.name} would reach beyond the printable area"})
        for other in index.hits(r, st.hgap, st.vgap, EPS):
            if other is not i:
                out.append({"kind": "overlap", "viewport": i.id, "other": other.id, "message": f"{i.name} would be too close to {other.name}"})
        for label, rr in st.reserved:
            if _hits(r, rr, 0, 0, EPS):
                out.append({"kind": "reserved", "viewport": i.id, "region": label, "message": f"{i.name} would cover the {label}"})
    return out


def _resolutions(project: Any, sheet: Mapping[str, Any], request: Mapping[str, Any], failure: Unfit, fixed_items: list[Item]) -> list[dict[str, Any]]:
    """What the person could change to make the layout fit. Each option has been tried against the same request and works; none is applied."""
    from .project import PAPERS, SCALES, paper_size
    out: list[dict[str, Any]] = []
    width, height = paper_size(sheet["paper"])
    current = width * height
    for paper in sorted((p for p in PAPERS if paper_size(p)[0] * paper_size(p)[1] > current + 1.0), key=lambda p: (paper_size(p)[0] * paper_size(p)[1], p)):
        trial = {**sheet, "paper": paper}
        if _attempt(project, trial, request)[2] is not None:
            out.append({"kind": "larger_paper", "paper": paper, "message": f"Everything fits on {paper}"})
            break
    for it in failure.failed:
        vp = it.vp
        if SV.kind_of(vp) not in ("view", "model") or vp["scale"] not in SCALES:
            continue
        for scale in SCALES[SCALES.index(vp["scale"]) + 1:]:
            trial = {**sheet, "viewports": [{**v, "scale": scale} if v["id"] == vp["id"] else v for v in sheet["viewports"]]}
            if _attempt(project, trial, request)[2] is not None:
                out.append({"kind": "smaller_scale", "viewport": vp["id"], "name": it.name, "scale": scale, "message": f"{it.name} fits at {scale} (now {vp['scale']})"})
                break
    locked = [i for i in fixed_items if i.locked]
    if locked:
        trial = {**sheet, "viewports": [{k: v for k, v in vp.items() if k != "locked"} for vp in sheet["viewports"]]}
        if _attempt(project, trial, request)[2] is not None:
            out.append({"kind": "unlock", "viewports": [i.id for i in locked], "message": "Everything fits when " + ", ".join(i.name for i in locked) + " may move"})
    out.append({"kind": "other_sheet", "viewports": [i.id for i in failure.failed], "message": "Place " + ", ".join(i.name for i in failure.failed) + " on another sheet"})
    return out


def _conflicts(st: Setup, failure: Unfit, fixed_items: list[Item]) -> list[dict[str, Any]]:
    out = []
    area_w, area_h = st.area[2] - st.area[0], st.area[3] - st.area[1]
    for it in failure.failed:
        reasons = []
        if it.w > area_w + 1e-9 or it.h > area_h + 1e-9:
            reasons.append(f"it is {it.w:.0f} × {it.h:.0f} mm and the area for drawings is {area_w:.0f} × {area_h:.0f} mm")
        blockers = [name for name, _ in st.reserved] + [f"{i.name} (locked)" for i in fixed_items if i.locked]
        out.append({"viewport": it.id, "name": it.name, "kind": SV.kind_of(it.vp), "width_mm": round(it.w, 1), "height_mm": round(it.h, 1),
                    "reason": "; ".join(reasons) or "no free place is large enough once the others are placed",
                    "blocked_by": blockers, "competing": [i.name for i in st.items if i not in failure.failed and i.id in failure.placed][:20]})
    return out


def plan_arrangement(project: Any, sheet: Mapping[str, Any], p: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Plan the layout. Nothing is changed. ``ok`` says whether every viewport has a verified place; if not, ``conflicts`` and ``resolutions`` say why and what would help."""
    request = _parse(p or {})
    st, used, placed, failure, movable, fixed_items, notes = _attempt(project, sheet, request)
    before = [(i.id, round(i.vp["x"], 3), round(i.vp["y"], 3), i.vp.get("scale", ""), rotation_key(i.vp), i.locked) for i in st.items]
    base = {"sheet": sheet["id"], "strategy": request["strategy"], "used": used, "spacing": {"horizontal": request["hgap"], "vertical": request["vgap"]},
            "paper": sheet["paper"], "undrawn": st.undrawn, "notes": notes, "reserved": [{"name": n, "rect": [round(v, 3) for v in r]} for n, r in st.reserved],
            "area": [round(v, 3) for v in st.area]}
    if placed is None:
        assert failure is not None
        return {**base, "ok": False, "placements": [], "moved": [], "kept": [i.id for i in st.items], "conflicts": _conflicts(st, failure, fixed_items),
                "resolutions": _resolutions(project, sheet, request, failure, fixed_items), "problems": [], "digest": _digest(sheet["id"], request, before, {}),
                "message": f"{len(failure.failed)} viewport(s) do not fit on {sheet['paper']} without overlapping: " + ", ".join(i.name for i in failure.failed) + ". Nothing was moved."}
    moved_ids = {i.id for i in movable if i.id in placed and (abs(placed[i.id][0] - i.rect[0]) > 5e-4 or abs(placed[i.id][1] - i.rect[1]) > 5e-4)}
    found = _verify(project, st, placed, moved_ids, fixed_items)
    if found:                                                                                # a layout that fails its own check is never offered
        return {**base, "ok": False, "placements": [], "moved": [], "kept": [i.id for i in st.items], "conflicts": [], "resolutions": [], "problems": found,
                "digest": _digest(sheet["id"], request, before, {}), "message": "The planned layout did not pass its own check, so nothing was moved: " + found[0]["message"]}
    placements = []
    for i in st.items:
        to = placed.get(i.id, (i.rect[0], i.rect[1]))
        placements.append({"id": i.id, "name": i.name, "kind": SV.kind_of(i.vp), "from": [round(i.rect[0], 3), round(i.rect[1], 3)], "to": [round(to[0], 3), round(to[1], 3)],
                           "rect": [round(to[0], 3), round(to[1], 3), round(to[0] + i.w, 3), round(to[1] + i.h, 3)], "width": round(i.w, 3), "height": round(i.h, 3),
                           "moved": i.id in moved_ids, "locked": i.locked})
    remaining = problems(project, sheet, hgap=request["hgap"], vgap=request["vgap"], only={i.id for i in fixed_items}) if fixed_items else []
    shown = {"overlap", "reserved", "outside", "spacing"}
    left = [m for m in remaining if m["kind"] in shown and m.get("other") not in moved_ids]            # measured where things are now: a neighbour this plan moves away is no longer in the way
    return {**base, "ok": True, "placements": placements, "moved": sorted(moved_ids, key=lambda i: next(x.index for x in st.items if x.id == i)),
            "kept": [i.id for i in st.items if i.id not in moved_ids], "conflicts": [], "resolutions": [], "problems": [], "remaining": left,
            "total_movement_mm": round(sum(math.hypot(q["to"][0] - q["from"][0], q["to"][1] - q["from"][1]) for q in placements), 1),
            "digest": _digest(sheet["id"], request, before, {k: v for k, v in placed.items()}),
            "message": ("Nothing needs to move: no viewport overlaps another, the title block or the frame" if not moved_ids else f"{len(moved_ids)} viewport(s) would move")}


def rotation_key(vp: Mapping[str, Any]) -> float:
    return round(SV.rotation_of(vp), 6)


def _shrunk(project: Any, sheet: dict[str, Any], p: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, str]]:
    """The explicit ``rescale`` request: while something does not fit, the views that do not fit take the next smaller scale (nothing else does), until all fit
    or no scale is left. Returns the plan and the scales it needs."""
    from .project import SCALES
    scales: dict[str, str] = {}
    trial = {**sheet, "viewports": [dict(v) for v in sheet["viewports"]]}
    while True:
        plan = plan_arrangement(project, trial, p)
        if plan["ok"]:
            return plan, scales
        step = False
        for c in plan["conflicts"]:
            vp = next(v for v in trial["viewports"] if v["id"] == c["viewport"])
            if SV.kind_of(vp) in ("view", "model") and vp["scale"] in SCALES and vp["scale"] != SCALES[-1]:
                vp["scale"] = scales[vp["id"]] = SCALES[SCALES.index(vp["scale"]) + 1]
                step = True
        if not step:
            return plan, {}


def arrange(project: Any, sheet: dict[str, Any], p: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Apply the plan. With ``plan_digest`` (from a preview) the sheet must be exactly as it was when the plan was made. Only positions change (and, when the
    older ``rescale`` option is asked for, the scale of a view that cannot otherwise fit); if the plan has no verified layout nothing changes and the answer says
    what and why."""
    p = p or {}
    request = _parse(p)
    scales: dict[str, str] = {}
    plan = plan_arrangement(project, sheet, p)
    want = p.get("plan_digest")
    if want and want != plan["digest"]:
        raise Conflict("The sheet changed since this layout was previewed", hint="Preview the layout again")
    if not plan["ok"] and request["rescale"]:
        plan, scales = _shrunk(project, sheet, p)
    if not plan["ok"]:
        raise Conflict(plan["message"], hint="Choose a larger paper, a smaller scale or fewer viewports, or unlock a viewport, then arrange again. Nothing was moved.",
                       details={"conflicts": plan["conflicts"], "resolutions": plan["resolutions"], "problems": plan["problems"]})
    by_id = {vp["id"]: vp for vp in sheet.get("viewports", [])}
    saved = {k: (v["x"], v["y"], v.get("scale"), v.get("manual")) for k, v in by_id.items()}
    for vid, scale in scales.items():
        by_id[vid]["scale"] = scale
    for q in plan["placements"]:
        if q["moved"] or q["id"] in scales:
            vp = by_id[q["id"]]
            SV._put(project, vp, q["to"][0], q["to"][1])
            vp.pop("manual", None)
    wrong = [m for m in problems(project, sheet, hgap=request["hgap"], vgap=request["vgap"], only=set(plan["moved"]) | set(scales)) if m["kind"] in ("overlap", "reserved", "outside")
             and m["viewport"] in (set(plan["moved"]) | set(scales))]
    if wrong:                                                                                # never leave a sheet in a state the plan said it would not reach
        for k, (x, y, scale, manual) in saved.items():
            by_id[k]["x"], by_id[k]["y"] = x, y
            if scale is not None:
                by_id[k]["scale"] = scale
            if manual:
                by_id[k]["manual"] = manual
        raise Conflict("The layout did not pass its check after it was written, so nothing was changed: " + wrong[0]["message"])
    return {**plan, "applied": True, "rescaled": dict(scales)}
