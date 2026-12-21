"""What a sheet can show besides plans, sections, elevations and schedules: the 3D model, a picture of the 3D view, and a report.

* **3D model** (``kind: "model"``) - the model drawn as vector shapes from a camera direction (azimuth and elevation), as a parallel (axonometric)
  projection that can be put at a drawing scale like any other view. It is read from the model each time the sheet is drawn, so it follows the model
  and takes part in "changed since issue". Hidden surfaces are removed by painting the faces that face the viewer from far to near; that is right
  for ordinary buildings and can be wrong where two surfaces pass through each other or where one large face is partly in front of and partly
  behind another. Smooth curved surfaces get no silhouette line. Voids are not drawn.
* **3D snapshot** (``kind: "snapshot"``) - the picture the 3D view shows at the moment it is taken (perspective or orthographic, with the shading
  the view uses), stored in the project as a PNG. It is a picture: it does not follow the model, which is why it exists next to the live model view.
* **Report** (``kind: "report"``) - the text and tables of a report (an SLDC document) set in a box on the sheet. A box has a fixed number of lines;
  what does not fit is replaced by a line saying how many lines are not shown, and a table cell wider than its column is cut with an ellipsis.

Nothing here is estimated: the model view is computed from the model's meshes, the snapshot is the browser's own rendering and the report text is read
back from the stored report."""
from __future__ import annotations

import base64
import binascii
import hashlib
import math
import re
import struct
import textwrap
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Mapping

from src.utils import sldc as S

from ..tools.errors import BadRequest, LimitExceeded, NotFound
from . import documentation as D
from . import elements as E
from . import layers as LY
from . import reports as RP

Pt3 = tuple[float, float, float]
KINDS = ("view", "model", "snapshot", "report")
MODEL_FACE_LIMIT = 40_000                          # faces drawn in one model view: more would make the sheet too heavy to draw and to print
PNG_LIMIT = 8 * 1024 * 1024
PNG_SIDE = 8192
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
DEFAULT_AZIMUTH, DEFAULT_ELEVATION = -50.0, 30.0
CHAR_WIDTH = 0.56                                  # average character width, as a fraction of the text height (the schedule tables use the same)
LINE_HEIGHT = 1.35
REPORT_LINES = (5, 400)


def model_name(view: Mapping[str, Any]) -> str:
    """What a placed 3D view is called: the view's name, with "(3D)" added unless the name already says so."""
    return view["name"] if "3d" in view["name"].lower() else f"{view['name']} (3D)"


def cascade(sheet: Mapping[str, Any], width: float, height: float) -> tuple[float, float]:
    """Where a new viewport goes when nobody said: the usual corner, stepped by 15 mm for each viewport already there so that they do not land on one another."""
    n = len(sheet.get("viewports", [])) % 12
    return 0.06 * width + 15.0 * n, 0.18 * height + 15.0 * n


def kind_of(vp: Mapping[str, Any]) -> str:
    return str(vp.get("kind") or "view")


# ----------------------------------------------------------------------------------------------------------------------- the 3D model
def basis(azimuth: float, elevation: float) -> tuple[Pt3, Pt3, Pt3]:
    """(towards the viewer, screen right, screen up) for a viewer standing at ``azimuth`` (degrees from +X, counter-clockwise in plan) and
    ``elevation`` degrees above the horizon, looking at the model."""
    az, el = math.radians(azimuth), math.radians(elevation)
    v = (math.cos(el) * math.cos(az), math.cos(el) * math.sin(az), math.sin(el))
    right = (-math.sin(az), math.cos(az), 0.0)
    up = (v[1] * right[2] - v[2] * right[1], v[2] * right[0] - v[0] * right[2], v[0] * right[1] - v[1] * right[0])      # towards × right: screen up
    return v, right, up


def _dot(a: Pt3, b: Pt3) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def check_camera(azimuth: Any, elevation: Any) -> tuple[float, float]:
    try:
        az, el = float(azimuth), float(elevation)
    except (TypeError, ValueError):
        raise BadRequest("azimuth and elevation must be numbers (degrees)") from None
    if not (math.isfinite(az) and math.isfinite(el)):
        raise BadRequest("azimuth and elevation must be numbers (degrees)")
    if not -89.0 <= el <= 89.0:
        raise BadRequest("The elevation must be between -89 and 89 degrees")
    return ((az + 180.0) % 360.0) - 180.0, el


