"""Printing and exporting several sheets in one operation.

The sheet view already draws a sheet as one SVG (``SheetView.printableSvg``): the same drawing the screen shows, the SLDC export embeds and the browser prints.
Batch output reuses that drawing and does not make a second one: the browser sends each selected sheet's SVG, and this module checks it against the project and
writes it as a vector PDF (``svgpdf``), as one multi-page file or one file per sheet.

* **Plan** (read-only): for each selected sheet its page, orientation, the scale at which it is placed when ``fit_to`` shrinks it onto another paper, and every
  reason it cannot be exported (it no longer exists, it places a view, report or picture that is gone, its paper is outside what a PDF can carry). The print preview
  and the export use the same plan, so the preview is the page that is written.
* **Export**: each sheet is checked again against the project's revision, converted on its own, and reported on its own. A sheet that fails is named with its reason and the
  others are still written (``on_error`` ``continue``, the default) or nothing is written (``stop``). A sheet is never skipped or written twice without being reported.
* **Destination**: a download (one PDF, or a zip of PDFs) or a folder under the application's data folder. A file that exists is never overwritten unless the person said
  so (``overwrite`` ``replace``): by default the new file gets a free name."""
from __future__ import annotations

import io
import re
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from ..tools.errors import BadRequest, Conflict, LimitExceeded, NotFound
from . import pdfwrite as W
from . import sheetviews as SV
from . import svgpdf as S

LAYOUTS = ("combined", "individual")
QUALITY = {"draft": 100, "standard": 200, "high": 300, "full": None}
DESTINATIONS = ("download", "folder")
OVERWRITE = ("rename", "refuse", "replace")
ON_ERROR = ("continue", "stop")
MAX_SHEETS = 200
MAX_SVG_BYTES = 8 * 1024 * 1024                               # one sheet's drawing in one request (the request limit of the server)
TOKENS = ("number", "name", "revision", "project", "project_number", "paper", "index", "date")
DEFAULT_TEMPLATE = {"combined": "{project} - sheets", "individual": "{number} - {name}"}
_FORBIDDEN = re.compile(r"[^\w .\-()]", re.UNICODE)
_RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}


def clean_options(p: Mapping[str, Any] | None) -> dict[str, Any]:
    """The options of an export, checked: unknown names and values are refused, not ignored."""
    p = dict(p or {})
    known = {"layout", "colour_mode", "quality", "fit_to", "template", "destination", "folder", "overwrite", "on_error", "confirm_replace"}
    extra = sorted(set(p) - known)
    if extra:
        raise BadRequest(f"Unknown print option(s): {', '.join(extra)}", details={"known": sorted(known)})

    def pick(key: str, choices: Sequence[str], default: str) -> str:
        value = p.get(key, default)
        if value not in choices:
            raise BadRequest(f"{key} must be one of: {', '.join(choices)}", details={"parameter": key, "actual": value})
        return str(value)
    out = {"layout": pick("layout", LAYOUTS, "combined"), "colour_mode": pick("colour_mode", S.COLOUR_MODES, "colour"), "quality": pick("quality", tuple(QUALITY), "standard"),
           "destination": pick("destination", DESTINATIONS, "download"), "overwrite": pick("overwrite", OVERWRITE, "rename"), "on_error": pick("on_error", ON_ERROR, "continue")}
    fit = p.get("fit_to")
    if fit not in (None, ""):
        from .project import PAPER_MM
        match = re.fullmatch(r"\s*(A[0-4])(?:\s+(?:Landscape|Portrait))?\s*", str(fit))
        if not match or match.group(1) not in PAPER_MM:
            raise BadRequest("fit_to must be a paper size from A0 to A4, such as 'A3'", details={"parameter": "fit_to", "actual": fit})
        out["fit_to"] = match.group(1)
    else:
        out["fit_to"] = None
    template = p.get("template")
    if template not in (None, ""):
        template = str(template)
        if len(template) > 120:
            raise BadRequest("The file name pattern is too long (at most 120 characters)")
        bad = sorted({t for t in re.findall(r"\{([^{}]*)\}", template) if t not in TOKENS})
        if bad or re.sub(r"\{[^{}]*\}", "", template).count("{") or "}" in re.sub(r"\{[^{}]*\}", "", template):
            raise BadRequest(f"The file name pattern may only use {', '.join('{' + t + '}' for t in TOKENS)}" + (f"; not {', '.join(bad)}" if bad else ""), details={"parameter": "template"})
    out["template"] = template or None
    folder = p.get("folder")
    if folder not in (None, ""):
        if not isinstance(folder, str) or len(folder) > 80 or _FORBIDDEN.search(folder) or folder.strip(" .") != folder or not folder:
            raise BadRequest("The export folder name may contain letters, digits, spaces, '.', '_' and '-' only (it is created inside SPADRA's exports folder)", details={"parameter": "folder"})
    out["folder"] = folder or None
    out["confirm_replace"] = p.get("confirm_replace") is True
    if out["overwrite"] == "replace" and not out["confirm_replace"]:
        raise Conflict("Replacing existing files needs confirmation", hint="Set confirm_replace to true, or choose 'rename' (a free name is used) or 'refuse'")
    return out