def model_view(project: Any, azimuth: float, elevation: float, f: float) -> dict[str, Any]:
    """The model's faces that face the viewer, flattened to the screen in the drawing's unit (``f`` converts metres), far to near. Each face is
    ``[x1, y1, x2, y2, x3, y3, shade, edges, colorRGB]``; ``colorRGB`` is an sRGB integer or -1 for an unassigned appearance.
    ``edges`` has one bit per side (side i runs from corner i to corner i+1) set where that side is a boundary or a crease."""
    key = ("model-view", round(azimuth, 6), round(elevation, 6), f)
    cached = project._cache.get(key)
    if cached is not None:
        return cached
    v, right, up = basis(azimuth, elevation)
    light = (0.6 * v[0] - 0.5 * right[0] + 0.7 * up[0], 0.6 * v[1] - 0.5 * right[1] + 0.7 * up[1], 0.6 * v[2] - 0.5 * right[2] + 0.7 * up[2])
    ln = math.sqrt(_dot(light, light))
    light = (light[0] / ln, light[1] / ln, light[2] / ln)
    from .project import all_ids
    matrices = project.model._model.world_transforms()
    faces: list[tuple[float, list[float]]] = []
    for oid in all_ids(project.model, has_geometry=True):
        obj = project.model.get(oid)
        meta = obj["metadata"]
        category = str(E.m(meta, "category", "generic"))
        if category == "void" or E.m(meta, "void_mode"):
            continue
        verts, tris = D.world_mesh(project, oid, matrices)
        if not tris:
            continue
        # The same material precedence as the 3D viewport: element override,
        # layer override, project material appearance, built-in fallback. The
        # layer-face counts come from the actual layered mesh, not from a
        # guessed bounding-box location or a duplicate material registry.
        base_color = E.appearance_color(project, meta)
        face_colors = [int(base_color[1:], 16) if base_color else -1] * len(tris)
        counts = E.m(meta, "layer_faces") or []
        if not E.m(meta, "color") and counts and category in LY.LAYERED:
            layers = LY.stack(project, oid)
            if len(layers) == len(counts) and sum(counts) == len(tris):
                face_colors = []
                for count, layer in zip(counts, layers):
                    value = (layer.get("color") or project.manifest.get("material_colors", {}).get(layer["material"])
                             or E.MATERIAL_COLORS.get(layer["material"]))
                    face_colors.extend([int(value[1:], 16) if value else -1] * int(count))
        normals: list[Pt3 | None] = []
        sides: dict[Any, list[Any]] = {}
        for n, (ia, ib, ic) in enumerate(tris):
            c = D._cross(D._sub(verts[ib], verts[ia]), D._sub(verts[ic], verts[ia]))
            length = math.sqrt(_dot(c, c))
            normals.append(None if length < 1e-12 else (c[0] / length, c[1] / length, c[2] / length))
            for side, (p, q) in enumerate(((ia, ib), (ib, ic), (ic, ia))):
                kp, kq = D._key(verts[p]), D._key(verts[q])
                if kp != kq:
                    sides.setdefault((kp, kq) if kp < kq else (kq, kp), []).append((n, side))
        drawn = [0] * len(tris)
        for users in sides.values():
            edge = len(users) == 1 or len(users) > 2
            if not edge:
                a, b = normals[users[0][0]], normals[users[1][0]]
                edge = a is None or b is None or _dot(a, b) < 0.9998           # more than about 1 degree between the two faces: a crease
            if edge:
                for n, side in users:
                    drawn[n] |= 1 << side
        for n, (ia, ib, ic) in enumerate(tris):
            nrm = normals[n]
            if nrm is None or _dot(nrm, v) <= 1e-9:                             # edge-on or facing away
                continue
            pts = [verts[ia], verts[ib], verts[ic]]
            flat = [c for p in pts for c in (round(_dot(p, right) * f, 4), round(_dot(p, up) * f, 4))]
            depth = sum(_dot(p, v) for p in pts) / 3
            shade = round(0.62 + 0.35 * max(0.0, _dot(nrm, light)), 3)
            faces.append((depth, flat + [shade, drawn[n], face_colors[n]]))
            if len(faces) > MODEL_FACE_LIMIT:
                raise LimitExceeded(f"This 3D view has more than {MODEL_FACE_LIMIT} faces to draw", hint="Place a plan, section or elevation instead, or simplify the model")
    faces.sort(key=lambda item: item[0])                                        # far first, so that nearer faces paint over what they hide
    xs = [c for _, fc in faces for c in fc[0:6:2]]
    ys = [c for _, fc in faces for c in fc[1:6:2]]
    out = {"faces": [fc for _, fc in faces], "bounds": [[min(xs), min(ys)], [max(xs), max(ys)]] if xs else None}
    project._cache[key] = out
    return out


def model_digest(project: Any, azimuth: float, elevation: float) -> str:
    key = ("model-digest", round(azimuth, 6), round(elevation, 6))
    if key not in project._cache:
        data = model_view(project, azimuth, elevation, 1000.0)
        project._cache[key] = hashlib.sha256(repr(data["faces"]).encode()).hexdigest()[:16]
    return project._cache[key]


# ------------------------------------------------------------------------------------------------------------------------ snapshots
def png_size(data: bytes) -> tuple[int, int]:
    """The pixel size of a PNG, after checking that it is one (signature and a first IHDR chunk) and not unreasonably large."""
    if len(data) > PNG_LIMIT:
        raise LimitExceeded(f"A snapshot is at most {PNG_LIMIT // (1024 * 1024)} MB")
    if len(data) < 33 or not data.startswith(PNG_MAGIC) or data[12:16] != b"IHDR":
        raise BadRequest("The snapshot is not a PNG picture")
    width, height = struct.unpack(">II", data[16:24])
    if not (0 < width <= PNG_SIDE and 0 < height <= PNG_SIDE):
        raise BadRequest(f"A snapshot is at most {PNG_SIDE} pixels on a side")
    return width, height


def decode_png(value: Any) -> tuple[bytes, int, int]:
    if not isinstance(value, str) or not value:
        raise BadRequest("The snapshot picture is missing")
    if value.startswith("data:"):
        value = value.split(",", 1)[-1]
    try:
        data = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError):
        raise BadRequest("The snapshot picture is not valid base64") from None
    width, height = png_size(data)
    return data, width, height


def image_entry(data: bytes, width: int, height: int, camera: Mapping[str, Any], revision: int) -> dict[str, Any]:
    return {"sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data), "width_px": width, "height_px": height, "camera": dict(camera), "model_revision": revision,
            "taken": datetime.now(timezone.utc).isoformat(timespec="seconds")}


def snapshot_data(project: Any, vp: Mapping[str, Any]) -> dict[str, Any]:
    data = project.snapshots.get(vp["id"])
    if data is None:
        raise NotFound("The snapshot's picture is missing from the project")
    return {"href": "data:image/png;base64," + base64.b64encode(data).decode("ascii"), **vp["image"]}


def snapshot_size(vp: Mapping[str, Any]) -> tuple[float, float]:
    """Width and height on the paper, in millimetres."""
    image = vp["image"]
    width = float(vp["width"])
    return width, width * image["height_px"] / image["width_px"]


# -------------------------------------------------------------------------------------------------------------------------- reports
def report_box(project: Any, vp: Mapping[str, Any]) -> dict[str, Any]:
    """The report's text laid out for a box ``vp['width']`` mm wide with text ``vp['size']`` mm high: lines of text and table rows, at most ``vp['lines']``."""
    entry = RP.find(project, vp["report_id"])
    data, _ = RP.read(project, entry["id"])
    try:
        blocks = S.loads_package(data).document["blocks"]
    except S.SLDCError as exc:
        raise BadRequest(f"The stored report cannot be read: {exc}") from exc
    size, width = float(vp["size"]), float(vp["width"])
    chars = max(8, int(width / (size * CHAR_WIDTH)))
    lines: list[dict[str, Any]] = []
    cut = False
    for block in blocks:
        # A report viewport embeds report *content*, not its cover and ToC.
        # Legacy reports without named sections remain supported unchanged.
        if block.get("section") in ("cover", "front"):
            continue
        kind = block.get("type")
        text = str(block.get("text", ""))
        if kind == "heading":
            level = int((block.get("attributes") or {}).get("level", 1))
            lines += [{"style": f"h{min(level, 3)}", "text": t} for t in textwrap.wrap(text, max(8, int(chars / (1.35 if level == 1 else 1.1)))) or [""]]
            if level == 1:
                lines.append({"style": "gap"})
        elif kind == "table":
            rows = [[str(c.get("text", "")) for c in row] for row in block["table"]["rows"]]
            heads = int(block["table"].get("header_rows", 0))
            if not rows:
                continue
            columns = len(rows[0])
            natural = [max(len(r[i]) if i < len(r) else 0 for r in rows) + 2 for i in range(columns)]
            if sum(natural) > chars:                                           # every column gets its share of the box's width, at least four characters
                total = sum(natural)
                natural = [max(4, int(w * chars / total)) for w in natural]
            offsets = [sum(natural[:i]) for i in range(columns)]
            for n, row in enumerate(rows):
                cells = []
                for i, cell in enumerate(row[:columns]):
                    room = natural[i] - 2
                    if len(cell) > room:
                        cell, cut = cell[: max(1, room - 1)] + "…", True
                    cells.append([offsets[i], cell])
                lines.append({"style": "head" if n < heads else "row", "cells": cells, "span": sum(natural)})
            lines.append({"style": "gap"})
        elif kind == "list_item":
            wrapped = textwrap.wrap(text, max(8, chars - 2)) or [""]
            lines += [{"style": "li", "text": ("• " if i == 0 else "  ") + t} for i, t in enumerate(wrapped)]
        else:
            lines += [{"style": "p", "text": t} for t in textwrap.wrap(text, chars) or [""]]
            lines.append({"style": "gap"})
    while lines and lines[-1]["style"] == "gap":
        lines.pop()
    shown = int(vp["lines"])
    hidden = max(0, len(lines) - shown)
    if hidden:
        lines = lines[: shown - 1] + [{"style": "p", "text": f"… {hidden + 1} more line(s) are in the report"}]
    return {"name": entry["name"], "lines": lines, "line_height": round(size * LINE_HEIGHT, 3), "char_width": round(size * CHAR_WIDTH, 3), "hidden": hidden, "cut": cut,
            "revision": entry["revision"]}


def check_report_box(width: Any, size: Any, lines: Any, paper_width: float) -> tuple[float, float, int]:
    from ..tools.validation import number
    w = number(width, "width", 20.0, paper_width)
    sz = number(size, "size", 1.2, 10.0)
    n = number(lines, "lines", float(REPORT_LINES[0]), float(REPORT_LINES[1]))
    return float(w), float(sz), int(n)


# ----------------------------------------------------------------------------------------------------------------------------- layout
# Where things go on the paper. A viewport's (x, y) means a different corner for each kind (the drawing's lower left for a view, the model and a picture; the
# top left for a schedule and a report), so everything below works with the rectangle a viewport really covers, in millimetres with y up from the paper's
# lower edge, and converts back only when it writes a position.
FRAME = 10.0                                       # the drawing frame's distance from the paper's edge (the sheet view draws the same)
INSET = 5.0                                        # clear space kept between the frame and anything arranged inside it
GAP = 8.0                                          # clear space kept between two viewports
LABEL = 7.0                                        # the title printed above a view or schedule
TITLE_BLOCK = (180.0, 66.0)                        # width and height of the title block, bottom right
REVISION_ROW = 5.0
SNAP = 3.0                                         # mm within which a dragged viewport snaps to an edge
Rect = tuple[float, float, float, float]           # x0, y0, x1, y1