def safe_name(text: str, fallback: str = "sheet") -> str:
    """A file name stem that is valid on Windows, macOS and Linux: letters of any language, digits, spaces and ``. _ -``, no trailing dot or space, no device name."""
    out = _FORBIDDEN.sub("_", text.replace("/", "-").replace("\\", "-")).strip(" .") or fallback
    out = re.sub(r"\s+", " ", out)[:100].rstrip(" .")
    return f"_{out}" if out.lower() in _RESERVED else out


@dataclass
class SheetFacts:
    """What the project says about a sheet at the moment of the export (taken once, under the project lock)."""
    id: str
    number: str
    name: str
    revision: str
    paper: str
    width: float
    height: float
    problems: list[str] = field(default_factory=list)

    @property
    def orientation(self) -> str:
        return "Landscape" if self.width >= self.height else "Portrait"


def facts(project: Any, ids: Sequence[str]) -> list[SheetFacts]:
    """The facts of the chosen sheets, in the order asked. An id that is repeated or does not exist is reported, not dropped."""
    from .project import paper_size
    if not isinstance(ids, (list, tuple)) or not ids:
        raise BadRequest("Choose at least one sheet")
    if len(ids) > MAX_SHEETS:
        raise LimitExceeded(f"At most {MAX_SHEETS} sheets can be exported at once")
    if not all(isinstance(i, str) for i in ids):
        raise BadRequest("Sheet ids must be text")
    dup = sorted({i for i in ids if list(ids).count(i) > 1})
    if dup:
        raise BadRequest("A sheet is selected more than once", details={"sheets": dup}, hint="Select each sheet once")
    by_id = {s["id"]: s for s in project.manifest["sheets"]}
    out = []
    for sid in ids:
        sheet = by_id.get(sid)
        if sheet is None:
            out.append(SheetFacts(sid, "?", "", "", "", 0.0, 0.0, ["The sheet no longer exists"]))
            continue
        w, h = paper_size(sheet["paper"])
        f = SheetFacts(sid, sheet["number"], sheet["name"], str(sheet.get("revision", "")), sheet["paper"], w, h)
        gone = [vp for vp in sheet.get("viewports", []) if not SV._drawn(project, vp)]
        for vp in gone:
            kind = SV.kind_of(vp)
            label = vp.get("title") or {"snapshot": "a 3D snapshot", "report": "a report"}.get(kind) or "a view"
            f.problems.append(f"It places {label} that no longer exists ({kind}); remove it from the sheet first")
        out.append(f)
    return out


@dataclass
class PagePlan:
    sheet: SheetFacts
    page_width: float
    page_height: float
    scale: float
    offset: tuple[float, float]

    def public(self) -> dict[str, Any]:
        s = self.sheet
        return {"id": s.id, "number": s.number, "name": s.name, "revision": s.revision, "paper": s.paper, "orientation": s.orientation, "width_mm": s.width, "height_mm": s.height,
                "page_width_mm": round(self.page_width, 3), "page_height_mm": round(self.page_height, 3), "scale_factor": round(self.scale, 6),
                "offset_mm": [round(self.offset[0], 3), round(self.offset[1], 3)], "problems": list(s.problems), "ok": not s.problems}