def _scale_k(project: Any, vp: Mapping[str, Any]) -> float:
    from .project import MM_PER
    num, _, den = str(vp["scale"]).partition(":")
    return MM_PER[project.manifest["unit"]] * float(num) / float(den)


TITLE_SIZE = 5.0                                   # the height of a view's title, mm (the sheet view draws the same)
TITLE_RISE = 2.0                                   # clear space between what a view draws and its title
CAP, DESC = 0.72, 0.22                             # cap height and descender depth of the sheet font, as fractions of its size
BUBBLE = 3.0                                       # radius of a grid or section bubble on the paper, mm
MARK_REACH = 7.5                                   # how far a section mark's arrow and bubble reach beyond the end of its line, mm
NAME_DEFAULTS: dict[str, Any] = {"visible": False, "locked": False, "dx": 0.0, "dy": 0.0, "font": "Arial", "size": 6.0, "weight": "bold", "style": "normal", "color": "",
                                 "halign": "left", "valign": "top", "rotation": 0.0}


NAME_FAMILY = {"Arial": "helvetica", "Times New Roman": "times", "Courier New": "courier"}


def _tw(value: str, size: float, bold: bool = False, family: str = "helvetica", italic: bool = False) -> float:
    """The width of text in the sheet's font (Helvetica metrics, which Arial shares; Times and Courier for the sheet-name element), in the unit of ``size``."""
    from .pdfwrite import text_width
    return text_width(value, size, bold, family, italic)


@dataclass(frozen=True)
class Measure:
    """What a viewport really occupies, relative to its origin (``x``, ``y``), unrotated, in millimetres with y up."""
    content: Rect                                  # the drawing itself
    extent: Rect                                   # the drawing with the annotations around it and its title
    title: dict[str, Any] | None                   # {"x", "y", "size", "text"}: where the title's baseline starts
    reasons: tuple[str, ...]                       # what makes the extent larger than the content


def _union(rects: list[Rect]) -> Rect:
    return (min(r[0] for r in rects), min(r[1] for r in rects), max(r[2] for r in rects), max(r[3] for r in rects))


def _text_rect(cx: float, baseline: float, value: str, size: float, bold: bool, anchor: str = "middle") -> Rect:
    w = _tw(value, size, bold)
    left = cx - w / 2 if anchor == "middle" else cx - w if anchor == "end" else cx
    return (left, baseline - DESC * size, left + w, baseline + CAP * size)


def view_title(vp: Mapping[str, Any], view: Mapping[str, Any]) -> str:
    name = str(vp.get("title") or view["name"])
    return f"{name.upper()}{' (3D)' if kind_of(vp) == 'model' and not re.search('3d', name, re.I) else ''}  {vp['scale']}"


def _annotations(project: Any, vp: Mapping[str, Any], data: Mapping[str, Any], k: float) -> tuple[list[Rect], list[str]]:
    """The rectangles, relative to the viewport's origin, of what the sheet draws around a view's own content: level lines and their labels, grid bubbles, section
    marks, room tags. They are measured from the same data and with the same sizes the sheet view draws them with."""
    ax, ay = vp["anchor"]
    mm = _mm_per(project)
    px = lambda p: ((p[0] - ax) * k, (p[1] - ay) * k)                                             # noqa: E731
    out: list[Rect] = []
    reasons: list[str] = []
    pr = data.get("projection")
    if pr and pr.get("bounds"):
        (bx0, by0), (bx1, by1) = pr["bounds"]
        width, height = (bx1 - bx0) * k, (by1 - by0) * k
        slack = 300.0 / mm
        levels = [l for l in pr.get("levels", []) if by0 - slack <= l["z"] <= by1 + slack]
        if levels:
            pad = 0.04 * width + 6.0
            label = max(_tw(f"{l['name']}  {'-' if l['z'] * mm < 0 else '+'}{abs(l['z'] * mm / 1000.0):.3f}", 2.5) for l in levels)
            left, right = (bx0 - ax) * k - pad, (bx1 - ax) * k + pad
            for l in levels:
                y = (l["z"] - ay) * k
                out.append((left - label, y - DESC * 2.5, right, y + CAP * 2.5))
            reasons.append("level lines")
        marks = pr.get("grid_marks") or data.get("grid_marks") or []
        if marks:
            pad = 0.08 * height + 4.0
            for gm in marks:
                x = (gm["x"] - ax) * k
                out.append((x - BUBBLE, (by0 - ay) * k - pad, x + BUBBLE, (by1 - ay) * k + pad + 2 * BUBBLE))
            reasons.append("grid marks")
    for w in data.get("model") or []:
        label = w.get("label")
        if w.get("category") == "grid" and isinstance(label, Mapping) and "radius" in label and len(w.get("polygon", [])) >= 2:
            a, b = (px(p) for p in w["polygon"][:2])
            for end in label.get("bubbles") or ["start"]:
                frm, to = (a, b) if end == "start" else (b, a)
                dx, dy = frm[0] - to[0], frm[1] - to[1]
                ln = math.hypot(dx, dy) or 1.0
                cx, cy = frm[0] + dx / ln * BUBBLE, frm[1] + dy / ln * BUBBLE
                out.append((cx - BUBBLE, cy - BUBBLE, cx + BUBBLE, cy + BUBBLE))
            reasons.append("grid bubbles")
        elif w.get("category") == "room" and isinstance(label, Mapping) and "number" in label:
            cx, cy = px(label["at"])
            area = label.get("area_m2")
            lines = [(label["name"], cy + 1.8 - 0.35 * 3.0, 3.0, True),
                     (f"{label['number']} · Check room boundary" if label.get("valid") is False or area is None else f"{label['number']} · {area:g} m²", cy - 2.2 - 0.35 * 2.4, 2.4, False)]
            if label.get("volume_m3") is not None and area is not None and label.get("valid") is not False:
                lines.append((f"{label['volume_m3']:g} m³", cy - 5.6 - 0.35 * 2.4, 2.4, False))
            out += [_text_rect(cx, base, text_, size, bold) for text_, base, size, bold in lines]
            reasons.append("room tags")
        elif w.get("category") == "stair" and w.get("arrow") and w["arrow"].get("label"):
            a = w["arrow"]
            (x1, y1), (x2, y2) = px(a["from"]), px(a["to"])
            out.append(_text_rect((x1 + x2) / 2, (y1 + y2) / 2 + 1.5 - 0.35 * 2.2, a["label"], 2.2, True))
    for m in data.get("section_marks") or []:
        for p in (m["a"], m["b"]):
            x, y = px(p)
            out.append((x - MARK_REACH, y - MARK_REACH, x + MARK_REACH, y + MARK_REACH))
        reasons.append("section marks")
    return out, sorted(set(reasons))


def _measure(project: Any, vp: Mapping[str, Any]) -> Measure:
    kind = kind_of(vp)
    if kind == "snapshot":
        w, h = snapshot_size(vp)
        text_ = str(vp.get("title") or "3D snapshot").upper()
        title = {"x": 0.0, "y": -4.5, "size": 3.2, "text": text_}
        return Measure((0.0, 0.0, w, h), _union([(0.0, 0.0, w, h), _text_rect(0.0, -4.5, text_, 3.2, True, "start")]), title, ())
    if kind == "report":
        box = report_box(project, vp)
        size = box["line_height"] / LINE_HEIGHT
        scale = {"h1": 1.35, "h2": 1.1, "h3": 1.0}
        y = size
        for line in box["lines"]:
            y += box["line_height"] * (0.5 if line["style"] == "gap" else scale.get(line["style"], 1.0))
        rect = (0.0, -y, float(vp["width"]), 0.0)
        return Measure(rect, rect, None, ())
    view = project.view(vp["view_id"])
    if view["kind"] == "schedule":
        data = D.view_schedule(project, view)
        size, row, pad = 2.6, 5.0, 1.6
        cell = lambda v: "" if v is None else str(v)                                   # noqa: E731
        widths = [max(len(f"{c['label']}{' (' + c['unit'] + ')' if c.get('unit') else ''}"), *(len(cell(r.get(c["key"]))) for r in data["rows"]),
                      *([len(cell(data["totals"].get(c["key"])))] if c.get("total") else [])) * size * CHAR_WIDTH + 2 * pad for c in data["columns"]]
        lines = len(data["rows"]) + 1 + (1 if data["rows"] and data["totals"] else 0)
        rect = (0.0, -lines * row, sum(widths), 0.0)
        text_ = str(data.get("title") or view["name"]).upper()
        return Measure(rect, _union([rect, _text_rect(0.0, 3.0, text_, size, True, "start")]), {"x": 0.0, "y": 3.0, "size": size, "text": text_}, ())
    k = _scale_k(project, vp)
    data: Mapping[str, Any]
    if kind == "model":
        bounds = model_view(project, vp["azimuth"], vp["elevation"], 1000.0 / _mm_per(project))["bounds"]
        data = {}
    else:
        data = project.drawing_data(vp["view_id"])
        bounds = data["bounds"]
    if not bounds:
        return Measure((0.0, 0.0, 0.0, 0.0), (0.0, 0.0, 0.0, 0.0), None, ())
    (x0, y0), (x1, y1) = bounds
    ax, ay = vp["anchor"]
    content = ((x0 - ax) * k, (y0 - ay) * k, (x1 - ax) * k, (y1 - ay) * k)
    around, reasons = _annotations(project, vp, data, k)
    body = _union([content, *around])
    text_ = view_title(vp, view)
    baseline = max(content[3] + LABEL, body[3] + TITLE_RISE)
    title = {"x": content[0], "y": baseline, "size": TITLE_SIZE, "text": text_}
    return Measure(content, _union([body, _text_rect(content[0], baseline, text_, TITLE_SIZE, True, "start")]), title, tuple(reasons))


def measure(project: Any, vp: Mapping[str, Any]) -> Measure:
    """What a viewport occupies. Measured once per project revision for the same viewport settings."""
    key = ("measure", vp.get("id"), kind_of(vp), vp.get("view_id"), vp.get("report_id"), vp.get("scale"), vp.get("title"), vp.get("azimuth"), vp.get("elevation"), vp.get("width"),
           vp.get("size"), vp.get("lines"), tuple(vp.get("anchor") or ()), (vp.get("image") or {}).get("sha256"))
    cached = project._cache.get(key)
    if cached is None:
        cached = project._cache[key] = _measure(project, vp)
    return cached


def rotation_of(vp: Mapping[str, Any]) -> float:
    """The viewport's rotation about its origin in degrees counter-clockwise, in (-180, 180]."""
    r = float(vp.get("rot") or 0.0) % 360.0
    return r - 360.0 if r > 180.0 else r