def page_plan(f: SheetFacts, fit_to: str | None) -> PagePlan:
    """The page a sheet is written on. Without ``fit_to`` it is the sheet's own paper at full size (every drawing scale holds). With it, the sheet is placed on the named
    paper (turned to the sheet's orientation), reduced or enlarged by one factor to fit and centred; the factor is reported so nothing is hidden."""
    if f.width <= 0:
        return PagePlan(f, 0.0, 0.0, 1.0, (0.0, 0.0))
    if not (10.0 <= f.width <= 5000.0 and 10.0 <= f.height <= 5000.0):
        f.problems.append(f"Its paper ({f.width:g} × {f.height:g} mm) is outside the sizes a PDF page can carry (10 to 5000 mm)")
    if not fit_to:
        return PagePlan(f, f.width, f.height, 1.0, (0.0, 0.0))
    from .project import PAPER_MM
    short, long = sorted(PAPER_MM[fit_to])
    pw, ph = (long, short) if f.width >= f.height else (short, long)
    k = min(pw / f.width, ph / f.height)
    return PagePlan(f, pw, ph, k, ((pw - f.width * k) / 2, (ph - f.height * k) / 2))


def plan(project: Any, ids: Sequence[str], options: Mapping[str, Any]) -> dict[str, Any]:
    """Read-only: the pages the export would write and every reason a sheet cannot be exported."""
    opts = clean_options(options)
    pages = [page_plan(f, opts["fit_to"]) for f in facts(project, ids)]
    rescaled = [p for p in pages if abs(p.scale - 1.0) > 1e-9]
    return {"revision": project.revision, "options": opts, "sheets": [p.public() for p in pages], "ok": all(not p.sheet.problems for p in pages),
            "notes": ([f"{len(rescaled)} sheet(s) are placed on {opts['fit_to']} at a reduced or enlarged size; the drawing scales printed on them no longer hold"] if rescaled else [])}


def file_name(template: str, f: SheetFacts, index: int, project_name: str, project_number: str, when: datetime) -> str:
    values = {"number": f.number, "name": f.name or "Untitled", "revision": f.revision, "project": project_name or "Project", "project_number": project_number, "paper": f.paper,
              "index": f"{index:02d}", "date": when.strftime("%Y-%m-%d")}
    return safe_name(re.sub(r"\{([a-z_]+)\}", lambda m: values.get(m.group(1), ""), template))


def _unique(stem: str, taken: set[str], ext: str) -> str:
    name, n = stem, 2
    while f"{name}{ext}".lower() in taken:
        name = f"{stem} ({n})"
        n += 1
    taken.add(f"{name}{ext}".lower())
    return f"{name}{ext}"


@dataclass
class Outcome:
    sheet: dict[str, Any]
    ok: bool
    warnings: list[str] = field(default_factory=list)
    error: str | None = None


@dataclass
class Result:
    files: list[tuple[str, bytes, list[str]]] = field(default_factory=list)       # (file name, data, ids of the sheets in it)
    outcomes: list[Outcome] = field(default_factory=list)
    stopped: bool = False

    def public(self) -> dict[str, Any]:
        failed = [o for o in self.outcomes if not o.ok]
        return {"sheets": [{**o.sheet, "status": "exported" if o.ok else "failed", "warnings": o.warnings, **({"error": o.error} if o.error else {})} for o in self.outcomes],
                "exported": sum(1 for o in self.outcomes if o.ok), "failed": len(failed), "files": [{"name": n, "bytes": len(d), "sheets": ids} for n, d, ids in self.files],
                "stopped": self.stopped}