def _turn(rect: Rect, degrees: float) -> Rect:
    """The bounding box of a rectangle turned by ``degrees`` about the origin."""
    if abs(degrees) < 1e-9:
        return rect
    c, s_ = math.cos(math.radians(degrees)), math.sin(math.radians(degrees))
    pts = [(x * c - y * s_, x * s_ + y * c) for x in (rect[0], rect[2]) for y in (rect[1], rect[3])]
    return (min(p[0] for p in pts), min(p[1] for p in pts), max(p[0] for p in pts), max(p[1] for p in pts))


def footprint(project: Any, vp: Mapping[str, Any]) -> tuple[float, float, float, float]:
    """(width, height, dx, dy) of what a viewport occupies on the paper, annotations and title included, with its rotation: its lower left corner is at
    (vp.x + dx, vp.y + dy)."""
    r = _turn(measure(project, vp).extent, rotation_of(vp))
    return r[2] - r[0], r[3] - r[1], r[0], r[1]


def _mm_per(project: Any) -> float:
    from .project import MM_PER
    return MM_PER[project.manifest["unit"]]


def rect_of(project: Any, vp: Mapping[str, Any]) -> Rect:
    w, h, dx, dy = footprint(project, vp)
    return (vp["x"] + dx, vp["y"] + dy, vp["x"] + dx + w, vp["y"] + dy + h)


def content_rect(project: Any, vp: Mapping[str, Any]) -> Rect:
    r = _turn(measure(project, vp).content, rotation_of(vp))
    return (vp["x"] + r[0], vp["y"] + r[1], vp["x"] + r[2], vp["y"] + r[3])


def _put(project: Any, vp: dict[str, Any], x0: float, y0: float) -> None:
    """Move a viewport so that the rectangle it covers has its lower left corner at (x0, y0)."""
    _, _, dx, dy = footprint(project, vp)
    vp["x"], vp["y"] = round(x0 - dx, 3), round(y0 - dy, 3)


def name_element(sheet: Mapping[str, Any]) -> dict[str, Any]:
    """The sheet-name element with every setting present (a sheet made before it existed has it hidden, so it prints as it always did)."""
    return {**NAME_DEFAULTS, **(sheet.get("name_element") or {})}


def name_rect(sheet: Mapping[str, Any], width: float, height: float) -> Rect | None:
    """What the visible sheet-name element covers on the paper, or None when it is hidden."""
    el = name_element(sheet)
    if not el["visible"] or not str(sheet.get("name", "")).strip():
        return None
    size = float(el["size"])
    w, h = _tw(str(sheet["name"]), size, el["weight"] == "bold", NAME_FAMILY.get(el["font"], "helvetica"), el["style"] == "italic"), (CAP + DESC) * size
    ax, ay = FRAME + INSET + float(el["dx"]), height - FRAME - INSET + float(el["dy"])
    x0 = {"left": 0.0, "center": -w / 2, "right": -w}[el["halign"]]
    y0 = {"top": -h, "middle": -h / 2, "bottom": 0.0}[el["valign"]]
    box = _turn((x0, y0, x0 + w, y0 + h), float(el["rotation"]))
    return (ax + box[0], ay + box[1], ax + box[2], ay + box[3])


def note_rects(sheet: Mapping[str, Any]) -> list[Rect]:
    """What each note on the paper covers (a note's x, y is where its first line sits; later lines run below it)."""
    out = []
    for n in sheet.get("notes", []):
        lines = str(n["text"]).split("\n")
        size = float(n["size"])
        out.append((n["x"], n["y"] - (len(lines) - 1) * 1.3 * size - DESC * size, n["x"] + max(_tw(t, size) for t in lines), n["y"] + CAP * size))
    return out


def furniture(sheet: Mapping[str, Any], width: float, height: float) -> list[Rect]:
    """What the paper already carries: the title block and the revision table above it."""
    tw, th = TITLE_BLOCK
    left, bottom = width - FRAME - tw, FRAME
    rows = min(len(sheet.get("revisions", [])), 6)
    out = [(left, bottom, width - FRAME, bottom + th)]
    if rows:
        out.append((left, bottom + th, width - FRAME, bottom + th + REVISION_ROW * (rows + 1)))
    return out


def _hits(a: Rect, b: Rect, gap: float = 0.0) -> bool:
    return a[0] < b[2] + gap and b[0] < a[2] + gap and a[1] < b[3] + gap and b[1] < a[3] + gap


def overlapping(project: Any, sheet: Mapping[str, Any]) -> list[tuple[str, str]]:
    """Pairs of viewports whose rectangles cover one another, as (id, id)."""
    rects = [(vp["id"], rect_of(project, vp)) for vp in sheet.get("viewports", []) if _drawn(project, vp)]
    return [(a, b) for i, (a, ra) in enumerate(rects) for b, rb in rects[i + 1:] if _hits(ra, rb)]


def _drawn(project: Any, vp: Mapping[str, Any]) -> bool:
    """Whether the sheet actually draws this viewport (a viewport whose view, picture or report is gone is reported by the model check and takes no room)."""
    kind = kind_of(vp)
    if kind == "snapshot":
        return vp["id"] in project.snapshots
    if kind == "report":
        return any(r["id"] == vp["report_id"] for r in project.manifest["reports"])
    view = next((v for v in project.manifest["views"] if v["id"] == vp.get("view_id")), None)
    return view is not None and (kind == "model" or view["kind"] == "schedule" or vp["view_id"] in project.drawings)


def _first_fit(size: tuple[float, float], area: Rect, obstacles: list[Rect]) -> tuple[float, float] | None:
    """The top-most, then left-most position where a rectangle of this size lies inside ``area``, clear of every obstacle by ``GAP``."""
    w, h = size
    xs = sorted({area[0]} | {r[2] + GAP for r in obstacles})
    ys = sorted({area[3] - h} | {r[1] - GAP - h for r in obstacles}, reverse=True)
    for y in ys:
        if y < area[1] - 1e-9:
            continue
        for x in xs:
            if x + w > area[2] + 1e-9:
                continue
            if not any(_hits((x, y, x + w, y + h), o, GAP) for o in obstacles):
                return round(x, 3), round(y, 3)
    return None


def usable(sheet: Mapping[str, Any], width: float, height: float) -> Rect:
    return (FRAME + INSET, FRAME + INSET, width - FRAME - INSET, height - FRAME - INSET)


def place_free(project: Any, sheet: dict[str, Any], vp: dict[str, Any]) -> bool:
    """Give a new viewport the first free place on the paper, moving nothing that is already there. False when nothing is free (the viewport then keeps the
    stepped-corner position it has, and the person decides: a larger paper, a smaller scale, or Arrange)."""
    from .project import paper_size
    width, height = paper_size(sheet["paper"])
    w, h, _, _ = footprint(project, vp)
    taken = furniture(sheet, width, height) + [rect_of(project, o) for o in sheet.get("viewports", []) if _drawn(project, o)]
    spot = _first_fit((w, h), usable(sheet, width, height), taken)
    if spot is None:
        return False
    _put(project, vp, *spot)
    return True


def arrange(project: Any, sheet: dict[str, Any], *, mode: str = "auto", rescale: bool = False) -> dict[str, Any]:
    """Lay the viewports out so that all of them are visible and none covers another or the title block.

    ``mode`` ``auto`` moves every viewport except those the person locked or placed by hand; ``all`` also moves the ones placed by hand; a locked viewport never
    moves. The scale of a view is never changed unless ``rescale`` is set, and then only to the nearest smaller scale that makes it fit. Viewports are placed largest
    first, each at the top-most then left-most free place. If something cannot be placed nothing is moved, and the answer says what and why."""
    from .project import SCALES, paper_size
    if mode not in ("auto", "all"):
        raise BadRequest("mode must be 'auto' or 'all'")
    width, height = paper_size(sheet["paper"])
    area = usable(sheet, width, height)
    drawn = [vp for vp in sheet.get("viewports", []) if _drawn(project, vp)]
    fixed = [vp for vp in drawn if vp.get("locked") or (mode == "auto" and vp.get("manual"))]
    moving = [vp for vp in drawn if vp not in fixed]
    placed: list[Rect] = furniture(sheet, width, height) + [rect_of(project, vp) for vp in fixed]
    plan: list[tuple[dict[str, Any], float, float, str | None]] = []
    failed: list[dict[str, Any]] = []
    for vp in sorted(moving, key=lambda v: -(lambda f: f[0] * f[1])(footprint(project, v))):
        trial, rescaled = dict(vp), None
        while True:
            w, h, _, _ = footprint(project, trial)
            spot = _first_fit((w, h), area, placed)
            if spot is not None or not rescale or kind_of(vp) not in ("view", "model") or trial["scale"] not in SCALES or trial["scale"] == SCALES[-1]:
                break
            trial["scale"] = SCALES[SCALES.index(trial["scale"]) + 1]
            rescaled = trial["scale"]
        if spot is None:
            failed.append({"id": vp["id"], "kind": kind_of(vp), "width_mm": round(w, 1), "height_mm": round(h, 1)})
            continue
        placed.append((spot[0], spot[1], spot[0] + w, spot[1] + h))
        plan.append((vp, spot[0], spot[1], rescaled))
    if failed:
        from ..tools.errors import Conflict
        raise Conflict(f"{len(failed)} viewport(s) do not fit on {sheet['paper']} without overlapping: " + ", ".join(f"{f['width_mm']:g} × {f['height_mm']:g} mm" for f in failed),
                       hint="Use a larger paper size, a smaller scale, or arrange again with 'rescale'. Nothing was moved.")
    for vp, x, y, scale in plan:
        if scale:
            vp["scale"] = scale
        _put(project, vp, x, y)
        vp.pop("manual", None)
    return {"moved": [vp["id"] for vp, *_ in plan], "kept": [vp["id"] for vp in fixed], "rescaled": {vp["id"]: s for vp, _, _, s in plan if s}}