def build(project_name: str, project_number: str, selected: Sequence[SheetFacts], svgs: Mapping[str, str], options: Mapping[str, Any], *, when: datetime | None = None,
          step: Callable[[float, str], None] | None = None, authors: Mapping[str, str] | None = None) -> Result:
    """Write the PDFs. ``svgs`` maps a sheet id to the drawing the browser made of it. Nothing here touches the project or the disk."""
    opts = clean_options(options)
    when = when or datetime.now(timezone.utc)
    step = step or (lambda _p, _m: None)
    pages = [page_plan(f, opts["fit_to"]) for f in selected]
    result = Result()
    dpi = QUALITY[opts["quality"]]
    taken: set[str] = set()
    renders: list[tuple[PagePlan, Any, S.Report]] = []
    for n, pp in enumerate(pages):
        f = pp.sheet
        label = f"{f.number} {f.name}".strip()
        step(0.05 + 0.75 * n / max(1, len(pages)), f"Preparing sheet {label} ({n + 1} of {len(pages)})")
        info = {"id": f.id, "number": f.number, "name": f.name}
        try:
            if f.problems:
                raise ValueError("; ".join(f.problems))
            svg = svgs.get(f.id)
            if not svg:
                raise ValueError("The drawing of this sheet was not received")
            root = S.parse_svg(svg)
            w, h = S.page_size_mm(root)
            if abs(w - f.width) > 0.05 or abs(h - f.height) > 0.05:
                raise ValueError(f"The drawing received is {w:g} × {h:g} mm but the sheet's paper is {f.width:g} × {f.height:g} mm")
            renders.append((pp, root, S.Report()))
            result.outcomes.append(Outcome(info, True))
        except (ValueError, S.SvgUnsupported, W.PdfError) as exc:
            result.outcomes.append(Outcome(info, False, error=str(exc)))
            if opts["on_error"] == "stop":
                result.stopped = True
                return result
    todo = {id(pp): o for (pp, _, _), o in zip(renders, [o for o in result.outcomes if o.ok])}

    def document(items: Sequence[tuple[PagePlan, Any, S.Report]], title: str) -> bytes:
        doc = W.PdfDocument(title=title, author=(authors or {}).get(items[0][0].sheet.id, ""), subject=f"{project_name}" + (f" ({project_number})" if project_number else ""),
                            keywords="SPADRA, sheet", created=when)
        for pp, root, _ in items:
            f = pp.sheet
            page = doc.add_page(pp.page_width, pp.page_height, f"{f.number} {f.name}")
            doc.outline.append((f"{f.number} {f.name}".strip(), len(doc.pages) - 1))
            rep = S.draw_sheet(page, root, S.Options(colour_mode=opts["colour_mode"], max_dpi=dpi, embed_fonts=True), scale=pp.scale, offset=pp.offset)
            outcome = todo[id(pp)]
            outcome.warnings = sorted(set(rep.warnings))
            outcome.sheet.update({"pages": 1, "page_width_mm": round(pp.page_width, 3), "page_height_mm": round(pp.page_height, 3), "scale_factor": round(pp.scale, 6)})
        return doc.save()
    if not renders:
        return result
    try:
        if opts["layout"] == "combined":
            step(0.85, "Writing the PDF")
            name = _unique(file_name(opts["template"] or DEFAULT_TEMPLATE["combined"], renders[0][0].sheet, 1, project_name, project_number, when), taken, ".pdf")
            result.files.append((name, document(renders, f"{project_name} - sheets" if project_name else "Sheets"), [pp.sheet.id for pp, _, _ in renders]))
        else:
            for n, item in enumerate(renders, 1):
                f = item[0].sheet
                step(0.8 + 0.18 * n / len(renders), f"Writing {f.number} {f.name}".strip())
                name = _unique(file_name(opts["template"] or DEFAULT_TEMPLATE["individual"], f, n, project_name, project_number, when), taken, ".pdf")
                result.files.append((name, document([item], f"{project_name} - {f.number} {f.name}".strip(" -")), [f.id]))
    except (S.SvgUnsupported, W.PdfError) as exc:
        # A sheet whose drawing cannot be written is found while writing (a picture that is damaged, say): the whole batch is reported, not guessed at.
        for o in result.outcomes:
            if o.ok:
                o.ok, o.error = False, f"Writing the PDF failed: {exc}"
        result.files.clear()
    return result


def as_download(result: Result, when: datetime) -> tuple[bytes, str, str]:
    """One file to download: the PDF itself, or a zip of the PDFs when there are several."""
    if len(result.files) == 1:
        name, data, _ = result.files[0]
        return data, name, "application/pdf"
    buf = io.BytesIO()
    stamp = (when.year if when.year >= 1980 else 1980, when.month, when.day, when.hour, when.minute, when.second)
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data, _ in result.files:
            info = zipfile.ZipInfo(name, stamp)
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, data)
    return buf.getvalue(), "sheets.zip", "application/zip"


def write_folder(base: Path, folder: str | None, project_name: str, result: Result, overwrite: str) -> list[dict[str, Any]]:
    """Write the files into ``base/<folder or project>``. A file is created exclusively, so one that exists is never overwritten by accident."""
    target = base / safe_name(folder or project_name or "project")
    target.mkdir(parents=True, exist_ok=True)
    out = []
    for name, data, ids in result.files:
        path = target / name
        stem, ext = path.stem, path.suffix
        n = 2
        while True:
            try:
                with open(path, "wb" if overwrite == "replace" else "xb") as fh:
                    fh.write(data)
                break
            except FileExistsError:
                if overwrite == "refuse":
                    out.append({"name": name, "written": False, "reason": "A file of that name already exists and was left as it is", "sheets": ids})
                    path = None                                                      # type: ignore[assignment]
                    break
                path = target / f"{stem} ({n}){ext}"
                n += 1
        if path is not None:
            out.append({"name": path.name, "written": True, "path": str(path), "sheets": ids, "replaced": overwrite == "replace"})
    return out