def snap_lines(project: Any, sheet: Mapping[str, Any], exclude: set[str]) -> tuple[list[tuple[float, str]], list[tuple[float, str]]]:
    """The vertical (x) and horizontal (y) lines a moved rectangle may snap to, each with what it is: the margin of the area, the middle of the paper, the edges and middles
    of every other viewport, of the title block, the notes and the sheet name, and the sheet's own guides."""
    from .project import paper_size
    width, height = paper_size(sheet["paper"])
    area = usable(sheet, width, height)
    xs: list[tuple[float, str]] = [(area[0], "margin"), (area[2], "margin"), (width / 2, "centre of the sheet")]
    ys: list[tuple[float, str]] = [(area[1], "margin"), (area[3], "margin"), (height / 2, "centre of the sheet")]
    others: list[tuple[str, Rect]] = [("viewport", rect_of(project, o)) for o in sheet.get("viewports", []) if o["id"] not in exclude and _drawn(project, o)]
    others += [("title block", r) for r in furniture(sheet, width, height)] + [("note", r) for r in note_rects(sheet)]
    name = name_rect(sheet, width, height)
    if name is not None:
        others.append(("sheet name", name))
    for label, r in others:
        xs += [(r[0], label), (r[2], label), ((r[0] + r[2]) / 2, label)]
        ys += [(r[1], label), (r[3], label), ((r[1] + r[3]) / 2, label)]
    for g in sheet.get("guides", []):
        (xs if g["axis"] == "x" else ys).append((float(g["at"]), "guide"))
    return xs, ys


def snap_rect(project: Any, sheet: Mapping[str, Any], exclude: set[str], rect: Rect, tolerance: float = SNAP, grid: float = 0.0) -> tuple[float, float]:
    """Where a rectangle dropped at ``rect`` lands: each of its left, middle and right edges (and bottom, middle, top) is pulled to the nearest line within
    ``tolerance`` mm, horizontally and vertically on their own; without one, the lower left corner goes to the grid when there is a grid. Returns the new lower left corner."""
    xs, ys = snap_lines(project, sheet, exclude)

    def pull(edges: list[float], lines: list[tuple[float, str]], low: float) -> float:
        best = min(((abs(line - e), line - e) for e in edges for line, _ in lines if abs(line - e) <= tolerance), default=None)
        if best is not None:
            return low + best[1]
        return round(low / grid) * grid if grid > 0 else low
    w, h = rect[2] - rect[0], rect[3] - rect[1]
    return round(pull([rect[0], rect[0] + w / 2, rect[2]], xs, rect[0]), 3), round(pull([rect[1], rect[1] + h / 2, rect[3]], ys, rect[1]), 3)


def snap(project: Any, sheet: Mapping[str, Any], vp: Mapping[str, Any], x: float, y: float, grid: float = 0.0) -> tuple[float, float]:
    """Where a viewport dropped at (x, y) lands once it snaps to the edges and middles of the margin and of the other things on the paper, and to the sheet's guides
    (within ``SNAP`` mm), horizontally and vertically on their own."""
    w, h, dx, dy = footprint(project, vp)
    nx, ny = snap_rect(project, sheet, {vp["id"]}, (x + dx, y + dy, x + dx + w, y + dy + h), SNAP, grid)
    return round(nx - dx, 3), round(ny - dy, 3)


ALIGNMENTS = ("left", "right", "top", "bottom", "centre-horizontal", "centre-vertical", "distribute-horizontal", "distribute-vertical")


def align(project: Any, sheet: dict[str, Any], ids: list[str], how: str) -> list[str]:
    """Align the chosen viewports to the first one (or, for ``distribute``, space them evenly between the outermost two). Locked viewports stay where they are."""
    if how not in ALIGNMENTS:
        raise BadRequest(f"how must be one of: {', '.join(ALIGNMENTS)}")
    by_id = {vp["id"]: vp for vp in sheet.get("viewports", [])}
    chosen = [by_id[i] for i in dict.fromkeys(ids) if i in by_id]                          # in the order given: the first is the one the others line up with
    if len(chosen) != len(set(ids)) or len(chosen) < 2 or (how.startswith("distribute") and len(chosen) < 3):
        raise BadRequest("Choose at least two viewports on this sheet (three to distribute)")
    ref = rect_of(project, chosen[0])
    moved = []
    if how.startswith("distribute"):
        axis = 0 if how.endswith("horizontal") else 1
        ordered = sorted(chosen, key=lambda v: rect_of(project, v)[axis])
        sizes = [rect_of(project, v)[axis + 2] - rect_of(project, v)[axis] for v in ordered]
        first, last = rect_of(project, ordered[0]), rect_of(project, ordered[-1])
        span = last[axis + 2] - first[axis]
        gap = (span - sum(sizes)) / (len(ordered) - 1)
        if gap < 0:
            raise BadRequest("The viewports are too wide to spread out without overlapping")
        cursor = first[axis]
        for vp, size in zip(ordered, sizes):
            r = rect_of(project, vp)
            if not vp.get("locked") and abs(r[axis] - cursor) > 1e-6:
                _put(project, vp, cursor if axis == 0 else r[0], cursor if axis == 1 else r[1])
                vp["manual"] = True
                moved.append(vp["id"])
            cursor += size + gap
        return moved
    for vp in chosen[1:]:
        r = rect_of(project, vp)
        x0, y0 = {"left": (ref[0], r[1]), "right": (ref[2] - (r[2] - r[0]), r[1]), "top": (r[0], ref[3] - (r[3] - r[1])), "bottom": (r[0], ref[1]),
                  "centre-horizontal": ((ref[0] + ref[2] - (r[2] - r[0])) / 2, r[1]), "centre-vertical": (r[0], (ref[1] + ref[3] - (r[3] - r[1])) / 2)}[how]
        if not vp.get("locked") and (abs(x0 - r[0]) > 1e-6 or abs(y0 - r[1]) > 1e-6):
            _put(project, vp, x0, y0)
            vp["manual"] = True
            moved.append(vp["id"])
    return moved