# ------------------------------------------------------------------------------------------------------------------------------- staging
@dataclass
class Staged:
    id: str
    ids: list[str]
    options: dict[str, Any]
    revision: int
    project_id: str
    created: float
    svgs: dict[str, str] = field(default_factory=dict)


class Staging:
    """Holds the drawings of the selected sheets between the requests that upload them (one request carries one sheet, because a request is limited to 8 MiB) and
    the job that writes the PDFs. A session expires after half an hour and the whole store is bounded."""
    TTL = 1800.0
    MAX_TOTAL = 256 * 1024 * 1024

    def __init__(self) -> None:
        import threading
        self._items: dict[str, Staged] = {}
        self._lock = threading.Lock()

    def _expire(self, now: float) -> None:
        for key in [k for k, v in self._items.items() if now - v.created > self.TTL]:
            del self._items[key]

    def create(self, ids: list[str], options: dict[str, Any], revision: int, project_id: str) -> Staged:
        import time
        from ..tools.validation import new_id
        with self._lock:
            now = time.time()
            self._expire(now)
            if len(self._items) >= 8:
                raise LimitExceeded("Too many exports are being prepared", hint="Finish or cancel one first")
            item = Staged(new_id(), list(ids), options, revision, project_id, now)
            self._items[item.id] = item
            return item

    def get(self, key: Any) -> Staged:
        with self._lock:
            item = self._items.get(str(key))
        if item is None:
            raise NotFound("This export was not prepared or has expired; start it again")
        return item

    def put(self, key: Any, sheet_id: str, svg: str) -> Staged:
        item = self.get(key)
        if sheet_id not in item.ids:
            raise BadRequest("That sheet is not part of this export")
        if len(svg.encode("utf-8")) > MAX_SVG_BYTES:
            raise LimitExceeded(f"The drawing of this sheet is larger than {MAX_SVG_BYTES // (1024 * 1024)} MiB, the most one request can carry")
        with self._lock:
            if sum(len(v) for i in self._items.values() for v in i.svgs.values()) + len(svg) > self.MAX_TOTAL:
                raise LimitExceeded("The drawings waiting to be exported take too much memory")
            item.svgs[sheet_id] = svg
        return item

    def take(self, key: Any) -> Staged:
        item = self.get(key)
        with self._lock:
            self._items.pop(item.id, None)
        return item

    def discard(self, key: Any) -> None:
        with self._lock:
            self._items.pop(str(key), None)


def run_job(app: Any, job: Any, p: Mapping[str, Any]) -> Any:
    """The background operation ``export.sheets``: write the PDFs of a prepared session."""
    from . import jobs as J
    staged = app.print_staging.take(p.get("session"))
    job.step(0.02, "Checking the sheets")
    with app.lock:
        project = J._project(app, job)
        if project.manifest["id"] != staged.project_id or project.revision != staged.revision:
            raise Conflict("The project changed while the sheets were being prepared", hint="Start the export again")
        selected = facts(project, staged.ids)
        name, number = project.name, str(project.manifest.get("number", ""))
        authors = {s["id"]: str((s.get("titleblock") or {}).get("drawn_by", "")) for s in project.manifest["sheets"]}
    missing = [f.id for f in selected if f.id not in staged.svgs and not f.problems]
    if missing:
        raise BadRequest("The drawings of some selected sheets were not received", details={"sheets": missing})
    when = datetime.now(timezone.utc)
    result = build(name, number, selected, staged.svgs, staged.options, when=when, step=job.step, authors=authors)
    public = result.public()
    if not result.files:
        job.step(1.0, "Nothing was written")
        return public
    if staged.options["destination"] == "folder":
        job.step(0.97, "Saving the files")
        public["written"] = write_folder(app.settings.data_dir / "exports", staged.options["folder"], name, result, staged.options["overwrite"])
    else:
        job.file = as_download(result, when)
    return public
