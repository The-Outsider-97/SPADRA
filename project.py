"""SPADRA's project: the one place that ties a model, drawings, levels, views and sheets together.

A project is a folder ``<name>.spadra/`` holding

* ``project.json``  - the manifest (identity, units, levels, views, sheets, and the revision and SHA-256 of every file below),
* ``model.sgeo``    - the 3D model, an SLAI ``SGEODocument`` (walls and other elements, with their semantics),
* ``drawings/<id>.sdrw`` - one SLAI ``SDRWDocument`` per drawing view (a floor plan per level, and so on).

Geometry is never stored or parsed here: SGEO and SDRW own it. This module owns only what neither format can express (the project
identity, levels, view and sheet lists) and the rules for changing the project:

* every change is a **command** (``execute``): validated, applied to a copy-on-write snapshot, all-or-nothing, one project revision;
* ``expected_revision`` rejects a change that was built against an older project (a stale UI or a stale AI proposal);
* ``undo``/``redo`` swap whole-document snapshots, so a complex edit can never be half undone;
* ``save`` writes each changed document atomically and the manifest last; ``open`` verifies the digests and says what differs.

Wall geometry is *derived*: a wall is stored as parameters (start, end, thickness, height, level, base offset) and its box and
transform are regenerated from them, so editing a parameter edits the geometry deterministically.
"""
from __future__ import annotations

import json
import math
import re
import shutil
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from ..tools.errors import BadRequest, Conflict, LimitExceeded, NotFound, StorageError
from ..tools.storage import atomic_write, atomic_write_json
from ..tools.validation import boolean, integer, new_id, number, text

from src.utils.sdrw import SDRWDocument
from src.utils.sgeo import SGEODocument
from src.utils.spatial_formats.common.errors import ResourceLimitError, SpatialFormatError
from src.utils.spatial_formats.sdrw.annotations import hatch_lines

from . import animation_authoring as AA
from . import door_swing as DS
from . import motion_laws as ML
from . import family_schedule as FS
from . import numerics as NUM
from . import model_constraints as MC
from . import family_templates as FT
from . import animation_bridge as AB
from . import documentation as D
from . import interop as IO
from . import attachments as AT
from . import bimdata as BD
from . import requirements as RQ
from . import layers as LY
from . import measurements as MS
from . import reports as RP
from . import sheetviews as SV
from . import sheetlayout as SL
from . import quantities as Q
from .utils import process_lock as PL
from .utils.spadra_errors import BackupDamaged
from .utils.spadra_helpers import MM_PER, SUFFIX, UNITS, now_iso as _now, sha256_hex, slug
from . import structural as ST
from . import elements as E
from . import geometry as G
from . import annotations as AN
from . import dimension_links as DL
from . import autorooms as AR
from . import cutting as CU
from . import foundations as FD
from . import forms as FX
from . import design_spec as DSP
from . import reconstruct as RC
from . import georef as GR
from . import assistance as AS
from . import arrays as AY
from . import datums as DT
from . import families as FM
from . import scripting as SC
from . import procedural as PG
from . import stairs as SR
from . import gutters as GU
from . import curtainwall as CW
from . import wall_locks as WL
from . import sheets as SH
from . import checks as CK
from . import relationships as RS
from . import viewrange as VR
from . import visualization as VZ

PROJECT_FORMAT = "spadra.project"
PROJECT_VERSION = 1
NS = E.NS                                      # metadata namespace for SPADRA's own element parameters
MATERIALS = E.MATERIALS
BACKUP_DIR = ".backups"                         # inside the project folder; ``open`` never reads it, so it cannot disturb a project
BACKUPS_KEPT = 5
AUTOSAVE_MARKER = "autosave.json"                # written last, like a backup's: an autosave folder without it was interrupted and is ignored
AUTOSAVES_KEPT = 2                               # per project: the newest complete one and the one before it
AUTOSAVE_OWNER = "owner.txt"                      # written first: which running SPADRA the folder belongs to (see ``utils/process_lock.py``), so another one leaves it alone
SAVING_DIR = ".saving"                          # inside the project folder: the next version, written whole before any file of the current one is replaced
SAVING_MARKER = "save.json"                     # written last in it: the save is complete and only has to be moved into place
SAVE_LOCK = ".save.lock"
SAVE_LOCK_SECONDS = 15.0
BACKUP_MARKER = "backup.json"                   # written last: a backup folder without it was interrupted and is ignored
_BACKUP_ID = re.compile(r"^\d{8}T\d{6}Z-r\d{1,9}(-\d{1,3})?$")
_PROJECT_ID = re.compile(r"^[A-Za-z0-9_-][A-Za-z0-9_.-]{0,79}$")
NO_DRAWING = ("3d", "schedule")                 # view kinds that have no SDRW document of their own
MAX_COORD = 1.0e9                              # drawing units; anything larger is a typo, not a building
MAX_POINTS = 10_000
CATEGORIES = ("Walls", "Doors", "Windows", "Roof windows", "Floors", "Roofs", "Gutters", "Downpipes", "Drains", "Flashings", "Stairs", "Structural", "Rooms", "Grids", "Generic Models", "Extrusions", "Voids", "Sweeps", "Foundations", "Curtain walls", "Arrays")
CATEGORY_KEY = {"wall": "Walls", "door": "Doors", "window": "Windows", "roof_window": "Roof windows", "floor": "Floors", "roof": "Roofs", "gutter": "Gutters", "downpipe": "Downpipes", "drain": "Drains", "flashing": "Flashings", "stair": "Stairs", "structural": "Structural", "room": "Rooms",
                "grid": "Grids", "generic": "Generic Models", "extrusion": "Extrusions", "void": "Voids", "sweep": "Sweeps", "foundation": "Foundations", "curtainwall": "Curtain walls", "array": "Arrays"}


def _finite(value: Any, label: str, limit: float = MAX_COORD) -> float:
    try:
        v = float(value)
    except (TypeError, ValueError) as exc:
        raise BadRequest(f"{label} must be a number") from exc
    if isinstance(value, bool) or not math.isfinite(v) or abs(v) > limit:
        raise BadRequest(f"{label} must be a finite number no larger than {limit:g} in magnitude")
    return v


def _point(value: Any, label: str) -> tuple[float, float]:
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise BadRequest(f"{label} must be a point [x, y]")
    return (_finite(value[0], f"{label}.x"), _finite(value[1], f"{label}.y"))


def _plane(value: Any, factor: float) -> list[tuple[float, float]] | None:
    """A reference plane given as two plan points in drawing units, in metres; ``None`` when there is none."""
    if value is None:
        return None
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise BadRequest("plane must be two points [[x, y], [x, y]]")
    a, b = (_point(value[0], "plane point 1"), _point(value[1], "plane point 2"))
    return [(a[0] * factor, a[1] * factor), (b[0] * factor, b[1] * factor)]


def _list(value: Any, label: str) -> list[Any]:
    if not isinstance(value, list):
        raise BadRequest(f"{label} must be a list")
    return value


def _ids(value: Any, label: str = "ids") -> list[str]:
    if not isinstance(value, (list, tuple)) or not value or len(value) > 5000 or not all(isinstance(v, str) and 0 < len(v) <= 80 for v in value):
        raise BadRequest(f"{label} must be a non-empty list of ids")
    return list(value)


@dataclass
class Undo:
    label: str
    key: str                                   # "model" or "drawing:<id>"
    before: Any
    manifest: Any = None                       # the project structure (sheets, levels, views) as it was, so a sheet can be undone too
    extra: dict = field(default_factory=dict)  # other documents the same command changed (key -> the document as it was): a tag follows its element, a level takes its plan
    assets: tuple[dict, dict] | None = None  # byte strings are immutable and shared with the project


class AutosaveOwner:
    """This running SPADRA, as the owner of the recovery copies it writes. It holds a lock for as long as the process lives, which is how another one knows the copies are in use."""

    def __init__(self, base: Path | str) -> None:
        self.id = new_id()
        self._path = _owner_lock(Path(base), self.id)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = PL.hold(self._path) if PL.available() else None

    def release(self) -> None:
        if self._lock is not None:
            self._lock.release()
            self._lock = None
            self._path.unlink(missing_ok=True)


def _owner_lock(base: Path, owner: str) -> Path:
    return base / ".owners" / f"{owner}.lock"


def _autosave_owner(folder: Path) -> str | None:
    try:
        owner = (folder / AUTOSAVE_OWNER).read_text(encoding="ascii").strip()
    except (OSError, ValueError):
        return None
    return owner if re.fullmatch(r"[A-Za-z0-9-]{1,80}", owner) else None


def _autosave_in_use(base: Path, folder: Path) -> bool:
    """Whether the SPADRA that wrote this copy is still running. A folder without an owner is one that another process is creating this very moment, or an old one."""
    owner = _autosave_owner(folder)
    if owner is None:
        try:
            return not (folder / AUTOSAVE_MARKER).is_file() and datetime.now(timezone.utc).timestamp() - folder.stat().st_mtime < 60
        except OSError:
            return False
    return PL.available() and PL.is_held(_owner_lock(base, owner))


@dataclass
class Project:
    root: Path | None
    manifest: dict[str, Any]
    model: SGEODocument
    drawings: dict[str, SDRWDocument]
    undo_depth: int = 100
    backups_kept: int = BACKUPS_KEPT
    dirty: bool = False
    undo_stack: list[Undo] = field(default_factory=list)
    redo_stack: list[Undo] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    _commands: dict[str, Callable[..., Any]] = field(default_factory=dict, repr=False)
    _touched: dict[str, Any] = field(default_factory=dict, repr=False)     # copies of the documents the running command has changed besides its own
    reports: dict[str, bytes] = field(default_factory=dict, repr=False)    # generated project reports (SLDC), written to reports/ on save
    snapshots: dict[str, bytes] = field(default_factory=dict, repr=False)  # the pictures of 3D snapshots placed on sheets (PNG, by viewport id), written to snapshots/ on save
    _cache: dict = field(default_factory=dict, repr=False)                  # derived data keyed by revision (cleared whenever the revision moves)
    _saved_manifest_hash: str | None = field(default=None, repr=False)        # disk version this session may safely replace
    _prepared_manifest_hash: str | None = field(default=None, repr=False)     # and the one it last prepared itself, when moving it into place failed half way
    observers: list = field(default_factory=list, repr=False)               # called with a plain event dict after a command, undo or redo (history recording); never copied to a scratch project
    provenance: Any = field(default=None, repr=False)                       # the application's history recorder, when one is attached (see provenance_bridge.py)
    _prov_id: str | None = field(default=None, repr=False)                  # the project id the history ledger was last written under (differs from the id after Save As)

    # ------------------------------------------------------------------------------------------------------------ lifecycle
    @classmethod
    def create(cls, name: str, *, unit: str = "mm", root: Path | None = None, undo_depth: int = 100) -> "Project":
        name = text(name, "name", 80)
        if unit not in UNITS:
            raise BadRequest(f"unit must be one of {', '.join(UNITS)}")
        level_ids = [new_id() for _ in range(3)]
        levels = [{"id": level_ids[0], "name": "Level 01", "elevation": 0.0}, {"id": level_ids[1], "name": "Level 02", "elevation": 3.2},
                  {"id": level_ids[2], "name": "Roof Level", "elevation": 6.4}]
        views = [{"id": new_id(), "kind": "3d", "name": "3D Model"}]
        drawings: dict[str, SDRWDocument] = {}
        for level in levels:                                       # every level, including the roof, has an openable plan
            vid = new_id()
            views.append({"id": vid, "kind": "plan", "name": level["name"], "level_id": level["id"]})
            drawings[vid] = SDRWDocument.new(level["name"], unit=unit)
        for side in ("east", "north", "south", "west"):             # the four elevations, as a new project in a drawing office starts with
            vid = new_id()
            views.append({"id": vid, "kind": "elevation", "name": side.title(), "side": side})
            drawings[vid] = SDRWDocument.new(side.title(), unit=unit)
        manifest = {"format": PROJECT_FORMAT, "version": PROJECT_VERSION, "id": new_id(), "name": name, "unit": unit, "revision": 0,
                    "created": _now(), "modified": _now(), "levels": levels, "views": views, "sheets": [], "reports": [], "files": {}}
        project = cls(root, manifest, SGEODocument.new(name, unit="m"), drawings, undo_depth=undo_depth, dirty=True)
        project._register()
        return project

    @classmethod
    def open(cls, folder: Path | str, *, undo_depth: int = 100) -> "Project":
        import json
        root = Path(folder)
        finished = cls._settle_interrupted_save(root)
        manifest_path = root / "project.json"

        def damaged(reason: str) -> BadRequest:
            """The project's own list of files is unusable: say so, with the complete earlier versions that can be opened instead."""
            backups = cls.list_backups(root)
            return BadRequest(reason, hint="Open one of its backups instead" if backups else "No backup of it was found in its .backups folder", details={"path": str(root), "damaged": "project.json", "backups": backups})
        if not manifest_path.is_file():
            if cls.list_backups(root):
                raise damaged(f"{root} has no project.json")
            raise NotFound(f"{root} is not a SPADRA project (no project.json)")
        try:
            manifest_bytes = manifest_path.read_bytes()
            manifest = json.loads(manifest_bytes)
        except (OSError, ValueError) as exc:
            raise damaged(f"project.json cannot be read: {exc}") from exc
        if not isinstance(manifest, dict) or manifest.get("format") != PROJECT_FORMAT:
            raise damaged("project.json is not a SPADRA project manifest")
        if isinstance(manifest.get("version", 0), bool) or not isinstance(manifest.get("version", 0), int):
            raise damaged("project.json is damaged: 'version' is not a number")
        if int(manifest.get("version", 0)) > PROJECT_VERSION:
            raise BadRequest(f"This project was saved by a newer SPADRA (format {manifest.get('version')}); this version reads up to {PROJECT_VERSION}")
        for key, kind in (("id", str), ("name", str), ("unit", str), ("levels", list), ("views", list), ("sheets", list)):
            if key not in manifest:
                raise damaged(f"project.json is missing '{key}'")
            if not isinstance(manifest[key], kind) or (kind is list and not all(isinstance(i, dict) for i in manifest[key])):
                raise damaged(f"project.json is damaged: '{key}' is not what a project holds")
        warnings: list[str] = [finished] if finished else []
        manifest.setdefault("reports", [])                          # projects saved before reports existed
        manifest.setdefault("panel_assets", {})                     # projects saved before custom panels existed
        files = manifest.get("files") or {}

        def load(rel: str, opener: Callable[..., Any]) -> Any:
            path = root / rel
            if not path.is_file():
                raise NotFound(f"The project file {rel} is missing")
            recorded = files.get(rel, {}).get("sha256")
            if recorded and sha256_hex(path.read_bytes()) != recorded:
                warnings.append(f"{rel} was changed outside SPADRA since the project was last saved")
            return opener(path, mode="write")

        model = load("model.sgeo", SGEODocument.open)
        drawings = {v["id"]: load(f"drawings/{v['id']}.sdrw", SDRWDocument.open) for v in manifest["views"] if v.get("kind") not in NO_DRAWING}
        project = cls(root, manifest, model, drawings, undo_depth=undo_depth, warnings=warnings,
                      _saved_manifest_hash=sha256_hex(manifest_bytes))
        for entry in list(manifest["reports"]):
            path = root / "reports" / f"{entry['id']}.sldc"
            try:
                data = path.read_bytes()
                if entry.get("sha256") and sha256_hex(data) != entry["sha256"]:
                    warnings.append(f"The report '{entry['name']}' was changed outside SPADRA since it was saved")
                project.reports[entry["id"]] = data
            except OSError:
                manifest["reports"].remove(entry)
                warnings.append(f"The report '{entry['name']}' is missing from the project folder and was dropped from the list")
        for sheet in manifest["sheets"]:
            for vp in list(sheet.get("viewports", [])):
                if SV.kind_of(vp) != "snapshot":
                    continue
                try:
                    data = (root / "snapshots" / f"{vp['id']}.png").read_bytes()
                    SV.png_size(data)
                    if vp["image"].get("sha256") and sha256_hex(data) != vp["image"]["sha256"]:
                        warnings.append(f"The 3D snapshot on sheet {sheet['number']} was changed outside SPADRA since it was saved")
                    project.snapshots[vp["id"]] = data
                except (OSError, BadRequest, LimitExceeded):
                    sheet["viewports"].remove(vp)
                    warnings.append(f"The 3D snapshot on sheet {sheet['number']} is missing or damaged in the project folder and was removed from the sheet")
        project._register()
        return project

    def save(self, folder: Path | str | None = None) -> dict[str, Any]:
        """Write the project. ``folder`` (Save As) must not already hold a project. Documents first, the manifest last."""
        target = Path(folder) if folder is not None else self.root
        if target is None:
            raise BadRequest("This project has not been saved yet: choose where to save it")
        if folder is not None and (target / "project.json").exists() and self.root != target:
            raise Conflict(f"{target} already holds a project; choose another name", hint="SPADRA never overwrites another project")
        if target.suffix != SUFFIX:
            raise BadRequest(f"A project folder name must end in {SUFFIX}")
        fresh = not target.exists()
        try:
            (target / "drawings").mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            from ..tools.errors import classify_oserror
            raise classify_oserror(exc, "save the project") from exc
        try:
            with self._saving(target):
                return self._save(target)
        except BaseException:
            if fresh and not (target / "project.json").exists():
                shutil.rmtree(target, ignore_errors=True)                     # a folder that never became a project must not block the next try under the same name
            raise

    @staticmethod
    @contextmanager
    def _saving(target: Path):
        """One process at a time writes a project folder. Without ``portalocker`` the check of the manifest's hash is the only protection, as it was before."""
        if not PL.available():
            yield
            return
        try:
            with PL.process_lock(target / SAVE_LOCK, SAVE_LOCK_SECONDS):
                yield
        except PL.LockBusy as exc:
            raise Conflict("Another SPADRA window is saving this project", hint="Wait a moment and save again") from exc

    def _save(self, target: Path) -> dict[str, Any]:
        manifest_path = target / "project.json"
        if (target / SAVING_DIR).is_dir():
            self._settle_saving(target)
            shutil.rmtree(target / SAVING_DIR, ignore_errors=True)           # one too damaged to complete: this save replaces it
        if target == self.root and manifest_path.is_file():
            # A second SPADRA process (or an external editor) may have saved a
            # newer project since this session opened it. Do not overwrite it.
            if self._saved_manifest_hash is None or sha256_hex(manifest_path.read_bytes()) not in (self._saved_manifest_hash, self._prepared_manifest_hash):
                raise Conflict("This project changed on disk since it was opened or last saved",
                               hint="Open the newer project or use Save As to keep both revisions")
        backup, backup_warning = None, None
        if target == self.root and manifest_path.is_file():                  # saving over what is on disk: keep the previous version first
            try:
                backup = self._backup(target, self.backups_kept)
            except (OSError, ValueError, StorageError) as exc:
                backup_warning = f"The previous version could not be backed up ({exc}); the project was saved anyway"
        # The whole new version is written into ``.saving`` first and the files of the current one are replaced only once it is complete. A full disk or a crash before that leaves the
        # current version untouched; a crash after it is finished by whoever opens or saves the folder next (``_settle_saving``).
        staging = target / SAVING_DIR
        staged: dict[str, str] = {}
        previous = {k: self.manifest.get(k) for k in ("files", "modified", "provenance")}

        def stage(rel: str, data: bytes) -> str:
            digest = sha256_hex(data)
            atomic_write(staging / rel, data)
            staged[rel] = digest
            return digest
        try:
            staging.mkdir(exist_ok=True)
            files: dict[str, Any] = {}
            pairs: list[tuple[str, Any]] = [("model.sgeo", self.model)] + [(f"drawings/{k}.sdrw", d) for k, d in self.drawings.items() if k in {v["id"] for v in self.manifest["views"]}]
            for rel, doc in pairs:
                # The document serialises itself (verified package, exact bytes); the file is written through the tools layer, which falls back to
                # writing in place where Windows refuses to rename inside a redirected folder (WinError 17), as SPlanner and SciCal rely on.
                revision = doc.revision
                files[rel] = {"sha256": stage(rel, doc.dumps()), "revision": revision}
            listed = {f"reports/{e['id']}.sldc": e for e in self.manifest["reports"]}
            for rel, entry in listed.items():
                files[rel] = {"sha256": stage(rel, self.reports[entry["id"]]), "revision": entry["revision"]}
            placed = {f"snapshots/{vp['id']}.png": vp for sheet in self.manifest["sheets"] for vp in sheet.get("viewports", []) if SV.kind_of(vp) == "snapshot"}
            for rel, vp in placed.items():
                files[rel] = {"sha256": stage(rel, self.snapshots[vp["id"]]), "revision": self.revision}
            self.manifest["files"] = files
            self.manifest["modified"] = _now()
            if self.provenance is not None:                              # the history is copied beside the project and its chain head recorded in the manifest
                entry = self.provenance.snapshot_for_save(self, target, into=staging)
                if entry is not None:
                    self.manifest["provenance"] = entry
                    staged[entry["file"]] = sha256_hex((staging / entry["file"]).read_bytes())
            atomic_write_json(staging / "project.json", self.manifest)
            prepared = staged["project.json"] = sha256_hex((staging / "project.json").read_bytes())
            atomic_write_json(staging / SAVING_MARKER, {"files": staged, "revision": self.revision})
        except BaseException as exc:
            shutil.rmtree(staging, ignore_errors=True)
            for key, value in previous.items():
                if value is None:
                    self.manifest.pop(key, None)
                else:
                    self.manifest[key] = value
            if isinstance(exc, OSError):
                from ..tools.errors import classify_oserror
                raise classify_oserror(exc, "save the project") from exc
            raise
        self._prepared_manifest_hash = prepared
        self._settle_saving(target)
        self._saved_manifest_hash = prepared
        for old in (target / "reports").glob("*.sldc") if (target / "reports").is_dir() else ():          # a deleted report's file goes once the manifest no longer lists it
            if f"reports/{old.name}" not in listed:
                old.unlink(missing_ok=True)
        for old in (target / "snapshots").glob("*.png") if (target / "snapshots").is_dir() else ():       # a removed snapshot's picture goes once no sheet shows it
            if f"snapshots/{old.name}" not in placed:
                old.unlink(missing_ok=True)
        self.root, self.dirty = target, False
        return {"path": str(target), "files": sorted(files), "revision": self.revision, "backup": backup, "backup_warning": backup_warning}

    @classmethod
    def _settle_interrupted_save(cls, root: Path) -> str | None:
        """Called when a folder is opened: finish or discard a save that never reached its end. Returns what a person should know, if anything."""
        if not (root / SAVING_DIR).is_dir():
            return None
        with cls._saving(root):                                              # waits for a save another window is in the middle of
            return cls._settle_saving(root) if (root / SAVING_DIR).is_dir() else None

    @staticmethod
    def _settle_saving(root: Path) -> str | None:
        """Move a complete prepared version into place, the manifest last, or discard one that was never completed. Safe to repeat: a crash in the middle is finished by the next call."""
        staging = root / SAVING_DIR
        try:
            wanted: dict[str, str] = json.loads((staging / SAVING_MARKER).read_text(encoding="utf-8"))["files"]
        except (OSError, ValueError, KeyError, TypeError):                    # no readable marker: it stopped while still being written, and nothing is moved before the marker is read back
            shutil.rmtree(staging, ignore_errors=True)
            return "A save was interrupted before it was complete. This is the version from the save before it."

        def matches(path: Path, digest: str) -> bool:
            return path.is_file() and sha256_hex(path.read_bytes()) == digest
        waiting = [rel for rel, digest in wanted.items() if matches(staging / rel, digest)]
        lost = [rel for rel, digest in wanted.items() if rel not in waiting and not matches(root / rel, digest)]
        if lost:
            return f"A save was interrupted and {', '.join(sorted(lost))} of it is damaged, so it was not completed. The version before it is in this project's backups."
        for rel in sorted(waiting, key=lambda r: r == "project.json"):
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            atomic_write(root / rel, (staging / rel).read_bytes())
        shutil.rmtree(staging, ignore_errors=True)
        return "A save that had been interrupted was completed."

    # ------------------------------------------------------------------------------------------------------------- backups
    @staticmethod
    def _backup(root: Path, keep: int = BACKUPS_KEPT) -> str:
        """Copy what is on disk (not what is open) into ``.backups/<id>/`` before it is replaced. A backup is a complete project folder, so
        it opens like any other; its marker file is written last, and only a folder with a marker counts as a backup. The oldest are removed
        beyond ``BACKUPS_KEPT``."""
        manifest = json.loads((root / "project.json").read_text(encoding="utf-8"))
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        base = f"{stamp}-r{int(manifest.get('revision', 0))}"
        name, n = base, 1
        while (root / BACKUP_DIR / name).exists():
            n += 1
            name = f"{base}-{n}"
        folder = root / BACKUP_DIR / name
        try:
            Project._copy_backup(root, folder, manifest)
        except BaseException:
            shutil.rmtree(folder, ignore_errors=True)                         # half a copy is no backup and only takes room
            raise
        kept = Project.list_backups(root)
        for old in kept[keep:]:
            shutil.rmtree(root / BACKUP_DIR / old["id"], ignore_errors=True)
        return name

    @staticmethod
    def _copy_backup(root: Path, folder: Path, manifest: Mapping[str, Any]) -> None:
        (folder / "drawings").mkdir(parents=True)
        copied: dict[str, str] = {}
        (folder / "reports").mkdir()
        (folder / "snapshots").mkdir()
        for rel in (["project.json", "model.sgeo"] + sorted(p.relative_to(root).as_posix() for p in (root / "drawings").glob("*.sdrw"))
                    + sorted(p.relative_to(root).as_posix() for p in (root / "reports").glob("*.sldc"))
                    + sorted(p.relative_to(root).as_posix() for p in (root / "snapshots").glob("*.png"))):
            data = (root / rel).read_bytes()
            atomic_write(folder / rel, data)
            copied[rel] = sha256_hex(data)
        atomic_write_json(folder / BACKUP_MARKER, {"created": _now(), "name": manifest.get("name"), "revision": manifest.get("revision", 0), "files": copied})

    @staticmethod
    def list_backups(root: Path | str | None) -> list[dict[str, Any]]:
        """The complete backups of a project folder, newest first."""
        if root is None:
            return []
        out: list[dict[str, Any]] = []
        base = Path(root) / BACKUP_DIR
        if not base.is_dir():
            return out
        for folder in base.iterdir():
            if not _BACKUP_ID.match(folder.name) or not (folder / BACKUP_MARKER).is_file():
                continue
            try:
                info = json.loads((folder / BACKUP_MARKER).read_text(encoding="utf-8"))
                size = sum(f.stat().st_size for f in folder.rglob("*") if f.is_file())
                out.append({"id": folder.name, "created": str(info["created"]), "name": str(info.get("name", "")), "revision": int(info.get("revision", 0)), "bytes": size})
            except (OSError, ValueError, KeyError, TypeError):
                continue
        return sorted(out, key=lambda b: (b["created"], b["id"]), reverse=True)

    @classmethod
    def recover(cls, root: Path | str, backup_id: str, *, undo_depth: int = 100) -> "Project":
        """Open a backup as a new, unsaved project (a copy: new id, never saved over the backup or the project it came from). Every file is
        checked against the hashes recorded when the backup was made; a backup that does not match is refused rather than opened."""
        if not _BACKUP_ID.match(str(backup_id)):
            raise BadRequest("That is not a backup name")
        folder = Path(root) / BACKUP_DIR / backup_id
        marker = folder / BACKUP_MARKER
        if not marker.is_file():
            raise NotFound("There is no complete backup with that name")
        try:
            recorded = json.loads(marker.read_text(encoding="utf-8"))["files"]
        except (OSError, ValueError, KeyError) as exc:
            raise BadRequest(f"The backup's record cannot be read: {exc}") from exc
        for rel, digest in recorded.items():
            path = folder / rel
            if not path.is_file() or sha256_hex(path.read_bytes()) != digest:
                raise BackupDamaged(f"The backup is damaged: {rel} does not match what was backed up", hint="Try an older backup")
        project = cls.open(folder, undo_depth=undo_depth)
        project.root = None
        project.manifest["id"] = new_id()
        project.manifest["commits"] = {}
        if not project.name.endswith("(recovered)"):
            project.manifest["name"] = f"{project.name[:66]} (recovered)"
        project.manifest["files"] = {}
        project.dirty = True
        return project

    # ------------------------------------------------------------------------------------------------------------- autosave (unsaved work)
    def autosave(self, base: Path | str, owner: "AutosaveOwner | None" = None) -> dict[str, Any] | None:
        """Write a recovery copy of the *open* project (unsaved changes included) under ``base/<project id>/``. A cheap no-op when nothing changed since the last one. It never touches
        the project's own folder, its saved-state, its ``dirty`` flag, its revision or its undo history, so a crash loses at most the work since the last autosave. A copy is a complete
        project folder; its marker, with the hash of every file, is written last, so an interrupted write is ignored rather than opened, and the previous complete copy stays until the
        new one is complete. The provenance history is not copied (it is kept beside the project on a real save).

        ``owner`` names the running SPADRA: only copies of this one, or of one that is no longer running, are ever removed here."""
        if not self.dirty or getattr(self, "_autosaved_revision", None) == self.revision:
            return None
        manifest = _clone(self.manifest)
        project_id = str(manifest["id"])
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        root = Path(base) / project_id
        first = name = f"{stamp}-r{self.revision}"
        n = 1
        try:
            root.mkdir(parents=True, exist_ok=True)
            while True:
                try:
                    (root / name).mkdir()                                     # creating it is the claim: two windows can pick the same name in the same second
                    break
                except FileExistsError:
                    n += 1
                    name = f"{first}-{n}"
        except OSError as exc:
            from ..tools.errors import classify_oserror
            raise classify_oserror(exc, "write a recovery copy") from exc
        folder = root / name
        try:
            self._write_autosave(folder, manifest, project_id, owner)
        except BaseException as exc:
            shutil.rmtree(folder, ignore_errors=True)                         # on a full disk a new half copy every minute would make it worse; the last complete one stays
            if isinstance(exc, OSError):
                from ..tools.errors import classify_oserror
                raise classify_oserror(exc, "write a recovery copy") from exc
            raise
        self._autosaved_revision = self.revision
        mine = [a for a in Project.list_autosaves(base, project_id) if not a["in_use"] or (owner is not None and a["owner"] == owner.id)]
        for old in mine[AUTOSAVES_KEPT:]:
            shutil.rmtree(root / old["id"], ignore_errors=True)
        for leftover in root.iterdir():                                       # folders whose marker never came (a crash while writing)
            if leftover != folder and leftover.is_dir() and not (leftover / AUTOSAVE_MARKER).is_file() and not _autosave_in_use(Path(base), leftover):
                shutil.rmtree(leftover, ignore_errors=True)
        return {"id": name, "project": project_id, "revision": self.revision, "path": str(folder)}

    def _write_autosave(self, folder: Path, manifest: dict[str, Any], project_id: str, owner: "AutosaveOwner | None") -> None:
        if owner is not None:
            (folder / AUTOSAVE_OWNER).write_text(owner.id, encoding="ascii")
        (folder / "drawings").mkdir()
        files: dict[str, Any] = {}
        pairs: list[tuple[str, Any]] = [("model.sgeo", self.model)] + [(f"drawings/{k}.sdrw", d) for k, d in self.drawings.items() if k in {v["id"] for v in manifest["views"]}]
        for rel, doc in pairs:
            data = doc.dumps()
            atomic_write(folder / rel, data)
            files[rel] = {"sha256": sha256_hex(data), "revision": doc.revision}
        listed = {f"reports/{e['id']}.sldc": e for e in manifest["reports"]}
        for rel, entry in listed.items():
            data = self.reports[entry["id"]]
            (folder / "reports").mkdir(exist_ok=True)
            atomic_write(folder / rel, data)
            files[rel] = {"sha256": sha256_hex(data), "revision": entry["revision"]}
        placed = {f"snapshots/{vp['id']}.png": vp for sheet in manifest["sheets"] for vp in sheet.get("viewports", []) if SV.kind_of(vp) == "snapshot"}
        for rel, vp in placed.items():
            (folder / "snapshots").mkdir(exist_ok=True)
            data = self.snapshots[vp["id"]]
            atomic_write(folder / rel, data)
            files[rel] = {"sha256": sha256_hex(data), "revision": self.revision}
        manifest["files"] = files
        manifest["modified"] = _now()
        atomic_write_json(folder / "project.json", manifest)
        hashes = {rel: sha256_hex((folder / rel).read_bytes()) for rel in ["project.json", *files]}
        atomic_write_json(folder / AUTOSAVE_MARKER, {"created": _now(), "name": manifest.get("name"), "revision": self.revision, "project": project_id,
                                                     "origin": str(self.root) if self.root is not None else None, "files": hashes})

    @staticmethod
    def list_autosaves(base: Path | str, project_id: str | None = None) -> list[dict[str, Any]]:
        """The complete autosaves under ``base`` (those of one project, or of every project), newest first. Damaged or unfinished ones are not listed."""
        out: list[dict[str, Any]] = []
        root = Path(base)
        if not root.is_dir():
            return out
        for project_dir in ([root / project_id] if project_id else sorted(p for p in root.iterdir() if p.is_dir())):
            if not project_dir.is_dir():
                continue
            for folder in project_dir.iterdir():
                if not _BACKUP_ID.match(folder.name) or not (folder / AUTOSAVE_MARKER).is_file():
                    continue
                try:
                    info = json.loads((folder / AUTOSAVE_MARKER).read_text(encoding="utf-8"))
                    out.append({"id": folder.name, "project": project_dir.name, "created": str(info["created"]), "name": str(info.get("name", "")), "revision": int(info.get("revision", 0)),
                                "owner": _autosave_owner(folder), "in_use": _autosave_in_use(root, folder), "origin": info.get("origin"), "bytes": sum(f.stat().st_size for f in folder.rglob("*") if f.is_file())})
                except (OSError, ValueError, KeyError, TypeError):
                    continue
        return sorted(out, key=lambda b: (b["created"], b["id"]), reverse=True)

    @classmethod
    def recover_autosave(cls, base: Path | str, project_id: str, autosave_id: str, *, undo_depth: int = 100) -> "Project":
        """Open an autosave as a new, unsaved project: a copy with a new id, never saved over the project it came from. Every file is checked against the hash recorded when it was
        written; one that does not match is refused (``BackupDamaged``) rather than opened."""
        if not _BACKUP_ID.match(str(autosave_id)) or not _PROJECT_ID.match(str(project_id)):
            raise BadRequest("That is not an autosave name")
        folder = Path(base) / project_id / autosave_id
        marker = folder / AUTOSAVE_MARKER
        if not marker.is_file():
            raise NotFound("There is no complete autosave with that name")
        try:
            recorded = json.loads(marker.read_text(encoding="utf-8"))["files"]
        except (OSError, ValueError, KeyError) as exc:
            raise BadRequest(f"The autosave's record cannot be read: {exc}") from exc
        for rel, digest in recorded.items():
            path = folder / rel
            if not path.is_file() or sha256_hex(path.read_bytes()) != digest:
                raise BackupDamaged(f"The autosave is damaged: {rel} does not match what was written", hint="Try an older autosave, or the last saved version")
        project = cls.open(folder, undo_depth=undo_depth)
        project.root = None
        project.manifest["id"] = new_id()
        project.manifest["commits"] = {}
        if not project.name.endswith("(recovered)"):
            project.manifest["name"] = f"{project.name[:66]} (recovered)"
        project.manifest["files"] = {}
        project.dirty = True
        return project

    @staticmethod
    def discard_autosaves(base: Path | str, project_id: str, owner: "AutosaveOwner | None" = None) -> int:
        """Remove the autosaves of one project (after a real save, or when the person chooses to). Those another running SPADRA is still writing stay: its unsaved work is not ours to
        throw away. Returns how many complete copies were removed."""
        if not _PROJECT_ID.match(str(project_id)):                            # never "." or "..": those would name the folder itself or the whole data folder
            raise BadRequest("That is not a project id")
        root = Path(base) / project_id
        if not root.is_dir():
            return 0
        removed = 0
        for folder in list(root.iterdir()):
            if not folder.is_dir() or (_autosave_in_use(Path(base), folder) and (owner is None or _autosave_owner(folder) != owner.id)):
                continue
            removed += _BACKUP_ID.match(folder.name) is not None and (folder / AUTOSAVE_MARKER).is_file()
            shutil.rmtree(folder, ignore_errors=True)
        try:
            root.rmdir()                                                     # only when nothing is left in it
        except OSError:
            pass
        return removed

    def save_as(self, folder: Path | str, name: str | None = None) -> dict[str, Any]:
        """Write a copy of the project to a new folder and continue working on the copy. The copy is a different project (new id, and the
        new name if one is given); the original folder is never touched. If the write fails the open project keeps its own name and id."""
        target = Path(folder)
        if target.exists() and any(target.iterdir()):
            raise Conflict(f"{target} already exists", hint="Save As never overwrites another folder; choose another name")
        before = (self.manifest["id"], self.manifest["name"], self.root, self.dirty, self.manifest.get("files"), self.manifest.get("modified"), self.manifest.get("commits"))
        prov_before = (self._prov_id, self.manifest.get("provenance"))
        self.manifest["id"] = new_id()
        self.manifest["commits"] = {}                                # the copy is a different project; commits of this one were decided for this one
        assistance_before = _clone(self.manifest.get("assistance"))
        AS.on_copy(self.manifest)                                    # and so were its learning counts and dismissed suggestions
        if name:
            self.manifest["name"] = text(name, "name", 80)
        try:
            return self.save(target)
        except BaseException:
            self.manifest["id"], self.manifest["name"], self.root, self.dirty = before[:4]
            self._prov_id = prov_before[0]
            if prov_before[1] is None:
                self.manifest.pop("provenance", None)
            else:
                self.manifest["provenance"] = prov_before[1]
            self.manifest["commits"] = before[6] or {}
            if assistance_before is None:
                self.manifest.pop("assistance", None)
            else:
                self.manifest["assistance"] = assistance_before
            if before[4] is None:
                self.manifest.pop("files", None)
            else:
                self.manifest["files"] = before[4]
            if before[5] is not None:
                self.manifest["modified"] = before[5]
            raise

    def commit_ledger(self) -> "ProjectCommitLedger":
        """Decided commits (see ``commits.py``), kept in the manifest so they are saved with the project and not undone with its content."""
        return ProjectCommitLedger(self)

    def scratch(self) -> "Project":
        """A throw-away copy of the project in memory, for trying a change out (the assistant's preview). It has its own history, no folder, and is
        never saved or shown; nothing done to it can reach this project."""
        copy = Project.create(self.name, unit=self.manifest["unit"], undo_depth=self.undo_depth)
        copy.manifest = _clone(self.manifest)
        copy.model = self.model.copy(fresh_id=False)
        copy.drawings = {vid: doc.copy(fresh_id=False) for vid, doc in self.drawings.items()}
        copy.reports = dict(self.reports)
        copy.snapshots = dict(self.snapshots)
        copy.root = None
        return copy

    # ---------------------------------------------------------------------------------------------------------------- state
    @property
    def revision(self) -> int:
        return int(self.manifest["revision"])

    @property
    def name(self) -> str:
        return str(self.manifest["name"])

    def summary(self) -> dict[str, Any]:
        return {"id": self.manifest["id"], "name": self.name, "unit": self.manifest["unit"], "revision": self.revision, "dirty": self.dirty,
                "path": str(self.root) if self.root else None, "last_saved": self.manifest.get("modified") if self.root else None,
                "can_undo": bool(self.undo_stack), "can_redo": bool(self.redo_stack),
                "undo_label": self.undo_stack[-1].label if self.undo_stack else None, "warnings": list(self.warnings), "auto_rooms": AR.is_on(self),
                "default_materials": {category: E.default_material(self, category) for category in E.DEFAULT_MATERIALS}}

    def level(self, level_id: str) -> dict[str, Any]:
        for level in self.manifest["levels"]:
            if level["id"] == level_id:
                return level
        raise NotFound(f"Level {level_id} does not exist")

    def view(self, view_id: str) -> dict[str, Any]:
        for view in self.manifest["views"]:
            if view["id"] == view_id:
                return view
        raise NotFound(f"View {view_id} does not exist")

    def drawing(self, view_id: str) -> SDRWDocument:
        try:
            return self.drawings[view_id]
        except KeyError:
            raise NotFound(f"View {view_id} has no drawing") from None

    # ---------------------------------------------------------------------------------------------------------------- commands
    def _notify(self, event: dict[str, Any]) -> None:
        """Tell the observers (history) what just happened. An observer that fails is ignored: recording must never undo or block a modelling step."""
        for fn in list(self.observers):
            try:
                fn(self, event)
            except Exception:                                           # noqa: BLE001
                pass

    def execute(self, op: str, params: Mapping[str, Any] | None = None, *, expected_revision: int | None = None, strict: bool = False) -> dict[str, Any]:
        """Apply one command atomically. Raises ``Conflict`` for a stale revision, ``BadRequest``/``NotFound`` for a bad one;
        on any failure the project is exactly as it was. ``strict`` (opt-in, default off so nothing existing changes) refuses what a command would otherwise quietly repair or ignore:
        an opening placed beyond the ends of its wall (instead of being moved inside it) and a parameter the command never read (instead of being dropped)."""
        params = dict(params or {})
        handler = self._commands.get(op)
        if handler is None:
            raise BadRequest(f"Unknown command '{op}'", details={"commands": sorted(self._commands)})
        try:
            NUM.require_finite(params, op)                              # a NaN, an infinity or an overflowing number is refused by name before anything runs
        except BadRequest as exc:
            if self.observers:
                self._notify({"kind": "command.rejected", "op": op, "at": self.revision, "error": "BadRequest", "message": str(exc)[:300], "raw_params": params})
            raise
        if expected_revision is not None and int(expected_revision) != self.revision:
            if self.observers:
                self._notify({"kind": "command.rejected", "op": op, "at": self.revision, "error": "Conflict", "message": f"stale revision: expected {expected_revision}, now {self.revision}", "raw_params": params})
            raise Conflict(f"The project changed (now revision {self.revision}; this change was made for {expected_revision})",
                           hint="Review the current project and try again")
        run_params: Any = NUM.Tracked(params)
        key, label = handler.target(self, run_params)                   # type: ignore[attr-defined]
        doc = self.model if key == "model" else self.drawing(key.split(":", 1)[1])
        before = doc.copy(fresh_id=False)
        manifest_before = _clone(self.manifest)
        self._touched = {}
        self._running_key = key
        self._strict = bool(strict)
        model_edit = key == "model" and op.split(".")[0] not in ("anim", "project", "report", "bim", "script", "measure", "regulation")
        try:
            if model_edit:
                DL.bind(self)                                           # dimensions drawn on wall faces are linked to them before the model changes
            result = handler(self, run_params)
            if strict:
                NUM.require_all_read(run_params, op)
            if model_edit:
                from . import parametric_properties as PP
                PP.recompute_all(self)                                      # formulas follow geometry changes in the same undoable transaction
                if DL.enforce(self):                                        # locked dimensions and equal spacing are held after every change (or the command is refused)
                    PP.recompute_all(self)
            if key.startswith("drawing:"):
                E.refresh_opening_profiles_for_drawing(self, key.split(":", 1)[1],
                                                       MM_PER[self.manifest["unit"]] / 1000.0, before)
            if model_edit:
                if self.manifest.get("reference_hosts"):
                    from .reference_lines import reconcile
                    reconcile(self)
                if self.manifest.get("wall_locks"):
                    WL.reconcile(self)                                  # walls and the grid, reference or wall lines they are locked to hold each other, whichever moved
                GU.reconcile_drains(self)                               # ground inlets follow their downpipes, drains their floors (before the floors are re-cut)
                FD.reconcile(self)                                      # foundations follow the walls and columns they stand on, and strips re-cut their joints
                AY.reconcile(self)                                      # linked arrays follow their sources; items a person edited or deleted are let go
                PG.reconcile(self)                                      # generated façades follow their wall and its openings
                FX.reconcile(self)                                      # solids follow the voids that cut them
                AT.reconcile(self)                                      # walls attached to a roof or extended to a level follow it, and stand on their floor
                CW.reconcile(self)                                      # curtain walls follow the walls their ends are on, and their corners follow their neighbours
                AR.reconcile(self)                                      # rooms follow the walls that enclose them, inside the same command
                RS.reconcile(self)                                      # links and groups drop what the command deleted (nothing is left dangling)
                AN.sync_tags(self)                                      # tags follow their elements inside the same command
                DL.sync(self)                                           # dimensions on wall faces follow the faces (a layer added, a wall moved)
                GR.reconcile(self)                                      # geometry references (faces, edges, vertices) follow the edited geometry, or say they cannot
        except Exception as exc:
            self._rollback(key, before, manifest_before)
            if isinstance(exc, BadRequest):
                NUM.describe(exc, op, params)                                # a command's own validation message gets the same structured shape as the gateway's
            if self.observers:
                self._notify({"kind": "command.rejected", "op": op, "at": self.revision, "error": type(exc).__name__, "message": str(exc)[:300], "raw_params": params})
            if isinstance(exc, (G.GeometryError, SpatialFormatError)):   # the document or the geometry refused: a bad request, not a crash
                raise BadRequest(str(exc)) from exc
            raise
        finally:
            self._strict = False
        extra, self._touched = self._touched, {}
        revision_before = self.revision
        self.manifest["revision"] = self.revision + 1
        entry = Undo(label, key, before, manifest_before, extra)
        group = getattr(self, "_group_before", None)
        if group is None:
            self.undo_stack.append(entry)
            del self.undo_stack[:-self.undo_depth]
            self.redo_stack.clear()
        else:
            if self._individual_entries is not None:
                self._individual_entries.append(entry)
            group.setdefault(key, before)
            for other, snapshot in extra.items():
                group.setdefault(other, snapshot)
        self.dirty = True
        self._cache.clear()
        if self.observers:
            self._notify({"kind": "command", "op": op, "label": label, "before": revision_before, "after": self.revision, "raw_params": params, "result": result})
        ignored = [] if strict else NUM.unread(run_params)                      # what strict mode would have refused: said, so a misspelt name is not taken for a change that was made
        return {"revision": self.revision, "result": result, **({"ignored_parameters": ignored} if ignored else {})}

    @contextmanager
    def command_group(self, label: str, *, individual_undo: bool = False):
        """Keep the first snapshot of each touched document until execution and verification finish."""
        if getattr(self, "_group_before", None) is not None:
            raise Conflict("A project command group is already active")
        before = {}
        manifest = _clone(self.manifest)
        drawings = dict(self.drawings)
        assets = dict(self.reports), dict(self.snapshots)
        self._individual_entries = [] if individual_undo else None
        self._group_before = before
        completed = False
        try:
            yield
            completed = True
        finally:
            individual_entries = self._individual_entries
            self._individual_entries = self._group_before = None
            for vid in self.drawings.keys() - drawings.keys():
                before["drawing:" + vid] = None
            for vid in drawings.keys() - self.drawings.keys():
                before.setdefault("drawing:" + vid, drawings[vid])
            if before:
                key = next(iter(before))
                entry = Undo(label, key, before.pop(key), manifest, before, assets)
                if completed:
                    self.undo_stack.extend(individual_entries or [entry])
                    del self.undo_stack[:-self.undo_depth]
                    self.redo_stack.clear()
                else:
                    revision = self.revision
                    self._swap(entry)
                    self.manifest["revision"] = revision + 1
                    self._notify({"kind": "undo", "label": label, "before": revision, "after": self.revision})
            elif not completed:
                self.reports, self.snapshots = assets

    def touch(self, key: str) -> None:
        """Say that the running command is about to change a document other than its own (``"model"`` or ``"drawing:<view id>"``), so Undo and a
        failed command put it back together with the rest."""
        if key != getattr(self, "_running_key", None) and key not in self._touched:    # the command's own document is already saved as `before`: a second, later copy would undo nothing
            doc = self.model if key == "model" else self.drawing(key.split(":", 1)[1])
            self._touched[key] = doc.copy(fresh_id=False)

    def _rollback(self, key: str, before: Any, manifest_before: Any) -> None:
        self._restore(key, before)
        for k, doc in self._touched.items():
            self._restore(k, doc)
        self._touched = {}
        self.manifest = manifest_before

    def _restore(self, key: str, doc: Any) -> None:
        if key == "model":
            self.model = doc
        elif doc is None:
            self.drawings.pop(key.split(":", 1)[1], None)
        else:
            self.drawings[key.split(":", 1)[1]] = doc

    def _current(self, key: str) -> Any:
        return self.model if key == "model" else self.drawings.get(key.split(":", 1)[1])

    def _swap(self, entry: Undo) -> Undo:
        current = self._current(entry.key)
        current_extra = {k: self._current(k) for k in entry.extra}
        current_manifest = _clone(self.manifest)
        self._restore(entry.key, entry.before)
        for k, doc in entry.extra.items():
            self._restore(k, doc)
        revision, commits = self.manifest["revision"], self.manifest.get("commits", {})
        provenance = self.manifest.get("provenance")
        assistance = self.manifest.get("assistance")
        self.manifest = _clone(entry.manifest)                       # structure goes back with the document; the revision only ever moves forward
        self.manifest["revision"] = revision
        self.manifest["commits"] = commits                           # and so do the receipts of commits that happened: undoing a change must not forget it was committed
        if provenance is not None:                                   # history is never undone: the chain head stays what was last saved
            self.manifest["provenance"] = provenance
        if assistance is not None:                                   # the assistance mode and learning counts are settings, not edits: Undo leaves them alone
            self.manifest["assistance"] = assistance
        else:
            self.manifest.pop("assistance", None)
        self._cache.clear()
        current_assets = None
        if entry.assets is not None:
            current_assets = self.reports, self.snapshots
            self.reports, self.snapshots = entry.assets
        return Undo(entry.label, entry.key, current, current_manifest, current_extra, current_assets)

    def undo(self) -> dict[str, Any]:
        if not self.undo_stack:
            raise BadRequest("Nothing to undo")
        entry = self.undo_stack.pop()
        revision_before = self.revision
        self.redo_stack.append(self._swap(entry))
        self.manifest["revision"] = self.revision + 1
        self.dirty = True
        if self.observers:
            self._notify({"kind": "undo", "label": entry.label, "before": revision_before, "after": self.revision})
        return {"revision": self.revision, "label": entry.label}

    def redo(self) -> dict[str, Any]:
        if not self.redo_stack:
            raise BadRequest("Nothing to redo")
        entry = self.redo_stack.pop()
        revision_before = self.revision
        self.undo_stack.append(self._swap(entry))
        self.manifest["revision"] = self.revision + 1
        self.dirty = True
        if self.observers:
            self._notify({"kind": "redo", "label": entry.label, "before": revision_before, "after": self.revision})
        return {"revision": self.revision, "label": entry.label}

    def _register(self) -> None:
        for name in dir(_Commands):
            fn = getattr(_Commands, name)
            if callable(fn) and hasattr(fn, "target"):
                self._commands[name.replace("__", ".")] = fn

    # ------------------------------------------------------------------------------------------------------------------ reads
    def tree(self) -> dict[str, Any]:
        """The Project Browser, built from what is actually in the project: views, the SGEO model and SDRW drawings, levels, the model's
        families, element categories, sheets, the animation scene and its assets, and the generated reports."""
        views = self.manifest["views"]

        def node(kind: str, view: Mapping[str, Any]) -> dict[str, Any]:
            row = {"id": view["id"], "label": view["name"], "view_kind": kind, "open": {"kind": kind if kind in ("3d", "schedule") else "drawing", "id": view["id"]}}
            if kind in ("3d", "plan", "section", "elevation"):
                row["show_references"] = view.get("show_references", True)
            if kind == "3d":
                row["visual"] = VZ.normalise(view.get("visual"))               # always complete and valid, whatever the file held
            return row
        groups = {"3d": [], "plan": [], "section": [], "elevation": [], "schedule": []}
        for v in views:
            groups.setdefault(v["kind"], []).append(node(v["kind"], v))
        elements: dict[str, list[dict[str, Any]]] = {c: [] for c in CATEGORIES}
        by_family: dict[str, list[dict[str, Any]]] = {}
        for oid in all_ids(self.model):
            obj = self.model.get(oid)
            cat = CATEGORY_KEY.get(str(obj["metadata"].get(f"{NS}:category", "")))
            if cat:
                item = {"id": oid, "label": obj["name"] or cat[:-1], "select": {"model": oid}}
                elements[cat].append(item)
                if "family_id" in obj:
                    by_family.setdefault(obj["family_id"], []).append(item)
        sheets = []
        for s in self.manifest["sheets"]:
            state = SH.status(self, s)
            sheets.append({"id": s["id"], "label": f"{s['number']} - {s['name']}" if s["name"] else s["number"], "open": {"kind": "sheet", "id": s["id"]},
                           "detail": "changed since issue" if state["changed"] else f"rev {s['revision']}", "flag": "changed" if state["changed"] else None})
        drawings = [{"id": f"drawing-{v['id']}", "label": f"{v['name']}.sdrw", "detail": f"{self.drawings[v['id']].count()} items",
                     "open": {"kind": "drawing", "id": v["id"]}} for v in views if v["id"] in self.drawings and v["kind"] != "3d"]
        spec = self.model.animation()
        tracks = (spec or {}).get("tracks", [])
        scenes = [{"id": "scene-animation", "label": "Animation", "detail": f"{float(spec['duration']):g} s" if spec else "none yet", "open": {"kind": "3d", "id": groups["3d"][0]["id"], "timeline": True}}] if groups["3d"] else []
        names = {t["object_id"]: self.model.get(t["object_id"])["name"] for t in tracks if E.alive(self, t["object_id"])}
        assets = [{"id": f"track-{oid}", "label": names[oid], "detail": f"{sum(1 for t in tracks if t['object_id'] == oid)} track(s)", "select": {"model": oid}}
                  for oid in dict.fromkeys(t["object_id"] for t in tracks) if oid in names]
        assets += [{"id": f"marker-{e['id']}", "label": e["name"], "detail": f"marker at {float(e['time']):g} s"} for e in (spec or {}).get("events", [])]
        model_counts = sum(len(v) for v in elements.values())
        return {"sections": [
            {"id": "views", "label": "Views", "children": [
                {"id": "views-3d", "label": "3D Views", "children": groups["3d"]},
                {"id": "views-plan", "label": "Floor Plans", "children": groups["plan"]},
                {"id": "views-section", "label": "Sections", "children": groups["section"]},
                {"id": "views-elevation", "label": "Elevations", "children": groups["elevation"]},
                {"id": "views-schedule", "label": "Schedules", "children": groups["schedule"]}]},
            {"id": "models", "label": "Models", "children": [{"id": "model-sgeo", "label": "model.sgeo", "detail": f"{model_counts} elements", "open": {"kind": "3d", "id": groups["3d"][0]["id"]}}] if groups["3d"] else []},
            {"id": "drawings", "label": "Drawings", "children": drawings},
            {"id": "levels", "label": "Levels", "children": [{"id": l["id"], "label": l["name"], "detail": f"{l['elevation']:g} m",
                                                              **({"open": {"kind": "drawing", "id": pv["id"]}} if (pv := DT.plan_view(self, l["id"])) else {})} for l in self.manifest["levels"]]},
            {"id": "families", "label": "Families", "children": [
                {"id": f"family-{f['id']}", "label": f["name"], "detail": f"{f.get('instance_count', 0)} placed", "dialog": "families", "ref": f["id"],
                 "children": by_family.get(f["id"], [])} for f in FM.families(self)]},
            {"id": "categories", "label": "Categories", "children": [{"id": f"cat-{c}", "label": c, "children": elements[c]} for c in CATEGORIES]},
            {"id": "sheets", "label": "Sheets", "children": sheets},
            {"id": "scenes", "label": "Scenes", "children": scenes},
            {"id": "animation-assets", "label": "Animation assets", "children": assets},
            {"id": "reports", "label": "Reports", "children": [{"id": f"report-{r['id']}", "label": r["name"], "detail": f"revision {r['revision']}", "report": r["id"]} for r in self.manifest["reports"]]}]}

    def drawing_data(self, view_id: str) -> dict[str, Any]:
        doc = self.drawing(view_id)
        entities = []
        view_now = self.view(view_id)
        dim_frames = DL._frames(self, view_id) if view_now["kind"] == "plan" and view_now.get("level_id") else None
        for eid in all_ids(doc):
            e = doc.get(eid)
            item: dict[str, Any] = {"id": e["id"], "kind": e["kind"], "layer": e["layer"], "geometry": e["geometry"]}
            if e["kind"] == "dimension":
                item["primitives"] = doc.dimension_primitives(eid)
                item["text"] = doc.dimension_text(eid)
                if dim_frames is not None:
                    item["dim"] = DL.describe(self, view_id, eid, dim_frames)    # what it is tied to, whether it drives the model, which side stays, why not
            elif e["kind"] == "hatch":
                item["strokes"] = hatch_strokes(e["geometry"])
            entities.append(item)
        overlay, context = self.plan_layers(view_id)
        view = self.view(view_id)
        f = 1000.0 / MM_PER[self.manifest["unit"]]
        projection = D.project_view(self, view, f) if view["kind"] in ("section", "elevation") else None
        bounds = [list(b) for b in doc.bounds()] if entities else None
        if projection and projection["bounds"]:
            lo, hi = projection["bounds"]
            bounds = [[min(lo[0], bounds[0][0]), min(lo[1], bounds[0][1])], [max(hi[0], bounds[1][0]), max(hi[1], bounds[1][1])]] if bounds else [lo, hi]
        marks = D.section_marks(self, f) if view["kind"] == "plan" else []
        if overlay or marks:
            xs = [p[0] for w in overlay for p in w["polygon"]] + [q[0] for m in marks for q in (m["a"], m["b"])] + ([bounds[0][0], bounds[1][0]] if bounds else [])
            ys = [p[1] for w in overlay for p in w["polygon"]] + [q[1] for m in marks for q in (m["a"], m["b"])] + ([bounds[0][1], bounds[1][1]] if bounds else [])
            bounds = [[min(xs), min(ys)], [max(xs), max(ys)]]
        return {"view": self.view(view_id), "unit": doc.unit, "revision": self.revision, "doc_revision": doc.revision, "layers": doc.layers(),
                "entities": entities, "model": overlay, "context": context, "view_range": self.view_range(view_id), "bounds": bounds, "projection": projection,
                "section_marks": marks}

    def schedule(self, view_id: str) -> dict[str, Any]:
        view = self.view(view_id)
        if view["kind"] != "schedule":
            raise NotFound(f"'{view['name']}' is not a schedule")
        return {"view": view, "revision": self.revision, **D.view_schedule(self, view)}

    def view_range(self, view_id: str) -> dict[str, Any] | None:
        """A floor plan's resolved view range (see ``viewrange.py``): each boundary as the offset it is edited as and as an absolute elevation, in metres.
        None for a view that has none."""
        view = self.view(view_id)
        if view["kind"] != "plan" or not view.get("level_id"):
            return None
        reference = view.get("cut_reference_level") or view["level_id"]
        rng = VR.from_view(view, level_z=self.level(view["level_id"])["elevation"], reference_z=self.level(reference)["elevation"])
        out = rng.describe(reference_level=reference, level=view["level_id"])
        out["reference_name"] = self.level(reference)["name"]
        out["level_name"] = self.level(view["level_id"])["name"]
        out["snap_context"] = bool(view.get("snap_to_context", False))
        return out

    def plan_layers(self, view_id: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """What the model contributes to a floor plan, in two layers kept apart on purpose: the **items** (walls, doors, windows, floors, beams and the
        rest that this plan shows and the person can select and edit, cut or seen beyond the cut) and the **context** (other levels' geometry that lies
        within the view depth, as halftone footprints: reference only, never an item). Both are read from the elements' own parameters each time, so
        the plan can never disagree with the 3D model, and neither is stored: a level that moves or an element that is resized changes them."""
        view = self.view(view_id)
        if view["kind"] != "plan" or not view.get("level_id"):
            return [], []
        reference = view.get("cut_reference_level") or view["level_id"]
        cut_elevation = self.level(reference)["elevation"] + float(view.get("cut_offset", 1.5))
        base_elevation = self.level(view["level_id"])["elevation"]
        view_range = VR.from_view(view, level_z=base_elevation, reference_z=self.level(reference)["elevation"])
        context: list[dict[str, Any]] = []
        items = E.plan_items(self, view["level_id"], 1000.0 / MM_PER[self.manifest["unit"]], cut_elevation=cut_elevation, show_opening=bool(view.get("show_opening_direction", True)),
                             show_hatching=bool(view.get("show_material_hatching", True)),
                             top_elevation=cut_elevation + float(view.get("range_top", 1.5)),
                             bottom_elevation=base_elevation + float(view.get("range_bottom", -0.2)),
                             depth_elevation=view_range.depth_z, context=context, depth_enabled=view_range.depth_enabled)      # depth_z is the bottom when the depth is off
        if not view.get("show_references", True):
            items = [item for item in items if item["category"] not in ("reference_line", "reference_arc", "reference_polyline")]
        return items, context

    def plan_overlay(self, view_id: str) -> list[dict[str, Any]]:
        """The items of a floor plan (walls, doors, windows, floors, beams ...): what can be selected and edited. The halftone context is ``plan_layers``'."""
        return self.plan_layers(view_id)[0]

    def scene_data(self, max_vertices: int = 400_000, time: float | None = None) -> dict[str, Any]:
        """Every drawable object with world-space vertices. With ``time`` (seconds) the scene is the animation evaluated at that time
        by the SLAI Animation Agent; without it, the model as it is built."""
        if time is not None and self.model.animation() is not None:
            return self._animated_scene(max_vertices, float(time))
        objects, total = [], 0
        evaluated = D.evaluated_meshes(self)
        raw = self.model._model                                                # the native SGEO scene: one pass answers for every object
        related = RS.scene_flags(self)                                         # who follows whom, who is grouped with whom (empty when unused)
        matrices = raw.world_transforms()                                      # (asking per object re-validates the whole scene each time)
        for oid in all_ids(self.model, has_geometry=True):
            obj = self.model.get(oid)
            mesh = evaluated.get(oid) or self.model.tessellate(oid)
            t = matrices[oid]
            verts = [[t[0] * x + t[1] * y + t[2] * z + t[3], t[4] * x + t[5] * y + t[6] * z + t[7], t[8] * x + t[9] * y + t[10] * z + t[11]]
                     for x, y, z in mesh["vertices"]]
            total += len(verts)
            if total > max_vertices:
                raise LimitExceeded(f"The model has more than {max_vertices} vertices to draw", hint="Hide or simplify objects")
            meta = obj["metadata"]
            category = "void" if E.m(meta, "void_mode") else meta.get(f"{NS}:category", "generic")
            counts = E.m(meta, "layer_faces") or []
            layers = LY.stack(self, oid) if counts and category in LY.LAYERED else []
            layer_colors = ([{"count": int(n), "color": E.m(meta, "color") or lay.get("color") or
                             self.manifest.get("material_colors", {}).get(lay["material"]) or E.MATERIAL_COLORS.get(lay["material"])}
                            for n, lay in zip(counts, layers)] if len(counts) == len(layers) and sum(counts) == len(mesh["faces"]) else [])
            if category == "foundation":                                       # the concrete, each layer and the formwork in their own colours
                layer_colors = FD.part_colors(self, meta, len(mesh["faces"]))
            if category == "curtainwall":                                      # frame, glazing and door leaves, each in its own colour
                layer_colors = CW.part_colors(self, meta, len(mesh["faces"]))
            from . import parametric_properties as PP
            appearance = PP.appearance_rule(self, meta, oid)
            scoped_layers = PP.scoped_layer_appearance(self, oid, meta, len(mesh["faces"]), layer_colors)
            layer_gradients = None
            if scoped_layers is not None:
                layer_colors, layer_gradients = scoped_layers
                appearance = layer_gradients[0] if len(layer_gradients) == 1 else None
            elif appearance and appearance["mode"] == "solid":
                layer_colors = [{"count": len(mesh["faces"]), "color": appearance["top"]}]
            if not (appearance and appearance["mode"] == "gradient"):
                from . import edge_colors as EC
                painted = EC.face_runs(category, meta, verts, mesh["faces"], (appearance["top"] if appearance else None) or E.appearance_color(self, meta, oid) or E.MATERIAL_COLORS["Concrete"])
                if painted:                                                       # a coloured profile line colours only the faces made from it
                    layer_colors = painted
            if category in ("door", "window") and int(E.m(meta, "handle_faces", 0) or 0) and 0 < int(E.m(meta, "handle_faces")) < len(mesh["faces"]):
                from . import hardware as HW                                   # the handle is the last faces of the leaf's mesh: its own material colour
                nh = int(E.m(meta, "handle_faces"))
                layer_colors = [{"count": len(mesh["faces"]) - nh, "color": E.appearance_color(self, meta, oid) or E.MATERIAL_COLORS["Concrete"]},
                                {"count": nh, "color": HW.colour(self, HW.settings(meta, category == "door"))}]
            ridge = E.roof_ridge(meta) if category == "roof" else None
            ridge_handle = None
            if ridge:
                mid = [(ridge[0][i] + ridge[1][i]) / 2 for i in range(2)]
                across = E._rectangle([list(q) for q in E.m(meta, "boundary")])[2]
                z = E.level_elevation(self, E.m(meta, "level")) + float(E.m(meta, "offset", 0.0)) + E.roof_rise(meta)
                ridge_handle = {"point": [*mid, z], "across": list(across), "offset_mm": float(E.m(meta, "ridge_offset", 0.0)) * 1000}
            extra: dict[str, Any] = {}
            runs = E.m(meta, "component_faces")
            if runs and sum(int(r["count"]) for r in runs) == len(mesh["faces"]):            # which part every face is, for picking one part
                if category == "downpipe":                                     # the Properties key of a downpipe part: a component or a connector
                    runs = [{**r, "part": ("conn:" if str(r["id"]).startswith("k") else "comp:") + str(r["id"])} for r in runs]
                elif category == "curtainwall":
                    runs = [{**r, "part": str(r["id"])} for r in runs]
                extra["components"] = runs
            if category == "curtainwall":
                extra["door_handles"] = CW.door_handles(self, oid)
            elif category == "door":
                extra["door_handles"] = E.door_handles(self, oid)
            objects.append({**extra, "id": oid, "name": obj["name"], "category": category,
                            "material": meta.get(f"{NS}:material"), "color": E.appearance_color(self, meta, oid), "vertices": verts, "faces": mesh["faces"],
                            "gradient": appearance if appearance and appearance["mode"] == "gradient" else None,
                            "layer_gradients": layer_gradients,
                            "layer_colors": layer_colors,
                            "ridge_handle": ridge_handle,
                            "layer_points": self._layer_points(category, meta, verts, mesh["faces"]),
                            **related.get(oid, {})})
        # Derived geometry, not the source's unmodified bounding box,
        # defines camera fit and zoom extent.
        from .reference_lines import display_items
        references = list(display_items(self))
        points = [vertex for item in objects for vertex in item["vertices"]]
        points.extend(q for datum in references for q in datum["points"])
        bounds = None
        if points:
            lo = [min(v[i] for v in points) for i in range(3)]
            hi = [max(v[i] for v in points) for i in range(3)]
            bounds = [lo, hi]
        return {"unit": "m", "revision": self.revision, "objects": objects, "bounds": bounds, "references": references}

    @staticmethod
    def _layer_points(category: str, meta: Mapping[str, Any], verts: list[list[float]], faces: list[list[int]]) -> list[dict[str, Any]]:
        """World-space handles derived from real host geometry, never guessed screen offsets."""
        if not verts or category not in ("wall", "floor", "roof"):
            return []
        if category == "wall":
            a, b = meta.get(f"{NS}:start"), meta.get(f"{NS}:end")
            if not a or not b:
                return []
            dx, dy = b[0] - a[0], b[1] - a[1]
            length = (dx * dx + dy * dy) ** 0.5
            if length < 1e-9:
                return []
            nx, ny = -dy / length, dx / length
            z = (min(v[2] for v in verts) + max(v[2] for v in verts)) / 2
            mid = [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2, z]
            thick = float(meta.get(f"{NS}:thickness", 0.2))
            return [{"side": side, "point": [mid[0] + sign * nx * (thick / 2 + 0.05), mid[1] + sign * ny * (thick / 2 + 0.05), z]}
                    for side, sign in (("left", 1), ("right", -1))]
        # The largest outward-facing surface on each side is a stable place for a
        # layer control, including pitched roofs. Its offset follows its normal.
        best: dict[str, tuple[float, list[float]]] = {}
        names = ("top", "bottom") if category == "floor" else ("outside", "inside")
        for face in faces:
            if len(face) < 3:
                continue
            try:
                a, b, c = (verts[face[i]] for i in range(3))
            except (IndexError, TypeError):
                continue
            u, v = [b[i] - a[i] for i in range(3)], [c[i] - a[i] for i in range(3)]
            n = [u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0]]
            area = sum(x * x for x in n) ** 0.5
            if area < 1e-9 or abs(n[2]) < area * 0.2:
                continue
            side = names[0 if n[2] > 0 else 1]
            point = [sum(p[i] for p in (a, b, c)) / 3 + n[i] * 0.05 / area for i in range(3)]
            if side not in best or area > best[side][0]:
                best[side] = (area, point)
        return [{"side": side, "point": best[side][1]} for side in names if side in best]

    def _still_look(self, max_vertices: int) -> dict[str, dict[str, Any]]:
        """How the still scene paints each object (layer colours and gradients, profile-coloured faces, component parts, handles), by element id, kept per revision.
        An animated scene moves the same faces, so it takes its paint from here instead of repeating the rules."""
        cached = getattr(self, "_still_look_cache", None)
        if cached and cached[0] == self.revision:
            return cached[1]
        look: dict[str, dict[str, Any]] = {}
        try:
            for o in self.scene_data(max_vertices)["objects"]:
                look[o["id"]] = {"faces": len(o["faces"]), "look": {k: o[k] for k in ("gradient", "layer_gradients", "layer_colors", "components", "door_handles", "ridge_handle") if k in o}}
        except LimitExceeded:
            look = {}
        self._still_look_cache = (self.revision, look)
        return look

    def _animated_scene(self, max_vertices: int, time: float) -> dict[str, Any]:
        from src.utils.spatial_formats.sgeo.tessellation import tessellate
        evaluated = AB.BRIDGE.evaluate(self.model, time)
        still = self._still_look(max_vertices)
        objects, total = [], 0
        for oid in evaluated.geometric_ids():                                    # visible objects that have geometry, at this time
            state = evaluated.get_object_state(oid)
            obj, t = state["object"], state["world_transform"]
            mesh = tessellate(obj["geometry"])
            verts = [[t[0] * x + t[1] * y + t[2] * z + t[3], t[4] * x + t[5] * y + t[6] * z + t[7], t[8] * x + t[9] * y + t[10] * z + t[11]]
                     for x, y, z in mesh["vertices"]]
            total += len(verts)
            if total > max_vertices:
                raise LimitExceeded(f"The model has more than {max_vertices} vertices to draw", hint="Hide or simplify objects")
            meta = obj["metadata"]
            from . import parametric_properties as PP
            appearance = PP.appearance_rule(self, meta, oid)
            scoped_layers = PP.scoped_layer_appearance(self, oid, meta, len(mesh["faces"]), [])
            layer_colors, layer_gradients = scoped_layers if scoped_layers is not None else ([], None)
            if scoped_layers is not None:
                appearance = layer_gradients[0] if len(layer_gradients) == 1 else None
            category = meta.get(f"{NS}:category", "generic")
            item = {"id": oid, "name": obj["name"], "category": category,
                    "material": meta.get(f"{NS}:material"), "color": E.appearance_color(self, meta, oid),
                    "gradient": appearance if appearance and appearance["mode"] == "gradient" else None,
                    "layer_gradients": layer_gradients, "layer_colors": layer_colors,
                    "vertices": verts, "faces": mesh["faces"]}
            look = still.get(oid)
            if look and look["faces"] == len(mesh["faces"]):                       # the same faces as the still scene: keep how it is painted (layers, profile colours, parts, handles)
                item.update({k: v for k, v in look["look"].items()})
                item["layer_points"] = self._layer_points(category, meta, verts, mesh["faces"])
            objects.append(item)
        bounds = None
        if objects:
            lo = [min(v[i] for o in objects for v in o["vertices"]) for i in range(3)]
            hi = [max(v[i] for o in objects for v in o["vertices"]) for i in range(3)]
            bounds = [lo, hi]
        return {"unit": "m", "revision": self.revision, "objects": objects, "bounds": bounds, "time": evaluated.time}

    # -- animation: reading ------------------------------------------------------------------------------------------------
    def animation_settings(self) -> dict[str, Any]:
        """Playback settings kept with the project (SGEO's animation document has no frame rate or loop flag). ``duration`` is the length a
        new animation starts with; once an animation exists its own duration is the one in the SGEO scene."""
        s = self.manifest.get("animation") or {}
        spec = self.model.animation()
        return {"fps": int(s.get("fps", AA.DEFAULT_FPS)), "loop": bool(s.get("loop", False)),
                "duration": float(spec["duration"]) if spec else float(s.get("duration", 5.0))}

    def animation_data(self) -> dict[str, Any]:
        """The model's animation as stored in its SGEO scene (``animation``), the same tracks in the units the UI works in (``lanes``), the
        markers, the settings, and what the SLAI Animation Agent can do."""
        status = AB.BRIDGE.status()
        animation = self.model.animation()
        tracks = (animation or {}).get("tracks", [])
        names = {o: self.model.get(o)["name"] for o in {t["object_id"] for t in tracks} if E.alive(self, o)}
        lanes = []
        for t in tracks:
            ui = AA.ui_property(t["property"])
            lanes.append({"object_id": t["object_id"], "property": ui or t["property"], "editable": ui is not None,
                          "interpolation": AA.interpolation_name(t), "keys": [{"time": k["time"], "value": AA.ui_value(ui, k["value"]) if ui else k["value"]} for k in t["keyframes"]]})
        markers = [{"id": e["id"], "name": e["name"], "time": e["time"], "object_id": e.get("object_id")} for e in (animation or {}).get("events", [])]
        return {"agent": status, "animation": animation, "names": names, "lanes": lanes, "markers": markers, "settings": self.animation_settings(),
                "properties": list(AA.PROPERTIES), "interpolations": list(AA.INTERPOLATIONS), "presets": AA.PRESETS, "revision": self.revision}

    def animation_pose(self, oid: str, seconds: float) -> dict[str, Any]:
        """What the element looks like at ``seconds``: the animated part of the pose the Animation Agent evaluates, relative to the element as
        built, and which properties have a key exactly at that frame."""
        if not E.alive(self, oid):
            raise NotFound("That element does not exist")
        settings = self.animation_settings()
        spec = self.model.animation()
        duration = float(spec["duration"]) if spec else settings["duration"]
        t = AA.frame_time(seconds, settings["fps"], duration)
        pose: dict[str, Any] = {"translation": [0.0, 0.0, 0.0], "turn": 0.0, "scale": [1.0, 1.0, 1.0], "visibility": True}
        keyed: list[str] = []
        animated: list[str] = []
        if spec is not None:
            for track in spec["tracks"]:
                if track["object_id"] != oid:
                    continue
                ui = AA.ui_property(track["property"])
                if ui is None:
                    continue
                animated.append(ui)
                if any(abs(k["time"] - t) < 1e-9 for k in track["keyframes"]):
                    keyed.append(ui)
            if animated:
                state = AB.BRIDGE.evaluate(self.model, t).get_object_state(oid)
                decoded = AA.decode_pose(self.model.world_transform(oid), state["world_transform"])
                pose = {"translation": decoded["translation"], "scale": decoded["scale"], "visibility": bool(state["visible"]),
                        "turn": AA.unwrap_turn(decoded["turn"], spec, oid, t)}
        return {"id": oid, "name": self.model.get(oid)["name"], "time": t, "pose": pose, "keyed": keyed, "animated": animated, "revision": self.revision}

    def _animatable(self, oid: Any) -> str:
        oid = text(oid, "id", 80)
        if oid not in set(all_ids(self.model, has_geometry=True)):
            raise BadRequest("Only elements with geometry can be animated")
        return oid

    def _authoring_spec(self, create: bool) -> tuple[dict[str, Any], int]:
        """The animation as an editable copy, and the frame rate. ``create`` starts a new animation of the settings' length if there is none."""
        settings = self.animation_settings()
        spec = self.model.animation()
        if spec is None and not create:
            raise NotFound("The model has no animation yet")
        return AA.clean_spec(spec, settings["duration"]), settings["fps"]

    def forget_animation(self, going: set[str]) -> None:
        """Take the tracks and events of elements that are about to be deleted out of the animation (the model refuses an animation of something that is not there)."""
        spec = self.model.animation()
        if spec is not None and (any(t["object_id"] in going for t in spec["tracks"]) or any(e.get("object_id") in going for e in spec.get("events", []))):
            spec = AA.clean_spec(spec)
            spec["tracks"] = [t for t in spec["tracks"] if t["object_id"] not in going]
            if spec.get("events"):
                spec["events"] = [e for e in spec["events"] if e.get("object_id") not in going]
            self._commit_animation(spec)

    def _commit_animation(self, spec: dict[str, Any]) -> None:
        if not AB.BRIDGE.available:
            raise BadRequest("The SLAI Animation Agent is not available, so the animation cannot be edited", details={"reason": AB.BRIDGE.reason})
        AB.BRIDGE.request(self.model, "set_animation_v2", {"animation": spec})

    def analyze_beam(self, oid: str, payload: Mapping[str, Any]) -> dict[str, Any]:
        """Beam response from the SLAI STEM Agent for one beam and a load the person gives. Read-only."""
        return ST.analyze_beam(self, oid, payload)

    def project_properties(self) -> dict[str, Any]:
        """What the project is: identity, units, counts, the files it saves and their recorded hashes, and its backups. Read-only."""
        counts: dict[str, int] = {}
        for oid in all_ids(self.model):
            c = E.category(self, oid)
            counts[c] = counts.get(c, 0) + 1
        files = {}
        for rel, info in (self.manifest.get("files") or {}).items():
            size = None
            if self.root is not None:
                try:
                    size = (self.root / rel).stat().st_size
                except OSError:
                    size = None
            files[rel] = {"sha256": info.get("sha256"), "revision": info.get("revision"), "bytes": size}
        return {"id": self.manifest["id"], "name": self.name, "description": str(self.manifest.get("description", "")), "unit": self.manifest["unit"],
                "format": f"{self.manifest['format']} v{self.manifest['version']}", "created": self.manifest.get("created"), "modified": self.manifest.get("modified"),
                "path": str(self.root) if self.root else None, "revision": self.revision, "dirty": self.dirty,
                "counts": {"levels": len(self.manifest["levels"]), "views": len(self.manifest["views"]), "sheets": len(self.manifest["sheets"]), "elements": counts},
                "files": files, "backups": Project.list_backups(self.root), "backups_kept": self.backups_kept, "model_unit": "m"}

    def quantities(self, ids: Any = None, densities: Any = None) -> dict[str, Any]:
        """Volume, area, size, mass and centre of the given elements (every element when none are given). Read-only."""
        if ids is not None and (not isinstance(ids, list) or not all(isinstance(i, str) for i in ids)):
            raise BadRequest("ids must be a list of element ids")
        if densities is not None and not isinstance(densities, dict):
            raise BadRequest("densities must map a material name to kg/m³")
        return Q.take_off(self, ids or None, densities)

    def drainage(self, roof: Any = None) -> dict[str, Any]:
        """The rain each roof sends to its gutters and downpipes. Read-only."""
        if roof is not None and not isinstance(roof, str):
            raise BadRequest("roof must be an element id")
        return GU.drainage(self, roof or None)

    def trace_drainage(self, gutter: Any, offset: Any = 0.0) -> dict[str, Any]:
        """Where the rain that falls on a gutter, ``offset`` metres along it, goes: down the run to its low point and out of the downpipe there. Read-only."""
        if not isinstance(gutter, str):
            raise BadRequest("gutter must be an element id")
        if isinstance(offset, bool) or not isinstance(offset, (int, float)):
            raise BadRequest("offset must be a number of metres")
        if not E.alive(self, gutter) or E.category(self, gutter) != "gutter":
            raise NotFound(f"Gutter {gutter} does not exist")
        return GU.trace(self, gutter, float(offset))

    def foundation_report(self, oid: Any) -> dict[str, Any]:
        """Quantities, build-up, thermal resistance and indicative bars of one foundation. Read-only; nothing is checked structurally."""
        if not isinstance(oid, str):
            raise BadRequest("id must be an element id")
        if not E.alive(self, oid) or E.category(self, oid) != "foundation":
            raise NotFound(f"Foundation {oid} does not exist")
        return {"id": oid, **FD.quantities(self, oid)}

    def cutting_report(self, void: Any) -> dict[str, Any]:
        """What a void does to every element it meets (cut, not supported, or left alone by its policy), with the reasons. Read-only."""
        if not isinstance(void, str):
            raise BadRequest("void must be an element id")
        if not E.alive(self, void) or E.category(self, void) != "void":
            raise NotFound(f"Void {void} does not exist")
        v = next(x for x in FX.voids(self) if x["id"] == void)
        return {"void": void, "settings": {"enabled": v["enabled"], "policy": v["policy"], "targets": v["targets"], "host": v["host"],
                                              "excluded": v["excluded"], "excluded_categories": v["excluded_categories"]},
                "elements": CU.classify(self, void), "missing": CU.stale(self, v)}

    def preview_roof_end(self, params: Mapping[str, Any]) -> dict[str, Any]:
        """What ``model.set_roof_end`` would make for one eave: the cross-section, the numbers and the findings, without making it. Read-only."""
        return E.preview_roof_end(self, params)

    def connections(self, params: Mapping[str, Any]) -> dict[str, Any]:
        """The BIM connection check (``connections.diagnose``): rainwater, roof-edge and curtain-wall findings for ``ids`` (default: the whole model) and
        ``domains``, at the current revision, each with its evidence and, where there is one, a correction that can be proposed. Read-only."""
        from . import connections as CX
        return CX.DIAGNOSER.diagnose(self, self._id_list(params.get("ids")), params.get("domains"))

    def propose_connection_fix(self, params: Mapping[str, Any]) -> dict[str, Any]:
        """A reviewable assistant proposal from the corrections of the findings ``findings`` made at ``revision``. Nothing changes until it is approved."""
        from . import connections as CX
        raw = params.get("findings") or []
        if not isinstance(raw, (list, tuple)) or not raw or len(raw) > 100:
            raise BadRequest("Choose 1 to 100 findings to correct")
        return CX.DIAGNOSER.propose_fix(self, params.get("revision"), [text(f, "finding", 20) for f in raw], self._id_list(params.get("ids")), params.get("domains"))

    def layered_validation(self, params: Mapping[str, Any]) -> dict[str, Any]:
        """The layered validation (``validation_layers``): geometry (1), BIM / functional (2) and, only for the beams asked for with their own loads, an analytical
        baseline (3), each finding with its measurement, limit, basis and, where there is one, a correction that can be proposed. Read-only."""
        from . import validation_layers as VL
        layers = params.get("layers")
        if layers is not None and (not isinstance(layers, (list, tuple)) or not all(isinstance(l, int) and not isinstance(l, bool) for l in layers)):
            raise BadRequest("layers is a list of layer numbers: 1, 2, 3")
        physical = params.get("physical")
        if physical is not None and (not isinstance(physical, (list, tuple)) or len(physical) > 50 or not all(isinstance(p, Mapping) for p in physical)):
            raise BadRequest("physical is a list of up to 50 beam analyses, each with its id, load and support")
        limits = params.get("limits")
        if limits is not None and not isinstance(limits, Mapping):
            raise BadRequest("limits is an object")
        return VL.PIPELINE.validate(self, ids=self._id_list(params.get("ids")), limits=limits, layers=layers, physical=physical)

    def propose_validation_fix(self, params: Mapping[str, Any]) -> dict[str, Any]:
        """A reviewable assistant proposal from the corrections of the validation findings ``findings`` made at ``revision``. Nothing changes until it is approved."""
        from . import validation_layers as VL
        raw = params.get("findings") or []
        if not isinstance(raw, (list, tuple)) or not raw or len(raw) > 100:
            raise BadRequest("Choose 1 to 100 findings to correct")
        return VL.PIPELINE.propose_fix(self, params.get("revision"), [text(f, "finding", 60) for f in raw], ids=self._id_list(params.get("ids")),
                                       limits=params.get("limits"), layers=params.get("layers"), physical=params.get("physical"))

    @staticmethod
    def _id_list(raw: Any) -> list[str] | None:
        if raw in (None, "", []):
            return None
        if not isinstance(raw, (list, tuple)) or len(raw) > 500:
            raise BadRequest("ids is a list of at most 500 element ids")
        return [text(i, "id", 80) for i in raw]

    def pick_part(self, params: Mapping[str, Any]) -> dict[str, Any]:
        """The component of the assembly ``id`` (a curtain wall) at ``point`` [x, y] in drawing units, at absolute height ``z`` in metres (default: the plan
        cut, a metre above the element's base). For double-click editing from a plan, where there is no picked face. Read-only."""
        oid = text(params.get("id"), "id", 80)
        if not E.alive(self, oid):
            raise NotFound(f"Element {oid} does not exist")
        if E.category(self, oid) != "curtainwall":
            raise BadRequest("Only a curtain wall's parts are picked from a plan")
        q = params.get("point")
        if not isinstance(q, (list, tuple)) or len(q) != 2:
            raise BadRequest("A pick needs a point [x, y]")
        to_m = MM_PER[self.manifest["unit"]] / 1000.0
        meta = E.meta_of(self, oid)
        z = params.get("z")
        zz = float(number(z, "z", -1e6, 1e6)) if z is not None else CW.base_z(self, meta) + min(1.0, float(E.m(meta, "height", 3.0)) / 2)
        return CW.pick(self, oid, [float(number(q[0], "x", -1e12, 1e12)) * to_m, float(number(q[1], "y", -1e12, 1e12)) * to_m], zz)

    def preview_curtainwall(self, params: Mapping[str, Any]) -> dict[str, Any]:
        """What ``model.add_curtainwall`` would make for the same parameters: member positions, bays and panel count. Read-only."""
        return CW.preview(self, params, MM_PER[self.manifest["unit"]] / 1000.0)

    @staticmethod
    def curtainwall_profiles() -> dict[str, Any]:
        """The Stabalux profile library with the catalogue page every size was read from. Read-only."""
        return CW.library_listing()

    def preview_gutters(self, params: Mapping[str, Any]) -> dict[str, Any]:
        """What ``model.add_gutters`` would make for the same parameters, as plan outlines, without making it. Read-only."""
        return GU.preview_gutters(self, params, MM_PER[self.manifest["unit"]] / 1000.0)

    def properties(self, ref: Mapping[str, Any], relations: bool = False) -> dict[str, Any]:
        """The Properties panel for a selection: ``{"model": id}``, ``{"drawing": view_id, "entity": id}`` or ``{"sheet": id}``. ``relations``
        adds the links from a model element to what it is connected to (the panel asks for them; the assistant and the calculator do not)."""
        if "model" in ref and ref.get("part"):                                  # one component of an assembly (a downpipe fitting, a curtain-wall panel)
            return E.part_properties(self, str(ref["model"]), str(ref["part"]))
        if "model" in ref:
            props = E.properties(self, str(ref["model"]), relations)
            accessory = E.m(E.meta_of(self, str(ref["model"])), "accessory_kind")
            if accessory:                                                       # what kind of roof accessory it is, for its context menu
                props["accessory"] = accessory
            if props.get("category") == "downpipe":                              # its components in order, for the component editor
                props["assembly"] = [{"id": str(c["id"]), "kind": str(c["kind"]), "label": GU.COMPONENT_KINDS[str(c["kind"])]}
                                     for c in GU.components_of(E.meta_of(self, str(ref["model"])))]
            modifiers = [m for m in self.model.modifiers()
                         if m["target"]["item_id"] == str(ref["model"])]
            if modifiers:
                rows = []
                for item in modifiers:
                    mid = item["id"]
                    name = item["kind"].split(".", 1)[-1].title()
                    rows.append({"label": name + " · " + mid[:8],
                                 "type": "readonly", "value": "Non-destructive SGEO modifier"})
                    for field, value in item["parameters"].items():
                        if isinstance(value, (int, float)) and not isinstance(value, bool):
                            rows.append({"key": f"modifier:{mid}:{field}",
                                         "label": f"{name} · {field.replace('_', ' ').title()}",
                                         "type": "number", "value": (
                                             round(math.degrees(value), 6) if field == "angle" else value),
                                         "unit": "°" if field == "angle" else
                                                 ("m" if field in ("amount", "depth", "start", "end", "max_edge") else "")})
                        elif isinstance(value, str):
                            choices = {"side": ("positive", "negative"),
                                       "axis": ("x", "y", "z"),
                                       "operation": ("union", "subtract", "intersect")}.get(field)
                            if choices:
                                rows.append({"key": f"modifier:{mid}:{field}",
                                             "label": f"{name} · {field.title()}",
                                             "type": "choice", "value": value,
                                             "choices": [{"value": v, "label": v.title()} for v in choices]})
                        elif isinstance(value, list):
                            for n, part in enumerate(value):
                                rows.append({"key": f"modifier:{mid}:{field}:{n}",
                                             "label": f"{name} · {field.title()} {n + 1}",
                                             "type": "number", "value": part})
                props.setdefault("groups", []).append({"title": "Native modifiers", "rows": rows})
            return props
        if "level" in ref:
            return _level_properties(self, str(ref["level"]))
        if "entity" in ref:
            return _entity_properties(self, str(ref.get("drawing")), str(ref["entity"]))
        if "sheet" in ref:
            return _sheet_properties(self, str(ref["sheet"]))
        if "view" in ref:
            return _view_properties(self, str(ref["view"]))
        raise BadRequest("Select a model element, a drawing entity, a sheet or a view")

    def layer_preview(self, oid: str, layer: str, mode: str, opening_ids: Any = ()) -> dict[str, Any]:
        """What a layer would be cut by if its openings were set to ``mode`` (and these ids): nothing is changed. Read-only."""
        if not E.alive(self, oid):
            raise NotFound(f"Element {oid} does not exist")
        return LY.preview(self, oid, layer, mode, [str(i) for i in (opening_ids or ())])

    def sheet_data(self, sheet_id: str) -> dict[str, Any]:
        """Everything needed to draw a sheet: its paper, title block fields and each viewport with the drawing it shows."""
        sheet = SH.find(self, sheet_id)
        width, height = paper_size(sheet["paper"])
        viewports = []
        f = 1000.0 / MM_PER[self.manifest["unit"]]
        for vp in sheet.get("viewports", []):
            kind = SV.kind_of(vp)
            # A deleted/missing view remains a model-check finding, not a reason
            # the rest of the sheet becomes impossible to display or export.
            if kind == "snapshot" and vp["id"] not in self.snapshots:
                continue
            if kind == "report" and not any(r["id"] == vp["report_id"] for r in self.manifest["reports"]):
                continue
            if kind not in ("snapshot", "report") and not any(v["id"] == vp.get("view_id") for v in self.manifest["views"]):
                continue
            placement = self._placement(vp)
            if kind == "snapshot":
                if vp["id"] in self.snapshots:
                    w, h = SV.snapshot_size(vp)
                    viewports.append({**vp, **placement, "image": SV.snapshot_data(self, vp), "paper_width": w, "paper_height": h, "view": {"name": vp.get("title") or "3D snapshot"}})
                continue
            if kind == "report":
                if any(r["id"] == vp["report_id"] for r in self.manifest["reports"]):
                    viewports.append({**vp, **placement, "report": SV.report_box(self, vp), "view": {"name": vp.get("title") or "Report"}})
                continue
            view = next((v for v in self.manifest["views"] if v["id"] == vp["view_id"]), None)
            if view is not None and kind == "model":
                viewports.append({**vp, **placement, "view": view, "mm_per_unit": MM_PER[self.manifest["unit"]], "unit": self.manifest["unit"], "layers": [], "entities": [], "model": [],
                                  "projection": None, "section_marks": [], "solid": SV.model_view(self, vp["azimuth"], vp["elevation"], f)})
                continue
            if view is not None and view["kind"] == "schedule":
                viewports.append({**vp, **placement, "view": view, "schedule": D.view_schedule(self, view)})
                continue
            if vp["view_id"] not in self.drawings or view is None:
                continue                                              # reported by check(); there is nothing to draw
            data = self.drawing_data(vp["view_id"])
            viewports.append({**vp, **placement, "view": data["view"], "unit": data["unit"], "mm_per_unit": MM_PER[data["unit"]], "layers": data["layers"], "entities": data["entities"],
                              "model": data["model"], "projection": data["projection"], "section_marks": data["section_marks"]})
        element = SV.name_element(sheet)
        name_box = SV.name_rect(sheet, width, height)
        return {"id": sheet["id"], "number": sheet["number"], "name": sheet["name"], "paper": sheet["paper"], "scale": sheet["scale"], "revision": sheet["revision"],
                "width": width, "height": height, "project": self.name, "viewports": viewports, "revision_number": self.revision,
                "title_block": SH.title_block(self, sheet), "notes": sheet["notes"], "revisions": sheet["revisions"], "status": SH.status(self, sheet),
                "name_element": {**element, "anchor": [SV.FRAME + SV.INSET + element["dx"], height - SV.FRAME - SV.INSET + element["dy"]], "rect_mm": list(name_box) if name_box else None},
                "reserved_mm": [{"name": n, "rect": list(r)} for n, r in SL.reserved_regions(self, sheet, width, height)],
                "frame_mm": [SV.FRAME, SV.FRAME, width - SV.FRAME, height - SV.FRAME], "area_mm": list(SV.usable(sheet, width, height)),
                "problems": SL.problems(self, sheet), "sets": self.sheet_sets(), "guides": list(sheet.get("guides", []))}

    def _placement(self, vp: dict[str, Any]) -> dict[str, Any]:
        """Where a viewport is on the paper as the sheet view needs it: what it occupies (annotations, title and rotation included), the drawing alone, the title's place."""
        m = SV.measure(self, vp)
        return {"bounds_mm": list(SV.rect_of(self, vp)), "content_mm": list(SV.content_rect(self, vp)), "local_extent_mm": list(m.extent), "local_content_mm": list(m.content),
                "title_mm": m.title, "rot": SV.rotation_of(vp), "annotations": list(m.reasons)}

    def sheet_sets(self) -> list[dict[str, Any]]:
        """The named sets of sheets kept for printing and export (the project's own list; the sheets that were deleted are not in it)."""
        ids = {s["id"] for s in self.manifest["sheets"]}
        return [{"id": g["id"], "name": g["name"], "sheets": [i for i in g["sheets"] if i in ids]} for g in self.manifest.get("sheet_sets", [])]

    def sync_status(self) -> dict[str, Any]:
        """How the documentation stands against the model: each sheet's state since its last issue, and the tags that lost their element."""
        sheets = []
        for sheet in self.manifest["sheets"]:
            st = SH.status(self, SH.find(self, sheet["id"]))
            sheets.append({"id": sheet["id"], "number": sheet["number"], "name": sheet["name"], "state": st["state"], "revision": st["revision"], "changed": st["changed"]})
        tags = AN.all_tags(self)
        return {"model_revision": self.revision, "sheets": sheets, "tags": len(tags), "detached_tags": [t for t in tags if t["detached"]],
                "stale_sheets": [s["number"] for s in sheets if s["state"] == "changed"]}

    def check(self) -> dict[str, Any]:
        """Deterministic consistency checks over real project data: references, hosting, parameters, associations, geometry candidates and
        documentation. Nothing here is a structural verification; regulation screening appears only when the project turned it on, as warnings that cite their source."""
        issues: list[dict[str, str]] = []
        level_ids = {l["id"] for l in self.manifest["levels"]}
        view_ids = {v["id"] for v in self.manifest["views"]}
        issues.extend(E.check(self))
        issues.extend(E.issue("error", i["element"], i["message"], "associations") for i in RS.validate(self))      # links and groups
        issues.extend(CK.coordination(self))
        issues.extend(BD.issues(self))
        issues.extend(RQ.issues(self))
        from .regulations import engine as REG
        issues.extend(REG.issues(self))                                  # regulation screening, only when the project turned it on (see regulations/)
        for view in self.manifest["views"]:
            if view["kind"] not in NO_DRAWING and view["id"] not in self.drawings:
                issues.append(E.issue("error", view["id"], f"View '{view['name']}' has lost its drawing", "references"))
            if view.get("level_id") and view["level_id"] not in level_ids:
                issues.append(E.issue("error", view["id"], f"View '{view['name']}' refers to a missing level", "references"))
        for sheet in self.manifest["sheets"]:
            for vp in sheet.get("viewports", []):
                kind = SV.kind_of(vp)
                if kind == "snapshot":
                    if vp["id"] not in self.snapshots:
                        issues.append(E.issue("error", sheet["id"], f"Sheet {sheet['number']} has a 3D snapshot whose picture is missing", "references"))
                elif kind == "report":
                    if not any(r["id"] == vp["report_id"] for r in self.manifest["reports"]):
                        issues.append(E.issue("error", sheet["id"], f"Sheet {sheet['number']} places a report that no longer exists", "references"))
                elif vp.get("view_id") not in view_ids:
                    issues.append(E.issue("error", sheet["id"], f"Sheet {sheet['number']} places a view that no longer exists", "references"))
        issues.extend(SH.issues_of(self))
        for label, doc in [("Model", self.model)] + [(v["name"], self.drawings[v["id"]]) for v in self.manifest["views"] if v["id"] in self.drawings]:       # a deleted view's drawing is only kept for undo
            report = doc.validate()
            for item in getattr(report, "errors", []) or []:
                issues.append(E.issue("error", label, f"{label}: {getattr(item, 'message', item)}", "documentation"))
        return {"revision": self.revision, "issues": issues, "ok": not any(i["severity"] == "error" for i in issues),
                "counts": {sev: sum(1 for i in issues if i["severity"] == sev) for sev in ("error", "warning", "info")},
                "scope": "Reference, hosting, parameter, association and document-validity checks, plus clashes between solids (bounding-box candidates where they cannot be measured); this is not an engineering or code-compliance check.",
                "limitations": CK.LIMITATIONS}


def hatch_strokes(geometry: Mapping[str, Any]) -> list[list[list[float]]]:
    """The straight strokes of a lines/cross hatch, clipped to its outline, as [[x1, y1], [x2, y2]] pairs. A solid hatch has none.
    The clipping is the SDRW library's own (the one its SVG export uses), so every outline kind it supports is hatched and nothing is duplicated here."""
    try:
        return [[list(a), list(b)] for a, b in hatch_lines(geometry)]
    except ResourceLimitError as exc:
        raise BadRequest("That spacing would draw too many hatch lines for this outline; use a larger spacing") from exc


all_ids = E.all_ids


def _clone(value: Any) -> Any:
    import copy
    return copy.deepcopy(value)


# ------------------------------------------------------------------------------------------------------------ wall regeneration
regenerate_wall = E.regenerate_wall


def _entity_properties(project: Project, view_id: str, eid: str) -> dict[str, Any]:
    doc = project.drawing(view_id)
    try:
        e = doc.get(eid)
        m = doc.measure(eid)
    except SpatialFormatError as exc:
        raise NotFound(f"Entity {eid} does not exist in this drawing") from exc
    unit, g = doc.unit, e["geometry"]
    rows: list[dict[str, Any]] = []
    if e["kind"] == "line":
        (sx, sy), (ex, ey) = g["start"], g["end"]
        rows = [{"label": "Start Point", "type": "readonly", "value": f"X: {sx:,.0f} {unit}  Y: {sy:,.0f} {unit}"},
                {"label": "End Point", "type": "readonly", "value": f"X: {ex:,.0f} {unit}  Y: {ey:,.0f} {unit}"},
                {"label": "Length", "type": "readonly", "value": f"{m['length']:,.1f} {unit}"},
                {"label": "Angle", "type": "readonly", "value": f"{math.degrees(math.atan2(ey - sy, ex - sx)):.2f}°"}]
    elif e["kind"] == "circle":
        rows = [{"label": "Center", "type": "readonly", "value": f"X: {g['center'][0]:,.0f} {unit}  Y: {g['center'][1]:,.0f} {unit}"},
                {"label": "Radius", "type": "readonly", "value": f"{g['radius']:,.1f} {unit}"},
                {"label": "Area", "type": "readonly", "value": f"{m['area']:,.0f} {unit}²"}]
    else:
        if m.get("length") is not None:
            rows.append({"label": "Length", "type": "readonly", "value": f"{m['length']:,.1f} {unit}"})
        if m.get("area") is not None:
            rows.append({"label": "Area", "type": "readonly", "value": f"{m['area']:,.0f} {unit}²"})
    layers = [{"value": l["name"], "label": l["name"]} for l in doc.layers()]
    groups: list[dict[str, Any]] = [{"title": "Geometry", "rows": rows}]
    if e["kind"] == "dimension":
        tied = DL.property_group(project, view_id, eid)
        if tied:
            groups.insert(0, tied)
    tagged = (e.get("metadata") or {}).get(AN.KEY_OF)
    if tagged:                                                  # a tag is its element's data on the drawing: follow it back, or change what it shows
        alive = E.alive(project, tagged)
        md = e["metadata"]
        groups.append({"title": "Tag", "rows": [
            {"label": "Tags", "type": "link", "value": project.model.get(tagged)["name"] or tagged, "target": {"select": {"model": tagged}}} if alive
            else {"label": "Tags", "type": "readonly", "value": "(deleted)"},
            {"key": "tag_field", "label": "Shows", "type": "choice", "value": md.get(AN.KEY_FIELD), "choices": [{"value": k, "label": v} for k, v in AN.FIELDS.items()]} if alive
            else {"label": "Status", "type": "readonly", "value": "The element was deleted; the tag keeps its last text"}]})
    return {"ref": {"drawing": view_id, "entity": eid}, "title": "Tag" if tagged else e["kind"].title(), "category": "tag" if tagged else e["kind"], "kind": "entity",
            "top": [{"key": "layer", "label": "Layer", "type": "choice", "value": e["layer"], "choices": layers}],
            "groups": groups}


VIEW_OPTIONS = {"opening_direction": "show_opening_direction", "material_hatching": "show_material_hatching", "snap_context": "snap_to_context"}


def _editable_view(project: Project, vid: Any) -> dict[str, Any]:
    view = project.view(text(vid, "id", 80))
    if view["kind"] == "3d" and sum(1 for v in project.manifest["views"] if v["kind"] == "3d") > 1:
        return view                                                   # an extra 3D view can be renamed and deleted; the project always keeps one
    if view["kind"] not in ("section", "elevation", "schedule"):
        raise BadRequest(f"'{view['name']}' is a {view['kind']} view; it is made from the levels and cannot be edited or deleted here")
    return view


def _unique_view_name(project: Project, name: str, ignore: str | None = None) -> None:
    if any(v["name"].lower() == name.lower() and v["id"] != ignore for v in project.manifest["views"]):
        raise Conflict(f"A view named '{name}' already exists", hint="Choose another name")


def _next_section_name(project: Project) -> str:
    taken = {v["name"] for v in project.manifest["views"]}
    for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
        if f"Section {letter}-{letter}" not in taken:
            return f"Section {letter}-{letter}"
    n = 1
    while f"Section {n}" in taken:
        n += 1
    return f"Section {n}"


def _view_properties(project: Project, vid: str) -> dict[str, Any]:
    view = project.view(vid)
    kind = view["kind"]
    label = {"section": "Section", "elevation": "Elevation", "schedule": "Schedule", "plan": "Floor Plan", "3d": "3D View"}[kind]
    top: list[dict[str, Any]] = [{"label": "Type", "type": "readonly", "value": label}]
    top.append({"key": "name", "label": "Name", "type": "text", "value": view["name"]} if kind in ("section", "elevation", "schedule")
               else {"label": "Name", "type": "readonly", "value": view["name"]})
    groups: list[dict[str, Any]] = []
    if kind == "plan":
        reference = view.get("cut_reference_level") or view["level_id"]
        offset = float(view.get("cut_offset", 1.5))
        groups.append({"title": "Plan cut plane", "rows": [
            {"key": "cut_reference", "label": "Height reference", "type": "choice", "value": reference,
             "choices": [{"value": level["id"], "label": level["name"]} for level in project.manifest["levels"]]},
            {"key": "cut_offset", "label": "Offset", "type": "number", "unit": "mm", "value": offset * 1000},
            {"label": "Absolute cut height", "type": "readonly", "value": f"{(project.level(reference)['elevation'] + offset) * 1000:g} mm"}]})
        level_z = project.level(view["level_id"])["elevation"]
        rng = VR.from_view(view, level_z=level_z, reference_z=project.level(reference)["elevation"])
        absolute = lambda label, z: {"label": label, "type": "readonly", "value": f"{z * 1000:,.0f} mm"}          # noqa: E731
        groups.append({"title": "View range", "rows": [
            {"key": "range_top", "label": "Top (above cut plane)", "type": "number", "unit": "mm", "value": float(view.get("range_top", 1.5)) * 1000},
            {"key": "range_bottom", "label": "Bottom (from plan level)", "type": "number", "unit": "mm", "value": float(view.get("range_bottom", -0.2)) * 1000},
            {"key": "range_depth_enabled", "label": "View depth", "type": "choice", "value": "on" if rng.depth_enabled else "off",
             "choices": [{"value": "on", "label": "On (look down to the view depth)"}, {"value": "off", "label": "Off (look no deeper than the bottom)"}]},
            {"key": "range_depth", "label": "View depth value (from plan level)" if rng.depth_enabled else "View depth value (kept, not used while off)", "type": "number", "unit": "mm",
             "value": float(view.get("range_depth", -1.0)) * 1000},
            absolute("Top, absolute", rng.top_z), absolute("Bottom, absolute", rng.bottom_z),
            absolute("Lowest elevation shown" if not rng.depth_enabled else "View depth, absolute", rng.depth_z),
            {"label": "Rule", "type": "readonly", "value": "view depth ≤ bottom ≤ cut plane ≤ top" if rng.depth_enabled else "bottom ≤ cut plane ≤ top (view depth is off)"}]})
        groups.append({"title": "Lower levels", "rows": [
            {"key": "snap_context", "label": "Snap to lower-level geometry", "type": "choice", "value": "shown" if view.get("snap_to_context", False) else "hidden",
             "choices": [{"value": "shown", "label": "On (read-only reference)"}, {"value": "hidden", "label": "Off"}]},
            {"label": "Note", "type": "readonly", "value": "Geometry of other levels inside the view depth is drawn in halftone and cannot be selected or edited from this plan."}]})
    if kind == "section":
        fr = D.frame_of(view)
        here, there = D.compass(fr.fx, fr.fy), D.compass(-fr.fx, -fr.fy)
        mm = lambda v: f"{v * 1000:,.0f} mm"                                                  # noqa: E731
        groups.append({"title": "Cut line", "rows": [
            {"key": "looking", "label": "Looking", "type": "choice", "value": "current",
             "choices": [{"value": "current", "label": f"Toward {here}"}, {"value": "flip", "label": f"Toward {there}"}]},
            {"key": "depth", "label": "Depth beyond cut", "type": "number", "unit": "m", "value": float(view.get("depth", D.SECTION_DEPTH))},
            {"key": "angle", "label": "Section angle", "type": "number", "unit": "°",
             "value": round(math.degrees(math.atan2(view["b"][1] - view["a"][1],
                                                     view["b"][0] - view["a"][0])), 6)},
            {"label": "Start", "type": "readonly", "value": f"X: {mm(view['a'][0])}  Y: {mm(view['a'][1])}"},
            {"label": "End", "type": "readonly", "value": f"X: {mm(view['b'][0])}  Y: {mm(view['b'][1])}"},
            {"label": "Length", "type": "readonly", "value": f"{fr.span:.3f} m"}]})
    elif kind == "elevation":
        groups.append({"title": "View", "rows": [{"label": "Looking", "type": "readonly", "value": f"toward {D.compass(*D.SIDES[view['side']])}, from the {view['side']}"}]})
    elif kind == "schedule":
        groups.append({"title": "Schedule", "rows": [{"label": "Lists", "type": "readonly", "value": ("instances of one family" if view["category"] == "family" else view["category"] + "s")},
                                                      {"label": "Rows", "type": "readonly", "value": str(D.view_schedule(project, view)["count"])}]})
        if view["category"] != "family" and not D.SCHEDULES[view["category"]].get("summary"):
            groups.append({"title": "Custom property columns and filters", "rows": [
                {"key": "custom_columns", "label": "Column names (comma-separated)", "type": "text", "value": ", ".join(view.get("custom_columns") or [])},
                {"key": "custom_filters", "label": 'Filters JSON (name, op, value)', "type": "multiline", "value": json.dumps(view.get("custom_filters") or [])}]})
    if kind in ("plan", "section", "elevation"):
        shown = [{"value": "shown", "label": "Shown"}, {"value": "hidden", "label": "Hidden"}]
        groups.append({"title": "Annotation", "rows": [
            {"key": "opening_direction", "label": "Opening indications", "type": "choice", "value": "shown" if view.get("show_opening_direction", True) else "hidden", "choices": shown},
            {"key": "material_hatching", "label": "Material hatching", "type": "choice", "value": "shown" if view.get("show_material_hatching", True) else "hidden", "choices": shown}]})
        patterns = [{"value": pid, "label": spec["label"]} for pid, spec in D.HATCH_PATTERNS.items()]
        groups.append({"title": "Cut hatching (all views)", "rows": [
            {"key": f"hatch:{material}", "label": material, "type": "choice", "value": (D.hatch_pattern(project, material) or {}).get("pattern", "none"), "choices": patterns}
            for material in D.DEFAULT_HATCH] + [{"label": "Note", "type": "readonly", "value": D.HATCH_NOTE}]})
    return {"ref": {"view": vid}, "title": view["name"], "category": kind, "kind": "view", "top": top, "groups": groups}


def _level_properties(project: Project, level_id: str) -> dict[str, Any]:
    """Expose existing level constraints as editable, derived Properties rows."""
    level = project.level(level_id)
    height = DT.height_to_next(project, level_id)
    rows = [{"key": "elevation", "label": "Absolute elevation", "type": "number",
             "unit": "m", "value": level["elevation"]}]
    if height is not None:
        rows.append({"key": "height", "label": "Height to next level", "type": "number",
                     "unit": "m", "value": round(height, 6)})
    else:
        rows.append({"label": "Height to next level", "type": "readonly", "value": "Topmost level"})
    return {"ref": {"level": level_id}, "kind": "level", "category": "level",
            "title": level["name"], "top": [
            {"key": "name", "label": "Name", "type": "text", "value": level["name"]},
            {"key": "description", "label": "Description", "type": "multiline", "value": level.get("description", "")}],
            "groups": [{"title": "Level constraints", "rows": rows}]}


def _sheet_properties(project: Project, sid: str) -> dict[str, Any]:
    sheet = SH.find(project, sid)
    state = SH.status(project, sheet)
    tb = sheet["titleblock"]
    text_row = lambda key, label, value: {"key": key, "label": label, "type": "text", "value": value}          # noqa: E731
    revision = ({"label": "Revision", "type": "readonly", "value": f"{sheet['revision']} (issued {sheet['revisions'][-1]['date']})"} if sheet["revisions"]
                else text_row("revision", "Revision", sheet["revision"]))
    status_text = {"not issued": "Not issued yet", "current": f"Unchanged since revision {state['revision']}",
                   "changed": f"Changed since revision {state['revision']}: " + ", ".join(state["changed"])}[state["state"]]
    return {"ref": {"sheet": sid}, "title": f"Sheet {sheet['number']}", "category": "sheet", "kind": "sheet",
            "top": [text_row("number", "Sheet Number", sheet["number"]), text_row("name", "Sheet Name", sheet["name"]),
                    {"key": "paper", "label": "Paper Size", "type": "choice", "value": sheet["paper"], "choices": [{"value": p, "label": p} for p in PAPERS]
                     + ([{"value": sheet["paper"], "label": sheet["paper"]}] if sheet["paper"].startswith("Custom ") else [])
                     + [{"value": "custom", "label": "Custom dimensions…"}]},
                    {"key": "scale", "label": "Scale", "type": "choice", "value": sheet["scale"], "choices": [{"value": s, "label": s} for s in SCALES]},
                    revision],
            "groups": [
                {"title": "Title block", "rows": [
                    {"label": "Project", "type": "readonly", "value": project.name},
                    {"label": "Client", "type": "readonly", "value": str(project.manifest.get("client", "")) or "(set in Project properties)"},
                    text_row("drawn_by", "Drawn by", tb["drawn_by"]), text_row("checked_by", "Checked by", tb["checked_by"]), text_row("date", "Date (YYYY-MM-DD)", tb["date"]),
                    {"key": "status", "label": "Status", "type": "choice", "value": tb["status"], "choices": [{"value": s, "label": s} for s in SH.STATUSES]}]},
                {"title": "Revisions", "rows": [{"label": r["rev"], "type": "readonly", "value": f"{r['date']}  {r['description']}" + (f"  ({r['by']})" if r["by"] else "")}
                                                  for r in reversed(sheet["revisions"])] or [{"label": "Issued", "type": "readonly", "value": "none yet"}],
                 "action": {"label": "Issue revision…", "dialog": "issue"}},
                {"title": "Status", "rows": [{"label": "Compared with the last issue", "type": "readonly", "value": status_text}]},
                {"title": f"Viewports ({len(sheet.get('viewports', []))})", "rows": [
                    row for v in sheet.get("viewports", []) for row in _viewport_rows(project, v)],
                 **({"action": {"label": "Arrange viewports", "dialog": "arrange"}} if sheet.get("viewports") else {})},
                _name_element_group(sheet),
                {"title": f"Notes ({len(sheet['notes'])})", "rows": [{"key": f"note:{n['id']}", "label": f"({n['x']:g}, {n['y']:g})", "type": "text", "value": n["text"], "removable": True}
                                                                    for n in sheet["notes"]], "add": "note"}]}


PAPERS = tuple(f"A{i} {orientation}" for i in range(5) for orientation in ("Landscape", "Portrait"))
SCALES = ("1:1", "1:2", "1:5", "1:10", "1:20", "1:50", "1:100", "1:200", "1:500")
PAPER_MM = {"A0": (841.0, 1189.0), "A1": (594.0, 841.0), "A2": (420.0, 594.0), "A3": (297.0, 420.0), "A4": (210.0, 297.0)}


def paper_size(paper: str) -> tuple[float, float]:
    """Width and height in mm of a paper name such as 'A1 Landscape'."""
    custom = re.fullmatch(r"Custom ([0-9]+(?:\.[0-9]+)?)x([0-9]+(?:\.[0-9]+)?) mm", paper)
    if custom:
        return float(custom.group(1)), float(custom.group(2))
    size, _, orientation = paper.partition(" ")
    if size not in PAPER_MM or orientation not in ("Portrait", "Landscape"):
        raise BadRequest("Unknown sheet format", hint="Select an A0–A4 paper size or enter valid custom dimensions")
    short, long_ = sorted(PAPER_MM[size])
    return (long_, short) if orientation == "Landscape" else (short, long_)


# --------------------------------------------------------------------------------------------------------------------- commands
def command(target: Callable[[Project, dict[str, Any]], tuple[str, str]]) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    def wrap(fn: Callable[..., Any]) -> Callable[..., Any]:
        fn.target = target                     # type: ignore[attr-defined]
        return fn
    return wrap


def _drawing_target(label: str) -> Callable[[Project, dict[str, Any]], tuple[str, str]]:
    def target(project: Project, p: dict[str, Any]) -> tuple[str, str]:
        view = text(p.get("drawing"), "drawing", 80)
        project.drawing(view)
        return f"drawing:{view}", label
    return target


def _model_target(label: str) -> Callable[[Project, dict[str, Any]], tuple[str, str]]:
    return lambda project, p: ("model", label)


def _layer_opts(doc: SDRWDocument, p: Mapping[str, Any]) -> dict[str, Any]:
    layer = p.get("layer")
    if layer is None:
        return {}
    layer = text(layer, "layer", 64)
    return {"layer": layer, "create_layer": layer not in {l["name"] for l in doc.layers()}}


class _Commands:
    """Every way the project can change. Names use ``__`` for ``.`` (``draw__line`` is the command ``draw.line``)."""

    # -- 2D ----------------------------------------------------------------------------------------------------------------
    @staticmethod
    @command(_drawing_target("Draw line"))
    def draw__line(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        doc = project.drawing(p["drawing"])
        a, b = _point(p.get("start"), "start"), _point(p.get("end"), "end")
        if a == b:
            raise BadRequest("A line needs two different points")
        return {"id": doc.add_line(a, b, **_layer_opts(doc, p))}

    @staticmethod
    @command(_drawing_target("Draw polyline"))
    def draw__polyline(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        doc = project.drawing(p["drawing"])
        pts = p.get("points")
        if not isinstance(pts, list) or not 2 <= len(pts) <= MAX_POINTS:
            raise BadRequest(f"A polyline needs 2 to {MAX_POINTS} points")
        points = [_point(q, "point") for q in pts]
        closed = bool(p.get("closed", False))
        # A polyline drawn back to its own first point *is* closed: store it as a closed polyline, not as an open one that
        # repeats its start (which every closed-shape command - hatch, extrude, opening profile - would refuse).
        if not closed and len(points) >= 4 and math.dist(points[0], points[-1]) < 1e-9:
            points, closed = points[:-1], True
        return {"id": doc.add_polyline(points, closed=closed, **_layer_opts(doc, p))}

    @staticmethod
    @command(_drawing_target("Draw rectangle"))
    def draw__rectangle(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        doc = project.drawing(p["drawing"])
        w, h = _finite(p.get("width"), "width"), _finite(p.get("height"), "height")
        if w == 0 or h == 0:
            raise BadRequest("A rectangle needs a non-zero width and height")
        return {"id": doc.add_rectangle(_point(p.get("corner"), "corner"), w, h, **_layer_opts(doc, p))}

    @staticmethod
    @command(_drawing_target("Draw circle"))
    def draw__circle(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        doc = project.drawing(p["drawing"])
        r = _finite(p.get("radius"), "radius")
        if r <= 0:
            raise BadRequest("A circle needs a positive radius")
        return {"id": doc.add_circle(_point(p.get("center"), "center"), r, **_layer_opts(doc, p))}

    @staticmethod
    @command(_drawing_target("Add dimension"))
    def draw__dimension(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        doc = project.drawing(p["drawing"])
        a, b, at = _point(p.get("p1"), "p1"), _point(p.get("p2"), "p2"), _point(p.get("dimline_point"), "dimline_point")
        if a == b:
            raise BadRequest("A dimension needs two different points")
        orientation = p.get("orientation", "aligned")
        if orientation not in ("aligned", "horizontal", "vertical"):
            raise BadRequest("A dimension is 'aligned', 'horizontal' or 'vertical'")
        if orientation == "aligned":
            eid = doc.add_dimension_aligned(a, b, at, **_layer_opts(doc, p))
        else:
            if abs((b[0] - a[0]) if orientation == "horizontal" else (b[1] - a[1])) < 1e-9:
                raise BadRequest(f"These two points are at the same place {'across' if orientation == 'horizontal' else 'up and down'}: there is nothing to measure that way",
                                 hint="Choose 'aligned' or the other direction")
            eid = doc.add_dimension_linear(a, b, at, angle=0.0 if orientation == "horizontal" else math.pi / 2, **_layer_opts(doc, p))
        picks = p.get("picks") or []
        if not isinstance(picks, list) or len(picks) > 2:
            raise BadRequest("picks is a list of up to two choices (a candidate's index, or -1 for an independent point)")
        DL.place(project, p["drawing"], eid, picks)                     # what the person chose to attach each point to (cycling, or independent)
        DL.bind(project)                                                # a point placed on a wall face is linked to that face
        if p.get("mode") not in (None, "editable"):
            DL.set_flags(project, p["drawing"], eid, mode=p.get("mode"))
        return {"id": eid}

    @staticmethod
    @command(_model_target("Change dimension"))
    def dimension__set_value(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Type a new value for a dimension: the model changes so the dimension reads it (the owning element is moved, stretched or made thicker)."""
        vid = text(p.get("drawing"), "drawing", 80)
        project.drawing(vid)
        return DL.drive(project, vid, text(p.get("id"), "id", 80), number(p.get("value"), "value", 1e-9, 1e12), integer(p.get("side"), "side", 0, 1, nullable=True))

    @staticmethod
    @command(_drawing_target("Dimension settings"))
    def dimension__set(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """A dimension's mode (reference / editable), its lock, and which reference stays still when it is edited."""
        kwargs: dict[str, Any] = {}
        if "mode" in p:
            kwargs["mode"] = p["mode"]
        if "locked" in p:
            kwargs["locked"] = p["locked"]
        if "anchor" in p:
            kwargs["anchor"] = p["anchor"]
        return DL.set_flags(project, p["drawing"], text(p.get("id"), "id", 80), **kwargs)

    @staticmethod
    @command(_drawing_target("Change dimension reference"))
    def dimension__reassociate(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Tie one reference of a dimension to another element (or free it): the way back for a reference whose element was deleted."""
        point = _point(p["point"], "point") if p.get("point") is not None else None
        return DL.reassociate(project, p["drawing"], text(p.get("id"), "id", 80), p.get("side"), point, p.get("pick"))

    @staticmethod
    @command(_drawing_target("Add dimension chain"))
    def dimension__chain(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """A continuous chain of dimensions through the picked references, optionally with an overall dimension."""
        pts = p.get("points")
        if not isinstance(pts, list) or not 3 <= len(pts) <= 64:
            raise BadRequest("A chain needs 3 to 64 points")
        picks = p.get("picks") or []
        if not isinstance(picks, list):
            raise BadRequest("picks is a list")
        out = DL.create_chain(project, p["drawing"], [list(_point(q, "point")) for q in pts], list(_point(p.get("dimline_point"), "dimline_point")),
                              p.get("orientation", "aligned"), bool(p.get("overall", False)), picks, _layer_opts(project.drawing(p["drawing"]), p))
        DL.finish(project)
        return out

    @staticmethod
    @command(_drawing_target("Add to dimension chain"))
    def dimension__chain_add(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        out = DL.chain_add(project, p["drawing"], text(p.get("chain"), "chain", 80), list(_point(p.get("point"), "point")), p.get("pick"))
        DL.finish(project)
        return out

    @staticmethod
    @command(_drawing_target("Remove from dimension chain"))
    def dimension__chain_remove(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        out = DL.chain_remove(project, p["drawing"], text(p.get("chain"), "chain", 80), p.get("ref"))
        DL.finish(project)
        return out

    @staticmethod
    @command(_drawing_target("Chain overall dimension"))
    def dimension__chain_overall(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        out = DL.chain_overall(project, p["drawing"], text(p.get("chain"), "chain", 80), boolean(p.get("on"), "on"))
        DL.finish(project)
        return out

    @staticmethod
    @command(_model_target("Equal spacing"))
    def dimension__eq(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Hold a chain's dimensions equal (EQ): the end references stay, those between are spaced equally."""
        vid = text(p.get("drawing"), "drawing", 80)
        project.drawing(vid)
        return DL.set_eq(project, vid, text(p.get("chain"), "chain", 80), boolean(p.get("on"), "on"), boolean(p.get("show", True), "show"))

    @staticmethod
    @command(_drawing_target("Move dimension line"))
    def dimension__move(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Move a dimension's line (a chain's together) without changing what it measures."""
        return {"moved": DL.move_line(project, p["drawing"], text(p.get("id"), "id", 80), _finite(p.get("dx"), "dx"), _finite(p.get("dy"), "dy"))}

    @staticmethod
    @command(_drawing_target("Add text"))
    def draw__text(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        doc = project.drawing(p["drawing"])
        return {"id": doc.add_text(_point(p.get("position"), "position"), text(p.get("text"), "text", 500), _finite(p.get("height", 250), "height", 1e6),
                                   **_layer_opts(doc, p))}

    @staticmethod
    @command(_drawing_target("Move"))
    def draw__move(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        project.drawing(p["drawing"]).move(_ids(p.get("ids")), _finite(p.get("dx"), "dx"), _finite(p.get("dy"), "dy"))
        return {"moved": len(p["ids"])}

    @staticmethod
    @command(_drawing_target("Copy"))
    def draw__copy(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        return {"ids": project.drawing(p["drawing"]).duplicate(_ids(p.get("ids")), dx=_finite(p.get("dx"), "dx"), dy=_finite(p.get("dy"), "dy"))}

    @staticmethod
    @command(_drawing_target("Rotate"))
    def draw__rotate(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        project.drawing(p["drawing"]).rotate(_ids(p.get("ids")), _finite(p.get("degrees"), "degrees", 360), about=_point(p.get("about", [0, 0]), "about"), degrees=True)
        return {"rotated": len(p["ids"])}

    @staticmethod
    @command(_drawing_target("Scale"))
    def draw__scale(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        f = _finite(p.get("factor"), "factor", 1e6)
        if f <= 0:
            raise BadRequest("The scale factor must be positive")
        project.drawing(p["drawing"]).scale(_ids(p.get("ids")), f, about=_point(p.get("about", [0, 0]), "about"))
        return {"scaled": len(p["ids"])}

    @staticmethod
    @command(_drawing_target("Delete"))
    def draw__delete(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        project.drawing(p["drawing"]).remove(_ids(p.get("ids")))
        return {"deleted": len(p["ids"])}

    @staticmethod
    @command(_drawing_target("Change layer"))
    def draw__set_layer(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        doc = project.drawing(p["drawing"])
        opts = _layer_opts(doc, p)
        if not opts:
            raise BadRequest("layer is required")
        if opts["create_layer"]:
            doc.add_layer(opts["layer"])
        for eid in _ids(p.get("ids")):
            doc.update(eid, layer=opts["layer"])
        return {"layer": opts["layer"]}

    # -- 2D modify ---------------------------------------------------------------------------------------------------------
    @staticmethod
    @command(_drawing_target("Offset"))
    def draw__offset(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """A parallel copy of a line, polyline, rectangle or circle, on the side of ``side`` (a point the user clicked)."""
        doc = project.drawing(p["drawing"])
        e = _curve(doc, p.get("id"), ("line", "polyline", "circle"), "Offset")
        distance = number(p.get("distance"), "distance", 1e-6, MAX_COORD)
        side = _point(p.get("side"), "side")
        g, opts = e["geometry"], {"layer": e["layer"]}
        if e["kind"] == "circle":
            r = float(g["radius"])
            radius = r + distance if math.dist(side, g["center"]) > r else r - distance
            if radius <= 0:
                raise BadRequest("That offset distance is larger than the circle")
            return {"id": doc.add_circle(tuple(g["center"]), radius, **opts)}
        pts, closed = _chain_of(e)
        out = G.offset_chain(pts, closed, G.side_of(pts, closed, side) * distance)
        if e["kind"] == "line":
            return {"id": doc.add_line(out[0], out[-1], **opts)}
        return {"id": doc.add_polyline(out, closed=closed, **opts)}

    @staticmethod
    @command(_drawing_target("Trim"))
    def draw__trim(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Remove the part of a line or polyline under ``pick`` between the nearest cuts. ``edges`` default to every other curve."""
        doc = project.drawing(p["drawing"])
        e = _curve(doc, p.get("id"), ("line", "polyline"), "Trim")
        pts, closed = _chain_of(e)
        pieces = G.trim_chain(pts, closed, _point(p.get("pick"), "pick"), _cutters(doc, e["id"], p.get("edges")))
        ids = _write_pieces(doc, e, pieces)
        return {"ids": ids, "removed": not pieces}

    @staticmethod
    @command(_drawing_target("Extend"))
    def draw__extend(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Lengthen the end of a line or open polyline nearest ``pick`` until it meets the nearest boundary edge."""
        doc = project.drawing(p["drawing"])
        e = _curve(doc, p.get("id"), ("line", "polyline"), "Extend")
        pts, closed = _chain_of(e)
        if closed:
            raise BadRequest("A closed shape has no ends to extend")
        out = G.extend_chain(pts, _point(p.get("pick"), "pick"), _cutters(doc, e["id"], p.get("edges")))
        doc.update(e["id"], geometry=_chain_geometry(e, out, False))
        return {"id": e["id"]}

    @staticmethod
    @command(_drawing_target("Fillet"))
    def draw__fillet(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Round the corner between two lines with an arc of ``radius``, or square it off when the radius is 0."""
        doc = project.drawing(p["drawing"])
        ids, picks = p.get("ids"), p.get("picks")
        if not isinstance(ids, list) or len(ids) != 2 or ids[0] == ids[1] or not isinstance(picks, list) or len(picks) != 2:
            raise BadRequest("Fillet needs two different lines and a point on each")
        a, b = (_curve(doc, i, ("line",), "Fillet") for i in ids)
        radius = number(p.get("radius", 0), "radius", 0, MAX_COORD)
        l1, l2, arc = G.fillet_lines((tuple(a["geometry"]["start"]), tuple(a["geometry"]["end"])), (tuple(b["geometry"]["start"]), tuple(b["geometry"]["end"])),
                                     _point(picks[0], "pick 1"), _point(picks[1], "pick 2"), radius)
        doc.update(a["id"], geometry={"start": list(l1[0]), "end": list(l1[1])})
        doc.update(b["id"], geometry={"start": list(l2[0]), "end": list(l2[1])})
        out: dict[str, Any] = {"ids": [a["id"], b["id"]]}
        if arc:
            out["arc"] = doc.add_arc(arc[0], arc[1], arc[2], arc[3], layer=a["layer"])
        return out

    @staticmethod
    @command(_drawing_target("Apply SDRW modifier"))
    def draw__modifier(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Evaluate a native SDRW operation and commit the derived drawing geometry.

        This is deliberately destructive: SDRW kind changes (line -> polyline,
        closed region -> hatch) cannot be saved with update() on the same kind.
        The project transaction supplies undo/redo and preserves source
        snapshots. Native evaluation refuses invalid or unsupported operands.
        """
        doc = project.drawing(p["drawing"])
        operation = choice_of(p.get("operation"), ("boolean", "chamfer", "bend"), "modifier")
        oid = text(p.get("id"), "id", 80)
        source = doc.get(oid)
        parameters = p.get("parameters")
        if not isinstance(parameters, dict):
            raise BadRequest("Modifier parameters must be an object")
        operands = [text(p.get("operand"), "operand", 80)] if operation == "boolean" else []
        if operands and (operands[0] == oid or doc.get(operands[0]) is None):
            raise BadRequest("The Boolean operand must be another drawing entity")
        policy = p.get("policy", "tolerance_controlled" if operation == "boolean" else
                       "display_only" if operation == "bend" else "exact")
        evaluation_policy = {"mode": policy}
        if policy == "tolerance_controlled":
            evaluation_policy["absolute"] = 1e-6
        mid = doc.add_modifier(oid, kind="sdrw." + operation, operands=operands,
                               parameters=parameters, evaluation_policy=evaluation_policy)
        report = next(row for row in doc.evaluate_modifiers() if row["modifier_id"] == mid)
        if report["status"] != "ok" or report["result"] is None:
            raise BadRequest("The modifier produced empty geometry; nothing was changed")
        output = report["result"]
        doc.remove_modifier(mid)
        if output["kind"] == source["kind"]:
            doc.update(oid, geometry=output["geometry"])
            result_id = oid
        elif output["kind"] == "hatch":
            result_id = doc.add_hatch(output["geometry"]["boundary"], pattern="solid", layer=source["layer"])
            doc.remove([oid])  # Replace, do not leave the source region superposed on the Boolean result.
        elif output["kind"] == "polyline":
            result_id = doc.add_polyline(output["geometry"]["points"], closed=output["geometry"].get("closed", False),
                                         layer=source["layer"])
            doc.remove([oid])
        else:
            raise BadRequest(f"Cannot store a {output['kind']} as editable SDRW geometry")
        return {"id": result_id, "source": oid, "modifier": operation,
                "mode": "baked", "diagnostics": report.get("diagnostics", {})}

    @staticmethod
    @command(_drawing_target("Mirror"))
    def draw__mirror(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Reflect entities across the line through ``p1`` and ``p2``; ``copy`` keeps the originals (the default)."""
        doc = project.drawing(p["drawing"])
        ids = _ids(p.get("ids"))
        a, b = _point(p.get("p1"), "p1"), _point(p.get("p2"), "p2")
        if a == b:
            raise BadRequest("The mirror line needs two different points")
        keep = bool(p.get("copy", True))
        new_geometry = {i: _mirrored(doc.get(i), a, b) for i in ids}          # all validated before anything changes
        targets = doc.duplicate(ids, dx=0.0, dy=0.0) if keep else ids
        for src, dst in zip(ids, targets):
            doc.update(dst, geometry=new_geometry[src])
        return {"ids": list(targets)}

    @staticmethod
    @command(_drawing_target("Hatch"))
    def draw__hatch(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Fill closed shapes (rectangles, closed polylines, circles) with a solid, line or cross hatch. The hatch keeps a copy of the outline."""
        doc = project.drawing(p["drawing"])
        ids = _ids(p.get("ids"))
        shapes = [_curve(doc, i, ("polyline", "circle"), "Hatch") for i in ids]
        for s in shapes:
            if s["kind"] == "polyline" and not s["geometry"].get("closed"):
                raise BadRequest("A hatch needs closed shapes: close the polyline or use a rectangle")
        pattern = choice_of(p.get("pattern", "lines"), ("solid", "lines", "cross"), "pattern")
        angle = number(p.get("angle", 45), "angle", -360, 360)
        spacing = None
        if pattern != "solid":
            xs = [q for s in shapes for q in (G.polygon_of(s["kind"], s["geometry"]))]
            span = max(max(x for x, _ in xs) - min(x for x, _ in xs), max(y for _, y in xs) - min(y for _, y in xs))
            spacing = number(p["spacing"], "spacing", 1e-6, MAX_COORD) if p.get("spacing") is not None else max(span / 20.0, 1e-6)
        hatch = doc.add_hatch(ids, pattern=pattern, angle=angle, degrees=True, spacing=spacing, layer=shapes[0]["layer"])
        hatch_strokes(doc.get(hatch)["geometry"])                      # refuse here, and roll back, a spacing the drawing could never show
        return {"id": hatch}

    @staticmethod
    @command(_drawing_target("Edit geometry"))
    def draw__set_geometry(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Move the handles (grips) of one entity: a line's ends, a polyline's vertices, a circle's centre or radius, a text's position."""
        doc = project.drawing(p["drawing"])
        e = doc.get(text(p.get("id"), "id", 80))
        raw, g = p.get("geometry"), dict(e["geometry"])
        if not isinstance(raw, dict):
            raise BadRequest("geometry must be an object")
        kind = e["kind"]
        if kind == "line":
            start, end = _point(raw.get("start"), "start"), _point(raw.get("end"), "end")
            if start == end:
                raise BadRequest("A line needs two different points")
            g["start"], g["end"] = list(start), list(end)
        elif kind == "polyline":
            pts = raw.get("points")
            if not isinstance(pts, list) or not 2 <= len(pts) <= MAX_POINTS:
                raise BadRequest(f"A polyline needs 2 to {MAX_POINTS} points")
            g["points"] = [list(_point(q, "point")) for q in pts]
        elif kind == "circle":
            g["center"] = list(_point(raw.get("center"), "center"))
            g["radius"] = number(raw.get("radius"), "radius", 1e-9, MAX_COORD)
        elif kind == "text":
            g["position"] = list(_point(raw.get("position"), "position"))
        elif kind == "dimension" and g.get("dim_type") in ("aligned", "linear"):
            for key in ("p1", "p2", "dimline_point"):
                g[key] = list(_point(raw.get(key), key))
        else:
            raise BadRequest(f"A {kind} has no handles to edit")
        doc.update(e["id"], geometry=g)
        if kind == "dimension":
            DL.propagate(project, p["drawing"], e["id"], e["geometry"])  # a chain's neighbouring segments follow a reference dragged between them
            DL.bind(project)                                            # a dimension point dropped on a wall face is linked to it; one dragged away is let go
        return {"id": e["id"]}

    # -- 3D / BIM ----------------------------------------------------------------------------------------------------------
    @staticmethod
    @command(_model_target("Add wall"))
    def model__add_wall(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Start and end are in the project's drawing unit (so 2D and 3D agree); thickness in mm; height in m."""
        f = MM_PER[project.manifest["unit"]] / 1000.0
        start = tuple(c * f for c in _point(p.get("start"), "start"))
        end = tuple(c * f for c in _point(p.get("end"), "end"))
        level = project.level(text(p.get("level"), "level", 80))
        thickness = number(p.get("thickness", 200), "thickness", 1, 5000) / 1000.0
        height = number(p.get("height", 3.0), "height", 0.01, 500)
        material = p.get("material", E.default_material(project, "wall"))
        if material not in MATERIALS:
            raise BadRequest(f"material must be one of {', '.join(MATERIALS)}")
        name = text(p.get("name") or "Basic Wall", "name", 80)
        reference = p.get("reference", "centre")
        if reference not in E.WALL_REFS:
            raise BadRequest(f"reference must be one of {', '.join(E.WALL_REFS)}")
        offset = number(p.get("reference_offset", 0), "reference_offset", -100000, 100000) / 1000.0
        if math.dist(start, end) > 1e-9:                                          # what was drawn is the reference line: the centre line (the authority) sits beside it
            k = offset + E.ref_sign(reference) * thickness / 2
            nx, ny = E._wall_normal(start, end)
            start, end = (start[0] + nx * k, start[1] + ny * k), (end[0] + nx * k, end[1] + ny * k)
        oid = project.model.add_box(width=1.0, depth=1.0, height=1.0, name=name)
        project.model.attach_semantics(oid, {"category": "wall", "type": "Basic Wall", "level": level["id"], "start": list(start), "end": list(end),
                                             "thickness": thickness, "height": height, "base_offset": 0.0, "material": material,
                                             "reference": reference, "reference_offset": offset, "ref_thickness": thickness}, namespace=NS)
        if p.get("base_floor", "auto") == "auto":                                 # stand on the floor under it (its base follows that floor's top)
            AT.auto_base(project, oid)
        moved = E.join_drawn_corners(project, oid)
        regenerate_wall(project, oid)
        for wid in sorted(moved):                                                 # the walls whose ends moved to the new corner
            regenerate_wall(project, wid)
        return {"id": oid}

    @staticmethod
    @command(_model_target("Set roof end connection"))
    def model__set_roof_end(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Set how one eave of a gable or shed roof ends (``edge``: the outline edge, ``type``: A1…D3 or custom, then ``cut``, ``ref``, ``anchor``, ``offset`` mm,
        ``heel`` mm, ``layers``, ``wall``); ``seat`` also moves the roof so its corner bears on the wall as designed."""
        oid = text(p.get("id"), "id", 80)
        if not E.alive(project, oid):
            raise NotFound(f"Roof {oid} does not exist")
        keys = ("type", "cut", "ref", "anchor", "bearing", "offset", "heel", "layers", "wall")
        return E.set_roof_end(project, oid, p.get("edge"), {k: p[k] for k in keys if k in p}, bool(p.get("seat", False)))

    @staticmethod
    @command(_model_target("Clear roof end connection"))
    def model__clear_roof_end(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        oid = text(p.get("id"), "id", 80)
        if not E.alive(project, oid):
            raise NotFound(f"Roof {oid} does not exist")
        E.clear_roof_end(project, oid, p.get("edge"))
        return {"id": oid}

    @staticmethod
    @command(_model_target("Panel geometry"))
    def model__set_panel_asset(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Give a window's sash or a door's leaf a custom ``.sgeo`` panel (``data``: the file, base64, with its ``name``; or ``asset``: one already in the project), or take it
        away (``asset`` null). ``scope`` 'instance' (the selected elements) or 'type' (also every element of the same type that used the same panel); ``sash`` binds one sash of
        a multi-sash window; ``options`` are the placement controls (panel_fit, panel_rotation, panel_mirror, panel_dx/dy/dz in mm). A panel that does not fit, or a file that is
        refused, changes nothing."""
        from . import panel_assets as PA
        from .interop import decode
        ids = p.get("ids") if p.get("ids") is not None else [p.get("id")]
        if not isinstance(ids, list):
            raise BadRequest("ids must be a list of element ids")
        data = decode(p["data"], label="panel file") if p.get("data") else None
        if data is None and p.get("asset") is not None:
            text(p["asset"], "asset", 80)
        if p.get("col") is not None and len(ids) == 1 and E.category(project, text(ids[0], "id", 80)) == "curtainwall":              # one field of a curtain wall
            from . import cw_fields as CF
            return CF.assign_asset(project, ids[0], int(p["col"]), int(p.get("row", -1)), p.get("asset") if data is None else None, data, text(p.get("name") or "panel.sgeo", "name", 120))
        return PA.assign(project, [text(i, "id", 80) for i in ids], p.get("asset") if data is None else None, scope=p.get("scope", "instance"),
                         sash=text(p["sash"], "sash", 16) if p.get("sash") else None, options=p.get("options") or {}, data=data, name=text(p.get("name") or "panel.sgeo", "name", 120))

    @staticmethod
    @command(_model_target("Replace panel geometry"))
    def model__replace_panel_asset(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Replace the content of a panel asset with another ``.sgeo`` file everywhere it is used. The asset keeps its identity and gets a new revision."""
        from . import panel_assets as PA
        from .interop import decode
        return PA.replace(project, text(p.get("asset"), "asset", 80), decode(p.get("data"), label="panel file"), text(p.get("name") or "panel.sgeo", "name", 120))

    @staticmethod
    @command(_model_target("Panel placement"))
    def model__set_panel_options(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Set the placement of the panel on one or more windows or doors (panel_fit, panel_rotation, panel_mirror, panel_dx/dy/dz in mm, panel_glazing)."""
        from . import panel_assets as PA
        ids = p.get("ids") if p.get("ids") is not None else [p.get("id")]
        if not isinstance(ids, list):
            raise BadRequest("ids must be a list of element ids")
        return {"changed": PA.set_options(project, [text(i, "id", 80) for i in ids], p.get("options") or {})}

    @staticmethod
    @command(_model_target("Flip wall"))
    def model__flip_wall(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Reverse a wall's path without moving it (near and far swap, hosted doors and windows are mirrored so they stay put)."""
        oid = text(p.get("id"), "id", 80)
        if not E.alive(project, oid) or E.category(project, oid) != "wall":
            raise NotFound(f"Wall {oid} does not exist")
        E.flip_wall(project, oid)
        return {"id": oid}

    @staticmethod
    @command(_model_target("Add layer"))
    def model__add_layer(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Add a layer to a wall, floor or roof (``material``, ``thickness`` in mm, ``name``, ``position``: its place in the stack, default last)."""
        oid = text(p.get("id"), "id", 80)
        if not E.alive(project, oid):
            raise NotFound(f"Element {oid} does not exist")
        return {"id": oid, "layer": LY.add_layer(project, oid, p)}

    @staticmethod
    @command(_model_target("Remove layer"))
    def model__remove_layer(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        oid = text(p.get("id"), "id", 80)
        if not E.alive(project, oid):
            raise NotFound(f"Element {oid} does not exist")
        LY.remove_layer(project, oid, text(p.get("layer"), "layer", 40))
        return {"id": oid}

    @staticmethod
    @command(_model_target("Add door panel"))
    def model__add_panel(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Split the widest panel of a door in two, so the door can be edited panel by panel."""
        oid = text(p.get("id"), "id", 80)
        if not E.alive(project, oid):
            raise NotFound(f"Element {oid} does not exist")
        return {"id": oid, "panel": E.add_panel(project, oid)}

    @staticmethod
    @command(_model_target("Set IFC property"))
    def model__set_pset(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Set (empty value: clear) one official property of an element (``level`` occurrence) or of its type (``level`` type)."""
        oid = text(p.get("id"), "id", 80)
        if not E.alive(project, oid):
            raise NotFound(f"Element {oid} does not exist")
        BD.set_value(project, oid, text(p.get("set"), "set", 80), text(p.get("property"), "property", 80), p.get("value"), str(p.get("level") or "occurrence"))
        return {"id": oid}

    @staticmethod
    @command(_model_target("Set IFC quantity"))
    def model__set_quantity(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Store an imported (with its source) or overridden quantity; ``mode`` null goes back to the calculated value."""
        oid = text(p.get("id"), "id", 80)
        if not E.alive(project, oid):
            raise NotFound(f"Element {oid} does not exist")
        BD.set_quantity(project, oid, text(p.get("set"), "set", 80), text(p.get("name"), "name", 80), p.get("value"), p.get("mode"), str(p.get("source") or ""))
        return {"id": oid}

    @staticmethod
    @command(_model_target("Assign bSDD class"))
    def model__assign_bsdd(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        oid = text(p.get("id"), "id", 80)
        if not E.alive(project, oid):
            raise NotFound(f"Element {oid} does not exist")
        return {"id": oid, "reference": BD.assign(project, oid, text(p.get("uri"), "uri", 400), origin=str(p.get("origin") or "manual"),
                                                    confirm=bool(p.get("confirm", False)), offline=bool(p.get("offline", False)))}

    @staticmethod
    @command(_model_target("Remove bSDD class"))
    def model__remove_bsdd(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        oid = text(p.get("id"), "id", 80)
        if not E.alive(project, oid):
            raise NotFound(f"Element {oid} does not exist")
        BD.unassign(project, oid, text(p.get("uri"), "uri", 400))
        return {"id": oid}

    @staticmethod
    @command(_model_target("Add IDS file"))
    def bim__add_ids(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Store an IDS (Information Delivery Specification) file, given as text, in the project."""
        xml = p.get("xml")
        if not isinstance(xml, str):
            raise BadRequest("xml must be the text of the .ids file")
        return RQ.add_ids(project, xml.encode("utf-8"), str(p.get("filename") or "requirements.ids"))

    @staticmethod
    @command(_model_target("Remove IDS file"))
    def bim__remove_ids(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        RQ.remove_ids(project, text(p.get("id"), "id", 40))
        return {}

    @staticmethod
    @command(_model_target("Validate IDS"))
    def bim__validate_ids(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Evaluate an IDS file against the model and keep the result as evidence in the project."""
        return RQ.validate_ids(project, text(p.get("id"), "id", 40))["summary"]

    @staticmethod
    @command(_model_target("Set ILS options"))
    def bim__set_ils(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        return RQ.set_ils(project, p)

    @staticmethod
    @command(_model_target("Add project requirement"))
    def bim__add_ils_rule(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        return RQ.add_project_rule(project, p)

    @staticmethod
    @command(_model_target("Remove project requirement"))
    def bim__remove_ils_rule(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        RQ.remove_project_rule(project, text(p.get("id"), "id", 40))
        return {}

    @staticmethod
    @command(_model_target("Remove door panel"))
    def model__remove_panel(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        oid = text(p.get("id"), "id", 80)
        if not E.alive(project, oid):
            raise NotFound(f"Element {oid} does not exist")
        E.remove_panel(project, oid, text(p.get("panel"), "panel", 40))
        return {"id": oid}

    @staticmethod
    @command(_model_target("Attach walls to roof"))
    def model__attach_wall(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Attach the top of walls to a roof (``to: "roof"``, ``ids`` with the roof among them or ``roof``, ``offset`` in mm) or extend them to a level
        (``to: "level"``, ``level`` default the next one up). Their height is then derived and follows the roof or level."""
        ids = _ids(p.get("ids"))
        to = text(p.get("to") or "roof", "to", 10)
        if to == "roof":
            return AT.attach_to_roof(project, ids, p.get("roof"), p.get("offset", 0))
        if to == "level":
            return AT.extend_to_level(project, ids, p.get("level"), p.get("offset", 0))
        if to == "floor":                                                      # the base, not the top: stand on a floor's top surface
            return AT.attach_base(project, ids, p.get("floor"), p.get("offset", 0))
        raise BadRequest("'to' is 'roof', 'level' or 'floor'")

    @staticmethod
    @command(_model_target("Detach walls"))
    def model__detach_wall(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Free the top of walls attached to a roof (``from: "roof"``) or extended to a level (``from: "level"``); either if not given."""
        ids = _ids(p.get("ids"))
        kind = p.get("from")
        if kind == "floor":
            return AT.detach_base(project, ids)
        return AT.detach(project, ids, None if kind is None else text(kind, "from", 10))

    @staticmethod
    @command(_model_target("Move layer"))
    def model__move_layer(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        oid = text(p.get("id"), "id", 80)
        if not E.alive(project, oid):
            raise NotFound(f"Element {oid} does not exist")
        LY.move_layer(project, oid, text(p.get("layer"), "layer", 40), p.get("position"))
        return {"id": oid}

    @staticmethod
    @command(_model_target("Edit element"))
    def model__set_property(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        oid, key = text(p.get("id"), "id", 80), text(p.get("key"), "key", 60)
        if not E.alive(project, oid):
            raise NotFound(f"Element {oid} does not exist")
        if key == "name" and E.category(project, oid) == "grid":
            DT.edit_grid(project, oid, {"label": p.get("value")}, 1.0)               # a grid label is unique
        elif key == "name":
            project.model.rename_object(oid, text(p.get("value"), "name", 80))
        else:
            E.set_property(project, oid, key, p.get("value"))
            if project.manifest.get("handle_assets") and key.endswith(("handle_type", "handle_asset")):
                from . import hardware as HW
                HW.prune(project, HW.used_assets(project))                                      # a handle file nothing uses any more goes with its last user
            if project.manifest.get("panel_assets"):
                from . import panel_assets as PA
                meta = E.meta_of(project, oid)
                if PA.unsupported_door(meta) and E.m(meta, "panel_asset"):                  # the door is now several leaves or slides: a custom leaf has nothing to be, so it goes, with a note
                    project.model.attach_semantics(oid, {"panel_asset": None, "type_notes": ["The custom panel was removed: a door of several leaves or a sliding door is built from its generated leaves"]}, namespace=E.NS)
                    E.regenerate_wall(project, str(E.m(meta, "host")))
                if key in ("operation", "leaves") or PA.unsupported_door(meta):              # a change may have dropped the only use of a panel: it goes with it
                    PA.prune(project)
        return {"id": oid}

    @staticmethod
    @command(_model_target("Copy compatible element attributes"))
    def model__copy_attributes(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """One undoable, all-or-nothing instance transfer; IDs and hosts never move. The original Paste Attributes: an incompatible destination
        refuses the whole request (``model.paste_properties`` skips it instead and reports)."""
        from . import property_transfer as PT
        return PT.transfer(project, text(p.get("source"), "source", 80), [text(i, "destination", 80) for i in (p.get("destinations") or [])],
                           list(p.get("groups") or ()), incompatible="refuse")

    @staticmethod
    @command(_model_target("Paste properties"))
    def model__paste_properties(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Copy (``mode: copy``) or mirror (``mode: mirror``, across ``axis``: side, length or both, or across a reference ``plane``: two plan points in drawing
        units, vertical plane through them) the properties of ``source`` onto existing compatible ``destinations``. Nothing is created. Incompatible targets are skipped and a target that fails is put back; each is reported with its reason."""
        from . import property_transfer as PT
        return PT.transfer(project, text(p.get("source"), "source", 80), [text(i, "destination", 80) for i in (p.get("destinations") or [])],
                           list(p.get("groups") or PT.GROUPS), mode=text(p.get("mode", "copy"), "mode", 10), axis=text(p.get("axis", "side"), "axis", 10),
                           plane=_plane(p.get("plane"), MM_PER[project.manifest["unit"]] / 1000.0))

    @staticmethod
    @command(_model_target("Move element"))
    def model__move(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Move one element (``id``) or several (``ids``) by (dx, dy, dz) metres. The elements linked below them follow, and so does the whole group
        of any element in one (``scope: "member"`` moves it alone, for editing inside a group). Each element moves once, whatever the relations."""
        ids = _ids(p["ids"], "ids") if p.get("ids") is not None else [text(p.get("id"), "id", 80)]
        for oid in ids:
            if not E.alive(project, oid):
                raise NotFound(f"Element {oid} does not exist")
        dx, dy, dz = (_finite(p.get(k, 0.0), k, 1e6) for k in ("dx", "dy", "dz"))
        scope = text(p.get("scope", "group"), "scope", 10)
        if scope not in ("group", "member"):
            raise BadRequest("scope must be group or member")
        moved = RS.apply_move(project, ids, dx, dy, dz, groups=scope == "group")     # an element's position is its parameters, so they move, not just the geometry
        from .reference_lines import move_hosted_references
        move_hosted_references(project, moved, (dx, dy, dz))
        return {"id": ids[0], "ids": ids, "moved": moved}

    @staticmethod
    @command(_model_target("Stretch wall"))
    def model__set_wall_ends(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Move a wall's start and/or end (drawing units) in one step, so its joints and hosted openings are rebuilt once."""
        oid = text(p.get("id"), "id", 80)
        if not E.alive(project, oid):
            raise NotFound(f"Element {oid} does not exist")
        f = MM_PER[project.manifest["unit"]] / 1000.0
        ends = {k: tuple(c * f for c in _point(p[k], k)) if p.get(k) is not None else None for k in ("start", "end")}
        E.stretch_wall(project, oid, ends["start"], ends["end"])
        return {"id": oid}

    @staticmethod
    @command(_model_target("Stretch outline"))
    def model__set_boundary(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Set the outline of a floor or roof (``points``, drawing units): the corner and edge grips of a selected floor send this."""
        oid = text(p.get("id"), "id", 80)
        if not E.alive(project, oid):
            raise NotFound(f"Element {oid} does not exist")
        E.set_boundary(project, oid, p.get("points"), MM_PER[project.manifest["unit"]] / 1000.0)
        return {"id": oid}

    @staticmethod
    @command(_model_target("Automatic rooms"))
    def model__set_auto_rooms(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Turn automatic rooms on (rooms are made at once for every space the walls already close) or off (the rooms stay, as ordinary rooms)."""
        on = boolean(p.get("on"), "on")
        return {"on": on, "rooms": AR.set_on(project, on)}

    @staticmethod
    @command(_model_target("Update rooms"))
    def model__update_rooms(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Work the automatic rooms out again from the walls, on every level."""
        if not AR.is_on(project):
            raise BadRequest("Automatic rooms are off", hint="Turn them on first")
        return {"rooms": AR.reconcile(project, force=True)}

    @staticmethod
    @command(_model_target("Rotate elements"))
    def model__rotate(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Turn one or more elements about ``centre`` (drawing units) by ``angle`` degrees, counter-clockwise; all or none."""
        ids = p.get("ids")
        if not isinstance(ids, list) or not ids or len(ids) > 500:
            raise BadRequest("ids must be a list of 1 to 500 elements")
        ids = [text(i, "id", 80) for i in ids]
        for oid in ids:
            if not E.alive(project, oid):
                raise NotFound(f"Element {oid} does not exist")
        f = MM_PER[project.manifest["unit"]] / 1000.0
        centre = tuple(c * f for c in _point(p.get("centre"), "centre"))
        angle = math.radians(number(p.get("angle"), "angle", -360, 360))
        scope = text(p.get("scope", "group"), "scope", 10)
        if scope not in ("group", "member"):
            raise BadRequest("scope must be group or member")
        if RS.in_use(project):
            turned = RS.apply_turn(project, ids, angle, centre, groups=scope == "group")      # linked children and group-mates turn with them, each exactly once
            return {"ids": ids, "turned": turned}
        E.rotate_many(project, ids, angle, centre)
        return {"ids": ids, "turned": ids}

    @staticmethod
    @command(_model_target("Delete element"))
    def model__delete(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        oid = text(p.get("id"), "id", 80)
        if not E.alive(project, oid):
            raise NotFound(f"Element {oid} does not exist")
        if E.m(E.meta_of(project, oid), "pinned"):
            raise Conflict("Unpin the element before deleting it")
        if p.get("include_reference_dependents") is True:
            from . import reference_lines as refs
            category = E.category(project, oid)
            if category == "reference_arc":
                refs.detach_arc(project, oid)
            elif category in ("reference_line", "reference_polyline"):
                refs.detach(project, oid)
            elif oid in project.manifest.get("reference_hosts", {}):
                refs.detach_hosted(project, oid)
            else:
                raise BadRequest("Select a reference or an element hosted on its plane")
            return {"deleted": oid}
        dependents = [child for child, link in project.manifest.get("reference_hosts", {}).items() if link["host"] == oid]
        if dependents:
            names = ", ".join(project.model.get(child)["name"] for child in dependents[:4])
            raise Conflict(f"This reference hosts {names}", hint="Detach the dependent elements before deleting their host", details={"elements": dependents})
        going = {oid, *(E.hosted(project, oid) if E.m(E.meta_of(project, oid), "category") == "wall" else []), *GU.dependents(project, oid)}
        project.forget_animation(going)
        notes = RS.on_delete(project, oid)                       # what followed it follows its parent now; nothing is deleted with it or left dangling
        E.remove(project, oid)
        return {"deleted": oid, "notes": notes}

    @staticmethod
    @command(_model_target("Delete elements"))
    def model__delete_many(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Delete ``ids`` in one step, all or none. What goes with another element of the list anyway (a door with its wall) is not an error."""
        ids = list(dict.fromkeys(_ids(p.get("ids"), "ids")))
        for oid in ids:
            if not E.alive(project, oid):
                raise NotFound(f"Element {oid} does not exist")
        hosted = project.manifest.get("reference_hosts", {})

        def depth(oid: str) -> int:                             # an element hosted on a reference goes before its host, which cannot be deleted while it hosts something
            n, seen = 0, set()
            while oid in hosted and oid not in seen:
                seen.add(oid)
                oid, n = hosted[oid]["host"], n + 1
            return n
        notes: list[Any] = []
        for oid in sorted(ids, key=depth, reverse=True):
            if E.alive(project, oid):
                notes += project._commands["model.delete"](project, {"id": oid}).get("notes") or []
                hosted.pop(oid, None)                           # it no longer keeps its host from going
        return {"deleted": ids, "notes": notes}

    # -- relationships: links, chains and groups -------------------------------------------------------------------------
    @staticmethod
    @command(_model_target("Link elements"))
    def rel__link(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Make ``parent`` the transform-parent of ``ids`` (re-parenting those that had one). ``inherit``: translate and/or rotate. Nothing moves."""
        return RS.link(project, _ids(p.get("ids"), "ids"), text(p.get("parent"), "parent", 80), p.get("inherit"))

    @staticmethod
    @command(_model_target("Chain elements"))
    def rel__chain(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """``ids`` in order: each element follows the one before it."""
        return RS.chain(project, _ids(p.get("ids"), "ids"), p.get("inherit"))

    @staticmethod
    @command(_model_target("Insert into chain"))
    def rel__insert(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        return RS.insert(project, text(p.get("id"), "id", 80), text(p.get("after"), "after", 80), [text(i, "adopt", 80) for i in (p.get("adopt") or [])], p.get("inherit"))

    @staticmethod
    @command(_model_target("Change what a link inherits"))
    def rel__set_inherit(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        return RS.set_inherit(project, _ids(p.get("ids"), "ids"), p.get("inherit"))

    @staticmethod
    @command(_model_target("Unlink elements"))
    def rel__unlink(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Remove each element's link to its parent; ``descendants``: branch (its children stay with it), reparent (they take its parent) or release."""
        parent = p.get("parent")
        return RS.unlink(project, _ids(p.get("ids"), "ids"), text(p.get("descendants", "branch"), "descendants", 10), text(parent, "parent", 80) if parent else None)

    @staticmethod
    @command(_model_target("Regulation settings"))
    def regulation__configure(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Turn regulation assistance on or off and change its settings (jurisdiction, project status, building function, reference date, warning margin, dataset pin).
        The project is not edited; the settings are part of its manifest, so this is undoable and recorded in the history like any command."""
        from .regulations import config as RCFG
        cfg = RCFG.normalise(project, p)
        RCFG.store(project, cfg)
        return {"regulation": cfg}

    @staticmethod
    @command(_model_target("Add measurement"))
    def measure__add(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Keep a measurement with the project (it is checked first, never drives anything, and follows the geometry it references)."""
        return MS.add(project, text(p.get("kind"), "kind", 20), _list(p.get("refs"), "refs"), label=p.get("label"), unit=p.get("unit"),
                      precision=p.get("precision"), origin=p.get("origin"))

    @staticmethod
    @command(_model_target("Edit measurement"))
    def measure__edit(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        return MS.edit(project, text(p.get("id"), "id", 80), label=p.get("label"), unit=p.get("unit"), precision=p.get("precision"))

    @staticmethod
    @command(_model_target("Remove measurement"))
    def measure__remove(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        return MS.remove(project, text(p.get("id"), "id", 80))

    @staticmethod
    @command(_model_target("Group elements"))
    def rel__group(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        name, within = p.get("name"), p.get("within")
        return RS.group(project, _ids(p.get("ids"), "ids"), text(name, "name", 80) if name else None, text(within, "within", 80) if within else None)

    @staticmethod
    @command(_model_target("Ungroup"))
    def rel__ungroup(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        return RS.ungroup(project, _ids(p.get("groups"), "groups"))

    @staticmethod
    @command(_model_target("Edit group"))
    def rel__set_group(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        return RS.set_group(project, text(p.get("group"), "group", 80), p.get("name"), p["pivot"] if "pivot" in p else "keep")

    @staticmethod
    @command(_model_target("Attach"))
    def rel__attach(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Attach ``ids`` to a ``group``, as children of a ``parent``, or into a chain (``after`` [, ``adopt``]). Placement is not changed."""
        ids = _ids(p.get("ids"), "ids")
        if p.get("group"):
            return RS.attach_to_group(project, text(p.get("group"), "group", 80), ids)
        if p.get("after"):
            if len(ids) != 1:
                raise BadRequest("Insert one element at a time into a chain")
            return RS.insert(project, ids[0], text(p.get("after"), "after", 80), [text(i, "adopt", 80) for i in (p.get("adopt") or [])], p.get("inherit"))
        if p.get("parent"):
            return RS.link(project, ids, text(p.get("parent"), "parent", 80), p.get("inherit"))
        raise BadRequest("Say what to attach to: a group, a parent, or a place in a chain")

    @staticmethod
    @command(_model_target("Detach"))
    def rel__detach(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Detach ``ids`` from their group, their parent or both (``scope``); ``descendants`` settles what followed them. Placement is not changed."""
        if p.get("groups"):
            return {"detached": [RS.detach_group(project, text(g, "group", 80))["detached"] for g in _ids(p["groups"], "groups")]}
        return RS.detach(project, _ids(p.get("ids"), "ids"), text(p.get("scope", "both"), "scope", 10), text(p.get("descendants", "branch"), "descendants", 10))

    @staticmethod
    @command(_model_target("Add door"))
    def model__add_door(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """A door in a wall: ``wall`` plus ``point`` (drawing units, projected onto the wall) or ``offset`` (m from the wall's start)."""
        return {"id": E.add_opening(project, "door", p, MM_PER[project.manifest["unit"]] / 1000.0)}

    @staticmethod
    @command(_model_target("Add window"))
    def model__add_window(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        return {"id": E.add_opening(project, "window", p, MM_PER[project.manifest["unit"]] / 1000.0)}

    @staticmethod
    @command(_model_target("Add opening profile"))
    def model__add_opening_profile(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Create a real frame around a door/window rough opening; defaults to three sides for doors and four for windows."""
        return {"id": E.add_opening_profile(project, p, MM_PER[project.manifest["unit"]] / 1000.0)}

    @staticmethod
    @command(_model_target("Lock wall"))
    def model__lock_wall(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Lock a wall (``id``) to a grid, a reference line or another wall (``target``): the line and the wall then move together, whichever is moved, and a wall that is
        shortened or lengthened takes the line along. ``part`` is ``start``, ``end``, ``axis``, ``left`` or ``right`` (left out: the part nearest to the line), ``offset`` (mm)
        how far from the line it is held (0 = on it), ``snap`` (default true) moves the wall onto the line now."""
        return WL.lock(project, p)

    @staticmethod
    @command(_model_target("Unlock wall"))
    def model__unlock_wall(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Free a wall (``id``) from every line it is locked to, or from the lock of ``part`` only."""
        return WL.unlock(project, p)

    @staticmethod
    @command(_model_target("Add handle"))
    def model__add_handle(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Fit a handle to doors, windows or curtain walls: ``ids``, ``type`` (lever, knob, window_lever, cockspur; a door gets a lever and a window a window lever when it is left out),
        ``sides`` (both, interior, exterior), ``height`` and ``edge`` (mm), ``direction`` (hinge, free), ``scale`` (percent), ``material``. ``data`` (a base64 .sgeo) and ``name``
        fit a handle of your own, ``asset`` one already in the project. A curtain wall's ``col`` and ``row`` name one field; without them every door and window field gets it."""
        from . import hardware as HW
        return HW.add(project, p)

    @staticmethod
    @command(_model_target("Remove handle"))
    def model__remove_handle(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Take the handle off ``ids`` (a curtain wall's field with ``col`` and ``row``)."""
        from . import hardware as HW
        return HW.remove(project, p)

    @staticmethod
    @command(_model_target("Remove opening profile"))
    def model__remove_opening_profile(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        opening = text(p.get("opening"), "opening", 80)
        return {"removed": E.remove_opening_profile(project, opening)}

    @staticmethod
    @command(_model_target("Add floor"))
    def model__add_floor(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """A floor slab whose top is at the level: ``points`` are its corners in drawing units, ``thickness`` in mm."""
        return {"id": E.add_floor(project, p, MM_PER[project.manifest["unit"]] / 1000.0)}

    @staticmethod
    @command(_model_target("Add roof"))
    def model__add_roof(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """A flat roof over any outline, or a gable/shed roof over a rectangular one (``pitch`` in degrees)."""
        return {"id": E.add_roof(project, p, MM_PER[project.manifest["unit"]] / 1000.0)}

    @staticmethod
    @command(_model_target("Add roof window"))
    def model__add_roof_window(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """A window in the plane of a gable or shed roof: ``roof``, ``edge`` (the eave it is measured from), ``x`` and ``d`` (mm along the eave and up the slope to
        its centre), ``width``, ``height`` (mm, height along the slope), ``kerb`` (mm above the roof surface). The roof is opened through all its layers."""
        return {"id": E.add_roof_window(project, p)}

    @staticmethod
    @command(_model_target("Add roof accessory"))
    def model__add_roof_accessory(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Add an independently selectable ridge beam, ridge strap or roof-edge member to the selected roof."""
        ids = E.add_roof_accessory(project, p)
        return {"ids": ids, "id": ids[0]}

    @staticmethod
    @command(_model_target("Add beam"))
    def model__add_beam(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """A horizontal beam between two points whose top is ``top`` metres above the level."""
        return {"id": E.add_beam(project, p, MM_PER[project.manifest["unit"]] / 1000.0)}

    @staticmethod
    @command(_model_target("Add column"))
    def model__add_column(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """A vertical column centred on ``point`` (drawing units), from ``base`` to ``top`` metres above the level."""
        return {"id": E.add_column(project, p, MM_PER[project.manifest["unit"]] / 1000.0)}

    @staticmethod
    @command(_model_target("Add extrusion"))
    def model__add_extrusion(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """An extrusion of the outline ``points`` (drawing units) from ``base`` for ``depth`` (m). With ``void`` true it is a void that cuts instead."""
        return {"id": FX.add_extrusion(project, p, MM_PER[project.manifest["unit"]] / 1000.0)}

    @staticmethod
    @command(_model_target("Make void"))
    def model__make_void(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Turn extrusions into voids (``void`` true, the default) or back into solid extrusions; all or none."""
        ids = p.get("ids")
        if not isinstance(ids, list) or not ids or len(ids) > 500:
            raise BadRequest("ids must be a list of 1 to 500 extrusions")
        void = boolean(p["void"], "void") if p.get("void") is not None else True
        changed = []
        for oid in [text(i, "id", 80) for i in ids]:
            if not E.alive(project, oid):
                raise NotFound(f"Element {oid} does not exist")
            if FX.make_void(project, oid, void):
                changed.append(oid)
        if not changed:
            raise BadRequest("Already a void" if void else "Already a solid extrusion")
        return {"ids": changed, "void": void}

    @staticmethod
    @command(_model_target("Add sweep"))
    def model__add_sweep(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """A profile swept along the plan path ``points`` (drawing units): ``shape`` with ``width``/``height`` in mm, or a ``section`` of [u, v] metres."""
        return {"id": FX.add_sweep(project, p, MM_PER[project.manifest["unit"]] / 1000.0)}

    @staticmethod
    @command(_model_target("Send profile to SPADRA"))
    def profiler__send(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Build an extrusion, void, sweep, revolve or opening profile from a prepared Profiler ``payload`` (see ``profiler.transfer.prepare``). All or nothing."""
        from .profiler import transfer as PT
        payload = p.get("payload")
        if not isinstance(payload, dict) or payload.get("kind") not in PT.KINDS or not isinstance(payload.get("command"), dict):
            raise BadRequest("payload must be a prepared Profiler hand-off")
        return PT.create(project, payload, MM_PER[project.manifest["unit"]] / 1000.0)

    @staticmethod
    @command(_model_target("Update from profile"))
    def profiler__resync(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Re-apply a prepared Profiler ``payload`` to the object ``id`` that was made from a profile earlier."""
        from .profiler import transfer as PT
        payload = p.get("payload")
        if not isinstance(payload, dict) or payload.get("kind") not in PT.KINDS or not isinstance(payload.get("command"), dict):
            raise BadRequest("payload must be a prepared Profiler hand-off")
        oid = text(p.get("id"), "id", 80)
        if not E.alive(project, oid):
            raise NotFound(f"Element {oid} does not exist")
        return PT.update(project, oid, payload, MM_PER[project.manifest["unit"]] / 1000.0)

    @staticmethod
    @command(_model_target("Send model to SPADRA"))
    def modeller__send(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Create project objects from a prepared Modeller ``payload`` (see ``modeller.transfer.prepare``). All or nothing."""
        from .modeller import transfer as MT
        payload = p.get("payload")
        if not isinstance(payload, dict) or not isinstance(payload.get("pieces"), list) or not isinstance(payload.get("link"), dict):
            raise BadRequest("payload must be a prepared Modeller hand-off")
        return MT.create(project, payload)

    @staticmethod
    @command(_model_target("Update from model"))
    def modeller__resync(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Re-apply a prepared Modeller ``payload`` to the objects ``id`` belongs to (the ones sent together)."""
        from .modeller import transfer as MT
        payload = p.get("payload")
        if not isinstance(payload, dict) or not isinstance(payload.get("pieces"), list) or not isinstance(payload.get("link"), dict):
            raise BadRequest("payload must be a prepared Modeller hand-off")
        oid = text(p.get("id"), "id", 80)
        if not E.alive(project, oid):
            raise NotFound(f"Element {oid} does not exist")
        return MT.update(project, oid, payload)

    @staticmethod
    @command(_model_target("Define design specification"))
    def spec__define(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Store a design specification (typed parameters, constrained sketches, typed operations, expectations). Nothing is built until ``spec.run``."""
        return DSP.define(project, p)

    @staticmethod
    @command(_drawing_target("Draw reconstructed plan"))
    def reconstruct__draw(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Write a reconstruction (``model``, the result of ``/api/reconstruct``) into the drawing as walls, openings and space outlines on the layers A-WALL, A-OPEN and A-ROOM.
        ``origin_mm`` places the plan's lower-left corner."""
        model = RC.validate_model(p.get("model"))
        doc = project.drawing(p["drawing"])
        origin = p.get("origin_mm", (0.0, 0.0))
        if not (isinstance(origin, (list, tuple)) and len(origin) == 2):
            raise BadRequest("origin_mm must be [x, y]")
        return {"created": RC.draw_plan(doc, model, MM_PER[project.manifest["unit"]], origin)}

    @staticmethod
    @command(_model_target("Build reconstructed plan"))
    def reconstruct__build(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Make SPADRA walls, doors, windows and rooms from a reconstruction (``model``): the same elements and joins as drawing them by hand, each carrying its confidence and evidence
        as ``spadra:recon``. ``level``, ``origin_mm``, ``height`` (m) and ``min_confidence`` (elements below it are skipped and reported) are optional."""
        model = RC.validate_model(p.get("model"))
        return RC.build_plan(project, model, p, _Commands.model__add_wall, MM_PER[project.manifest["unit"]] / 1000.0)

    @staticmethod
    @command(_model_target("Bind geometry reference"))
    def ref__bind(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Give a face, edge or vertex of an element a persistent id (see ``georef.py``): it follows the element through edits, undo and save, or reports why it cannot."""
        return GR.bind(project, p)

    @staticmethod
    @command(_model_target("Re-bind geometry reference"))
    def ref__rebind(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Point a split, merged, deleted or ambiguous face reference at the face a person chose; the reference keeps its id."""
        return GR.rebind(project, p)

    @staticmethod
    @command(_model_target("Release geometry reference"))
    def ref__release(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        return GR.release(project, p)

    @staticmethod
    @command(_model_target("Edit design specification"))
    def spec__update(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        return DSP.update(project, p)

    @staticmethod
    @command(_model_target("Delete design specification"))
    def spec__delete(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        return DSP.delete(project, p)

    @staticmethod
    @command(_model_target("Run design specification"))
    def spec__run(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Build the specification's elements (only what changed), verify them against its expectations, and commit all of it or nothing."""
        return DSP.run_command(project, p)

    @staticmethod
    @command(_model_target("Apply SGEO modifier"))
    def model__modifier(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Use the SLAI SGEO modifier kernel, preserving a non-destructive DAG.

        Semantic BIM hosts still require their dedicated parametric editing
        commands. Independent generic *family instances* may use non-destructive
        modifiers: the family definition, parameter formulas, and generated
        base geometry remain authoritative and editable. Baked mesh edits are
        reserved for independent non-family objects.
        """
        operation = choice_of(p.get("operation"),
                              ("boolean", "chamfer", "bend", "split", "weld", "subdivision",
                               "face_subdivide", "face_extrude", "face_bevel"),
                              "modifier")
        face_operation = operation in {"face_subdivide", "face_extrude", "face_bevel"}
        oid = text(p.get("id"), "id", 80)
        source = project.model.get(oid)
        meta = source.get("metadata", {})
        cat = E.m(meta, "category")
        # Parametric forms (extrusions, sweeps) and family instances have native, parameter-generated geometry: the modifier DAG is layered over it, so they
        # stay editable by their parameters. Walls, floors, roofs, openings... keep their dedicated editing commands.
        # Family instances have native, parameter-generated SGEO geometry.
        # They do not lose their family link when a modifier DAG is layered
        # over that geometry; only destructive baking would break that link.
        if cat not in (None, "generic", "extrusion", "sweep") and not face_operation and not p.get("independent_copy", False):
            raise BadRequest("This BIM host has construction or attachment semantics",
                             hint="Edit its native parameters or enable 'Create independent editable copy' to apply modifiers without changing the BIM family or host.")
        if source.get("geometry") is None:
            raise BadRequest("Choose a geometric object or a family instance with generated geometry")
        detached_from = None
        independent_copy = p.get("independent_copy", False)
        if type(independent_copy) is not bool:
            raise BadRequest("Independent copy must be true or false")
        if face_operation and independent_copy:
            raise BadRequest("Face modifiers keep their BIM host; an independent copy would invalidate the selected face reference")
        if independent_copy:
            # Explicit, reversible conversion in this same Project transaction.
            # The original BIM object/family and its host relationships are NOT
            # modified. A standalone mesh can receive every native operation.
            from .documentation import world_mesh
            previous_id = oid
            vertices, faces = world_mesh(project, oid)
            if not vertices or not faces:
                raise BadRequest("The chosen element has no geometric surface to copy")
            oid = project.model.add_mesh(vertices, faces,
                                         name=source.get("name", "Geometry") + " · editable copy")
            # Retain display and schedule identity without copying hosting,
            # opening, layer, attachment or family constraints.
            copy_info = {"category": "generic", "derived_from": previous_id}
            for key in ("level", "material", "color"):
                if E.m(meta, key) is not None:
                    copy_info[key] = E.m(meta, key)
            E._attach(project, oid, copy_info)
            detached_from = previous_id
            source = project.model.get(oid)
            cat = "generic"
        family_instance = "family_id" in source
        if family_instance and operation in ("weld", "subdivision"):
            raise BadRequest("Weld and Subdivision would overwrite this family's generated geometry",
                             hint="Use Split, Boolean, Chamfer or Bend as a non-destructive modifier, or make an independent copy before baking.")
        parameters = p.get("parameters")
        if not isinstance(parameters, dict):
            raise BadRequest("Modifier parameters must be an object")
        target_subelement = None
        if face_operation:
            if p.get("face_ref") is not None:                                   # a persistent reference (georef.py) stands in for the SGEO face id: it is followed through edits, or refused with the reason
                if p.get("face_id") not in (None, ""):
                    raise BadRequest("Give either face_id or face_ref, not both")
                ref_id = text(p.get("face_ref"), "face reference", 80)
                owner, _ = GR.find(project, ref_id)
                if owner != oid:
                    raise BadRequest(f"The face reference {ref_id} belongs to element {owner}, not to {oid}", hint="Choose a face of the element you are modifying")
                face_id = GR.sgeo_face_for(project, ref_id)
            else:
                face_id = text(p.get("face_id"), "face ID", 80)
            faces = project.model.face_references(oid)
            face = faces.get(face_id)
            if face is None:
                raise BadRequest("The selected face is missing or its topology is unsupported",
                                 hint="Select a current planar face from the face list. Arbitrary trimmed/curved meshes are not yet supported.")
            target_subelement = {"kind": "face", "id": face_id}
            if operation != "face_subdivide":
                # Do not trust a client-supplied thickness limit. The kernel
                # independently checks the local physical face thickness.
                limit = float(face["physical_thickness"])
                if cat in {"wall", "floor", "roof"}:
                    nominal = E.m(meta, "thickness")
                    if isinstance(nominal, (int, float)) and nominal > 0:
                        limit = min(limit, float(nominal))
                parameters = {**parameters, "thickness_limit": limit}
        if operation in ("weld", "subdivision"):
            from src.utils.spatial_formats.sgeo.meshing import weld_vertices
            from src.utils.spatial_formats.sgeo.modifier_ops import _subdivide_conforming
            geometry = source["geometry"]
            if operation == "weld":
                if geometry["kind"] != "mesh":
                    raise BadRequest("Weld requires an indexed triangle mesh")
                decimals = parameters.get("decimals")
                if decimals is not None and (type(decimals) is not int or not 0 <= decimals <= 15):
                    raise BadRequest("Weld decimals must be an integer between 0 and 15")
                result, dropped = weld_vertices(geometry, decimals=decimals)
                diagnostics = {"backend": "SGEO vertex welding", "dropped_faces": dropped, "approximate": decimals is not None}
            else:
                size = number(parameters.get("max_edge"), "maximum edge length (m)", 1e-5, 10000)
                mesh = project.model.tessellate(oid)
                vertices, faces = _subdivide_conforming(mesh["vertices"], mesh["faces"], max_edge=size)
                result = {"kind": "mesh", "vertices": [list(v) for v in vertices],
                          "faces": [list(f) for f in faces]}
                diagnostics = {"backend": "conforming edge subdivision", "approximate": False,
                               "vertices": len(vertices), "faces": len(faces)}
            project.model.set_geometry(oid, result)
            return {"id": oid, "operation": operation, "mode": "baked", "diagnostics": diagnostics,
                    "derived_from": detached_from}
        operands = [text(p.get("operand"), "operand", 80)] if operation == "boolean" else []
        if operands:
            operand = project.model.get(operands[0])
            if operands[0] == (detached_from or oid) or operand.get("geometry") is None:
                raise BadRequest("Select a distinct geometric Boolean operand")
            # The operand is read-only in the SGEO modifier DAG. It may be a
            # hosted BIM element or family instance without duplication,
            # conversion, or loss of native parametric relationships. Only the
            # target is edited (or explicitly cloned) by this operation.
        policy = p.get("policy", "display_only" if operation == "bend" else "tolerance_controlled")
        evaluation_policy = {"mode": policy}
        if policy == "tolerance_controlled":
            evaluation_policy["absolute"] = 1e-6
        mid = project.model.add_modifier(oid, kind="sgeo." + operation,
                                         operands=operands, parameters=parameters,
                                         evaluation_policy=evaluation_policy,
                                         target_subelement=target_subelement)
        result = next(item for item in project.model.evaluate_modifiers() if item["modifier_id"] == mid)
        if result["status"] != "ok" or not result["result"] or result["result"].get("geometry") is None:
            raise BadRequest("The modifier produced empty geometry; no change was committed")
        return {"id": oid, "modifier_id": mid, "operation": operation, "mode": "non_destructive",
                "derived_from": detached_from, "diagnostics": result.get("diagnostics", {})}

    @staticmethod
    @command(_model_target("Edit SGEO modifier"))
    def model__set_modifier(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        oid = text(p.get("id"), "id", 80)
        mid = text(p.get("modifier"), "modifier", 80)
        current = next((m for m in project.model.modifiers()
                        if m["id"] == mid and m["target"]["item_id"] == oid), None)
        if not current:
            raise BadRequest("The selected SGEO modifier does not belong to this model element")
        key = text(p.get("key"), "parameter", 60)
        value = p.get("value")
        params = dict(current["parameters"])
        parts = key.split(":")
        field = parts[0]
        if field not in params:
            raise BadRequest(f"'{field}' is not a parameter of this modifier")
        if len(parts) == 2:
            if not isinstance(params[field], list):
                raise BadRequest("Only a geometric vector supports indexed components")
            if not parts[1].isdigit():
                raise BadRequest("Modifier vector component must be a nonnegative index")
            idx = integer(int(parts[1]), "vector component", 0, len(params[field]) - 1)
            params[field] = [*params[field]]
            params[field][idx] = number(value, key, -1e9, 1e9)
        elif len(parts) == 1:
            old = params[field]
            if type(old) is int:
                params[field] = integer(value, field, 1, 256)
            elif isinstance(old, (int, float)):
                val = number(value, field, -1e9, 1e9)
                params[field] = math.radians(val) if field == "angle" else val
            elif isinstance(old, str):
                params[field] = text(value, field, 60)
            else:
                raise BadRequest("This modifier parameter cannot be edited in Properties")
        else:
            raise BadRequest("Modifier parameter key has too many components")
        project.model.update_modifier(mid, parameters=params)
        report = next(item for item in project.model.evaluate_modifiers() if item["modifier_id"] == mid)
        if report["status"] != "ok" or report["result"] is None:
            raise BadRequest("The changed modifier produces invalid or empty geometry")
        return {"id": oid, "modifier_id": mid, "parameters": params}

    @staticmethod
    @command(_model_target("Array elements"))
    def model__array(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Repeat elements and keep the pattern (an ``array`` element that regenerates its copies). ``count`` is the number of items including the originals.
        Rectangular (``mode`` "grid", or "linear"): ``axes`` is up to three of {count, spacing, direction ("x", "y", "z", a vector or an angle in plan)} or
        {count, step [dx, dy, dz]}; or ``dimension`` "X", "Y", "Z", "XY", "XYZ" … with ``counts`` and ``spacings``; or the one-axis form ``count`` + ``step``.
        Radial: ``centre`` and ``angle`` in degrees. Lengths are in drawing units. ``linked`` (default true) makes the copies follow the source when it changes.
        ``persistent`` false makes plain copies with no array to edit."""
        ids = p.get("ids")
        if not isinstance(ids, list) or not ids or len(ids) > 500:
            raise BadRequest("ids must be a list of 1 to 500 elements")
        spec = AY.parse(p, MM_PER[project.manifest["unit"]] / 1000.0)
        sources = [text(i, "id", 80) for i in ids]
        result = AY.make(project, sources, spec)
        if p.get("persistent") is False:
            AY.release(project, result["array"])
            result["array"] = None
            # Plain copies keep the structure the originals have among themselves: a copied linked set follows its own copied parent, a copied group is a group.
            sources = [oid for oid in dict.fromkeys(sources) if not (E.category(project, oid) in E.OPENINGS and E.m(E.meta_of(project, oid), "host") in sources)]
            made, structure = result["ids"], {"links": 0, "groups": []}
            for at in range(0, len(made), max(len(sources), 1)):
                done = RS.clone_structure(project, dict(zip(sources, made[at:at + len(sources)])))
                structure = {"links": structure["links"] + done["links"], "groups": structure["groups"] + done["groups"]}
            if structure["links"] or structure["groups"]:
                result["structure"] = structure
        return result

    @staticmethod
    @command(_model_target("Mirror elements"))
    def model__mirror(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Mirror elements across the vertical plane through the plan line ``p1`` → ``p2`` (drawing units). ``copy`` (default true) makes mirrored copies and
        keeps the originals; false reflects the elements themselves (and the elements that follow them). Each element is mirrored by its own meaning (a wall's
        doors and windows go with it and keep their hinge sides, a roof keeps its slope) and is refused, and left as it was, when its mirror image would be a
        different shape. ``scope`` "member" mirrors the selected elements only, not the rest of their group."""
        from . import mirroring as MR
        ids = p.get("ids")
        if not isinstance(ids, list) or not ids:
            raise BadRequest("ids must be a list of elements")
        f = MM_PER[project.manifest["unit"]] / 1000.0
        a, b = (_point(p.get("p1"), "p1"), _point(p.get("p2"), "p2"))
        return MR.mirror(project, [text(i, "id", 80) for i in ids], (a[0] * f, a[1] * f), (b[0] * f, b[1] * f), keep=p.get("copy", True) is not False,
                         groups=p.get("scope") != "member")

    @staticmethod
    @command(_model_target("Edit array"))
    def model__set_array(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Change an array: any of ``axes`` / ``dimension`` + ``counts`` + ``spacings`` / ``count`` (one axis, or radial), ``centre``, ``angle``, ``linked``
        (turning it on makes the copies follow the source again). The copies are regenerated; those a person has edited are left alone."""
        rid = text(p.get("id"), "id", 80)
        meta = AY.require(project, rid)
        spec = AY.parse(p, MM_PER[project.manifest["unit"]] / 1000.0, AY.spec_of(meta))
        return AY.set_parameters(project, rid, spec)

    @staticmethod
    @command(_model_target("Release array"))
    def model__release_array(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Dissolve an array (``id``, or any item of it) and keep every item as an ordinary element."""
        oid = text(p.get("id"), "id", 80)
        if not E.alive(project, oid):
            raise NotFound(f"Element {oid} does not exist")
        rid = oid if E.category(project, oid) == "array" else AY.of(project, oid)
        if rid is None:
            raise BadRequest("That is not an array, and not an item of one")
        return AY.release(project, rid)

    @staticmethod
    @command(_model_target("Make array item independent"))
    def model__detach_array_item(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Let one item of an array go its own way: it stays as it is, and the array no longer changes it (it keeps its place in the pattern)."""
        oid = text(p.get("id"), "id", 80)
        if not E.alive(project, oid):
            raise NotFound(f"Element {oid} does not exist")
        return {"array": AY.make_independent(project, oid)}

    @staticmethod
    @command(_model_target("Add room"))
    def model__add_room(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """A room on a level: ``points`` are its outline in drawing units. It has no solid; its area comes from the outline."""
        from . import rooms as R
        return {"id": R.add_room(project, p, MM_PER[project.manifest["unit"]] / 1000.0)}

    @staticmethod
    @command(_model_target("Add gutters"))
    def model__add_gutters(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Gutters on the eaves of a roof (``roof``; ``edges`` picks outline edges, default every eave). Edges that follow one another become one run
        with mitred corners (``connect`` false keeps them apart; ``run`` is a gutter id to add to an existing run). Each run falls towards ``fall_to``
        (end, start, middle or corners) and gets a downpipe at each low point unless ``downpipe`` is false. ``gutter`` is the type: half_round, ogee, box
        or fascia; width, depth, thickness, fall (mm/m), material, rainfall, gap (mm out from the eave line), drop (mm below the eave), ext_start,
        ext_end (mm, free ends only) and end_start, end_end (cap or open) are optional. ``model.preview_gutters`` shows what a request would make."""
        made = GU.add_gutters(project, p, MM_PER[project.manifest["unit"]] / 1000.0)
        return {"ids": made, "gutters": [i for i in made if E.category(project, i) == "gutter"]}

    @staticmethod
    @command(_model_target("Add curtain wall"))
    def model__add_curtainwall(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """A curtain wall on the plan line ``start`` to ``end`` of ``level`` (``height``, ``base_offset`` mm). The field is divided by ``v_mode`` / ``h_mode``
        (centre = hart-op-hart, max, min, count) with ``v_value`` / ``h_value`` (mm, or a number of members for count) and ``v_align`` / ``h_align``; the frame by
        ``frame_material`` (Aluminium, Steel, Timber), ``frame_profile`` (a Stabalux library id, which fixes the width and depth), ``frame_width``, ``frame_depth``,
        ``corner_radius`` (mm) and ``join`` (mullions, transoms, mitre); the panels by ``panel_type`` (Window, Opaque panel), ``panel_material``, ``panel_thickness`` and
        ``panel_offset`` (mm). ``door_type`` (Single Flush Door, Double Door, Sliding Door), ``door_hinge`` and ``door_swing`` are what a field turned into a door starts with."""
        made = CW.add_curtainwalls(project, p, MM_PER[project.manifest["unit"]] / 1000.0)
        return {"id": made[0], "ids": made}

    @staticmethod
    @command(_model_target("Set curtain wall corner"))
    def model__set_curtainwall_corner(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """The corner where the ``end`` (start or end) of curtain wall ``id`` meets another curtain wall: ``type`` L, quad, trapezoid, V or auto, and its sizes in
        mm (``depth_a``/``depth_b`` for quad, ``leg`` for trapezoid, ``leg_a``/``leg_b``/``thickness`` for L and V). Refused when the corner cannot be built at the angle."""
        oid = text(p.get("id"), "id", 80)
        if not E.alive(project, oid) or E.category(project, oid) != "curtainwall":
            raise NotFound(f"Curtain wall {oid} does not exist")
        values = {k: p[k] for k in ("type", "depth_a", "depth_b", "leg", "leg_a", "leg_b", "thickness") if p.get(k) is not None}
        return {"id": oid, **CW.set_corner(project, oid, text(p.get("end"), "end", 10), values)}

    @staticmethod
    @command(_model_target("Edit curtain wall members"))
    def model__curtainwall_line(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Remove, restore or add one member of a curtain wall: ``id``, ``direction`` (v mullions, h transoms), ``action`` (remove, restore, add) and the member's
        ``index`` (as listed in its Properties) or, for add, ``at`` mm from the wall's start (v) or base (h)."""
        oid = text(p.get("id"), "id", 80)
        if not E.alive(project, oid) or E.category(project, oid) != "curtainwall":
            raise NotFound(f"Curtain wall {oid} does not exist")
        CW.line_edit(project, oid, str(p.get("direction")), str(p.get("action")), index=p.get("index"), at=p.get("at"))
        E.regenerate(project, oid)
        return {"id": oid}

    @staticmethod
    @command(_model_target("Edit curtain wall panel"))
    def model__curtainwall_panel(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Change one field of a curtain wall: ``id``, ``col`` and ``row`` (0-based, row 0 at the bottom), then ``field`` (type, material, thickness, offset, door_type,
        hinge, swing, slide, opening_angle, or reset) and its ``value``. A field becomes a door with ``field`` type and ``value`` Door."""
        oid = text(p.get("id"), "id", 80)
        if not E.alive(project, oid) or E.category(project, oid) != "curtainwall":
            raise NotFound(f"Curtain wall {oid} does not exist")
        key, field = CW._cell_key(project, oid, f"panel:{int(p.get('col', -1))}:{int(p.get('row', -1))}:{p.get('field')}")
        CW.set_panel_field(project, oid, key, field, p.get("value"))
        E.regenerate(project, oid)
        return {"id": oid}

    @staticmethod
    @command(_model_target("Add foundation"))
    def model__add_foundation(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """A foundation of ``kind``: poer (pad: ``point`` or a column in ``support``; ``width``, ``length``, ``height`` mm; ``shape`` rect or round), strook (strip:
        a wall in ``support``, or ``start`` and ``end``; ``width``, ``height``, ``offset`` mm), funderingsbalk (beam between the two columns in ``support``, or
        ``start`` and ``end``), plaat (raft) or vloer (ground-bearing slab: ``points`` and ``thickness``, with ``above`` and ``below`` layers of
        ``{name, material, thickness (mm), conductivity (W/m·K)}``). ``top`` (m above the level) defaults to the base of what it stands on. Reinforcement is
        declared (``bars``, ``cover``, ``concrete_class``, ``steel``), never designed."""
        to_m = MM_PER[project.manifest["unit"]] / 1000.0
        if p.get("kind") == "strook" and isinstance(p.get("support"), (list, tuple)) and len(p["support"]) > 1:         # several walls: a strip under each, cut to each other where they meet
            made = FD.add_under(project, {**{k: v for k, v in p.items() if k not in ("support", "kind")}, "supports": p["support"]}, to_m)
            return {"id": made[0], "ids": made, "floors": FD.reconcile_floors(project)}
        oid = FD.add_foundation(project, p, to_m)
        return {"id": oid, "ids": [oid], "floors": FD.reconcile_floors(project)}

    @staticmethod
    @command(_model_target("Add foundations under supports"))
    def model__add_foundations_under(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """A strip under each wall and a pad under each column in ``supports``, with the same sizes (``width``, ``height`` mm, ``top``, ...); all or none."""
        made = FD.add_under(project, p, MM_PER[project.manifest["unit"]] / 1000.0)
        return {"ids": made, "floors": FD.reconcile_floors(project)}

    @staticmethod
    @command(_model_target("Edit foundation"))
    def model__set_foundation_data(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Replace the layers (``above``, ``below``) and/or reinforcement (``bars``, ``cover``, ``concrete_class``, ``steel``) of the foundation ``id``."""
        FD.set_data(project, text(p.get("id"), "id", 80), p)
        return {"id": p["id"]}

    @staticmethod
    @command(_model_target("Add downpipe"))
    def model__add_downpipe(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """A downpipe under ``gutter``, ``offset`` m along it, of ``diameter`` mm, down to ``bottom`` (m, default a little above the lowest level)."""
        return {"id": GU.add_downpipe(project, p, MM_PER[project.manifest["unit"]] / 1000.0)}

    @staticmethod
    @command(_model_target("Add drain"))
    def model__add_drain(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """A ground drain: ``kind`` gully (point drain), channel (linear channel drain) or inlet (downpipe ground inlet), on ``level`` at ``point`` (or
        ``start``/``end`` for a channel; or under a ``downpipe`` for an inlet). It stands in the floor under it (``floor``: auto, an id or none) and cuts
        that floor's opening; sizes in mm (``width``, ``diameter``, ``depth``, ``outlet_diameter`` ...)."""
        return {"id": GU.add_drain(project, p, MM_PER[project.manifest["unit"]] / 1000.0)}

    @staticmethod
    @command(_model_target("Edit downpipe components"))
    def model__edit_downpipe(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Change the assembly of the downpipe ``id``: ``action`` add (``kind``: pipe, offset_bend, elbow, shoe, y_branch, hopper; optional ``index``),
        remove / replace (``kind``) / move (``index``) / split the ``component``, or set its ``field`` to ``value`` (mm, degrees). Connectors are made
        wherever two downpipe sections meet. The whole assembly is checked first; a change that cannot be built changes nothing."""
        index = p.get("index")
        return GU.edit_components(project, text(p.get("id"), "id", 80), text(p.get("action"), "action", 20), component=p.get("component"),
                                  kind=p.get("kind"), index=int(index) if index is not None else None, field=p.get("field"), value=p.get("value"))

    # -- procedural groups -----------------------------------------------------------------------------------------------------
    @staticmethod
    @command(_model_target("Generate facade"))
    def procedural__facade(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Panels on a wall (``wall``; ``panel_width``, ``panel_height``, ``joint``, ``thickness``, ``offset``, ``opening_margin`` in mm; ``side``), cut around its openings."""
        return PG.add_facade(project, p)

    @staticmethod
    @command(_model_target("Generate window lights"))
    def procedural__lights(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Glass panes and mullions inside a window (``opening``): ``panels`` (1-12), ``frame``, ``mullion``, ``glass_thickness``, ``mullion_depth``, ``offset`` in mm.
        The panes follow the window; a combination that leaves a negative or sliver glazing region is refused."""
        return PG.add_lights(project, p)

    @staticmethod
    @command(_model_target("Generate structural frame"))
    def procedural__frame(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Columns and beams on a grid: ``level``, ``origin`` and bay spacings ``bays_x`` / ``bays_y`` (drawing units), ``column`` and ``beam`` sections (mm)."""
        return PG.add_frame(project, p, MM_PER[project.manifest["unit"]] / 1000.0)

    @staticmethod
    @command(_model_target("Edit generated group"))
    def procedural__update(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        return PG.update(project, p, MM_PER[project.manifest["unit"]] / 1000.0)

    @staticmethod
    @command(_model_target("Regenerate group"))
    def procedural__regenerate(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        return PG.regenerate(project, p.get("id"))

    @staticmethod
    @command(_model_target("Delete generated group"))
    def procedural__delete(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        return {"removed": PG.delete(project, p.get("id"), boolean(p.get("keep_elements", False), "keep_elements"))}

    @staticmethod
    @command(_model_target("Design stair"))
    def model__design_stair(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """A stair from a design: the riser count and tread follow from the rise and the rules (``rules`` in mm; defaults are not a building code); long
        stairs become equal flights in a line with landings. Refused, with the reason, when no stair fits."""
        return SR.design_stair(project, p, MM_PER[project.manifest["unit"]] / 1000.0)

    @staticmethod
    @command(_model_target("Add stair"))
    def model__add_stair(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """A straight stair from ``level`` to ``top_level`` (default: the next level up) along the line start → end (drawing units)."""
        return {"id": SR.add_stair(project, p, MM_PER[project.manifest["unit"]] / 1000.0)}

    @staticmethod
    @command(_model_target("Add reference line"))
    def model__add_reference_line(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        from .reference_lines import update
        scale = MM_PER[project.manifest["unit"]] / 1000
        if p.get("view"):
            fr = D.frame_of(project.view(p["view"]))
            p = dict(p)
            for k in ("start", "end"):
                if k not in p:
                    continue
                u, v = _point(p.get(k), k)
                p[k] = [fr.ox / scale + fr.ux*u, fr.oy / scale + fr.uy*u, v]
            p["orientation"] = [fr.fx, fr.fy, 0]
        return update(project, p, scale)

    @staticmethod
    @command(_model_target("Add reference polyline"))
    def model__add_reference_polyline(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        from .reference_lines import polyline
        return polyline(project, p, MM_PER[project.manifest["unit"]] / 1000)

    @staticmethod
    @command(_model_target("Add reference arc"))
    def model__add_reference_arc(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        from .reference_lines import arc
        return arc(project, p, MM_PER[project.manifest["unit"]] / 1000)

    @staticmethod
    @command(_model_target("Place on reference plane"))
    def model__place_on_reference(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        from .reference_lines import place_on_plane
        return place_on_plane(project, p, MM_PER[project.manifest["unit"]] / 1000)

    @staticmethod
    @command(_model_target("Detach from reference plane"))
    def model__detach_reference(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        oid = text(p.get("id"), "id", 80)
        if not project.manifest.get("reference_hosts", {}).pop(oid, None):
            raise BadRequest("Select an element hosted on a reference plane")
        return {"id": oid}

    @staticmethod
    @command(_model_target("Edit reference line"))
    def model__set_reference_line(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        from .reference_lines import update
        return update(project, p, MM_PER[project.manifest["unit"]] / 1000, text(p.get("id"), "id", 80))

    @staticmethod
    @command(_model_target("Add grid"))
    def model__add_grid(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """A named grid line between two points (drawing units); it is shown on every floor plan."""
        return {"id": DT.add_grid(project, p, MM_PER[project.manifest["unit"]] / 1000.0)}

    @staticmethod
    @command(_model_target("Edit grid"))
    def model__set_grid(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Change a grid line in one step: ``start`` / ``end`` (drawing units), or ``length`` (drawing units) and ``angle`` (degrees) from its start
        (``hold`` "end" or "middle" keeps that point), ``label``, ``bubble`` (start, end, both, none). Every view shows the change."""
        oid = text(p.get("id"), "id", 80)
        if not E.alive(project, oid):
            raise NotFound(f"Element {oid} does not exist")
        DT.edit_grid(project, oid, p, MM_PER[project.manifest["unit"]] / 1000.0)
        return {"id": oid}

    # -- levels --------------------------------------------------------------------------------------------------------------
    @staticmethod
    @command(_model_target("Add level"))
    def level__add(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        return DT.add_level(project, p, lambda name: SDRWDocument.new(name, unit=project.manifest["unit"]))

    @staticmethod
    @command(_model_target("Edit level"))
    def level__set(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        return DT.set_level(project, p)

    @staticmethod
    @command(_model_target("Delete level"))
    def level__delete(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        return DT.delete_level(project, p)

    # -- drawing constraints ---------------------------------------------------------------------------------------------------
    @staticmethod
    @command(_drawing_target("Set constraints"))
    def draw__constraints_set(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Store the drawing's constraints (``constraints``: kind, entities, value); each reference must exist."""
        doc = project.drawing(p["drawing"])
        return {"constraints": len(doc.set_constraints(p.get("constraints") or []))}

    @staticmethod
    @command(_drawing_target("Solve constraints"))
    def draw__constraints_solve(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Move the constrained points and lines to satisfy the stored (or given) constraints, keeping ``fixed_ids`` where they are; all or nothing."""
        doc = project.drawing(p["drawing"])
        fixed = p.get("fixed_ids") or []
        if not isinstance(fixed, list) or len(fixed) > 500:
            raise BadRequest("fixed_ids must be a list of entity ids")
        sol = doc.solve_constraints(p.get("constraints"), fixed_ids=fixed, commit=True)
        return {"moved": sorted(sol.geometries), "iterations": sol.iterations, "max_residual": sol.max_residual, "converged": sol.converged}

    # -- scripts ---------------------------------------------------------------------------------------------------------------
    @staticmethod
    @command(_model_target("Add script"))
    def script__add(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Store a Python script (``name``, ``source``, declared ``inputs`` and ``outputs``) as version 1. Nothing runs."""
        return SC.add(project, p)

    @staticmethod
    @command(_model_target("Edit script"))
    def script__update(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Add the next version of a script; it starts unapproved."""
        return SC.update(project, p)

    @staticmethod
    @command(_model_target("Approve script"))
    def script__approve(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Approve one version by its source hash, so it may run where untrusted scripts are not sandboxed."""
        return SC.approve(project, p)

    @staticmethod
    @command(_model_target("Revoke script approval"))
    def script__revoke(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        return SC.revoke(project, p)

    @staticmethod
    @command(_model_target("Delete script"))
    def script__delete(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        SC.delete(project, p.get("id"))
        return {"removed": p.get("id")}

    @staticmethod
    @command(_model_target("Record script provenance"))
    def script__record(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Add the provenance of an applied script run (script, version, hash, seed, result hash) to the project; the hash must match a stored version."""
        record = p.get("record") or {}
        if not isinstance(record, Mapping):
            raise BadRequest("record must be an object")
        return SC.record_application(project, record)

    @staticmethod
    @command(_model_target("Apply script result"))
    def script__apply(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Write a previewed run's outputs into family or element parameters: all or none, one undo step, refused if the project moved on since the run."""
        return SC.apply(project, p)

    # -- families --------------------------------------------------------------------------------------------------------------
    @staticmethod
    @command(_model_target("Define family"))
    def family__define(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """A parametric family on SGEO's own family mechanism: ``shape`` (box, cylinder, sphere) and its ``parameters`` (lengths in mm)."""
        return {"id": FM.define(project, p)}

    @staticmethod
    @command(_model_target("Define family from template"))
    def family__from_template(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """A starter family from the report's worked examples (``template``: door, window or beam; optional ``name``). The result is an ordinary family."""
        return {"id": FT.define(project, p)}

    @staticmethod
    @command(_model_target("Edit family"))
    def family__update(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Change a family's name or parameters; every element made from it is regenerated, or the whole change is refused."""
        return FM.update(project, p)

    @staticmethod
    @command(_model_target("Delete family"))
    def family__delete(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        FM.delete(project, p.get("id"))
        return {"removed": p.get("id")}

    @staticmethod
    @command(_model_target("Add family type"))
    def family__type_define(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Add a named type to a family: ``name`` and the ``values`` it fixes (lengths in mm); ``copy_from`` starts from another type."""
        return FM.type_define(project, p)

    @staticmethod
    @command(_model_target("Duplicate family type"))
    def family__type_duplicate(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        return FM.type_duplicate(project, p)

    @staticmethod
    @command(_model_target("Edit family type"))
    def family__type_update(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Change the ``values`` a type fixes; the elements that use it are rebuilt, or the whole change is refused."""
        return FM.type_update(project, p)

    @staticmethod
    @command(_model_target("Rename family type"))
    def family__type_rename(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        return FM.type_rename(project, p)

    @staticmethod
    @command(_model_target("Delete family type"))
    def family__type_delete(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Remove a type no element uses."""
        return FM.type_delete(project, p)

    @staticmethod
    @command(_model_target("Assign family type"))
    def family__assign_type(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Put an element (``id``) on a named ``type`` of its family (empty: the family defaults); its own overrides are kept."""
        oid = text(p.get("id"), "id", 80)
        if not E.alive(project, oid):
            raise NotFound(f"Element {oid} does not exist")
        FM.assign_type(project, oid, p.get("type"))
        return {"id": oid}

    @staticmethod
    @command(_model_target("Reset element values"))
    def family__reset_overrides(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Give an element's own parameter values back to its type (all of them, or only ``names``)."""
        oid = text(p.get("id"), "id", 80)
        if not E.alive(project, oid):
            raise NotFound(f"Element {oid} does not exist")
        return {"id": oid, "reset": FM.reset_overrides(project, oid, p.get("names"))}

    @staticmethod
    @command(_model_target("Place family"))
    def family__place(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Place an element of a family at ``point`` (drawing units) on ``level``; ``parameters`` override the family's values for this one."""
        return {"id": FM.place(project, p, MM_PER[project.manifest["unit"]] / 1000.0)}

    @staticmethod
    @command(_model_target("Rebuild model"))
    def model__rebuild(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Rebuild every element's geometry from its parameters. Refused, with the element named, if one no longer fits its level or host."""
        E.regenerate_all(project)
        return {"rebuilt": len(E.element_ids(project))}

    # -- reports -------------------------------------------------------------------------------------------------------------
    @staticmethod
    @command(_model_target("Make report"))
    def report__create(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Make a project report: an SLDC document of the project's details, schedules, sheets and model check, as they are now."""
        return RP.create(project, p)

    @staticmethod
    @command(_model_target("Delete report"))
    def report__delete(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        entry = RP.find(project, p.get("id"))
        for sheet in project.manifest["sheets"]:
            if any(vp.get("report_id") == entry["id"] for vp in sheet.get("viewports", [])):
                raise Conflict(f"The report '{entry['name']}' is placed on sheet {sheet['number']}", hint="Remove its viewport from the sheet first")
        RP.delete(project, p.get("id"))
        return {"removed": p.get("id")}

    # -- annotations tied to the model -------------------------------------------------------------------------------------------
    @staticmethod
    @command(_drawing_target("Tag element"))
    def draw__tag(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """A tag in a drawing that shows data of a model element (mark, name, type, size) and follows it when the model changes."""
        return AN.add_tag(project, p["drawing"], p, MM_PER[project.manifest["unit"]])

    @staticmethod
    @command(_drawing_target("Change tag"))
    def draw__tag_field(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        AN.set_field(project, p["drawing"], text(p.get("id"), "id", 80), text(p.get("field"), "field", 20))
        return {"id": p.get("id")}

    # -- import --------------------------------------------------------------------------------------------------------------
    @staticmethod
    @command(_model_target("Import into model"))
    def model__import(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Add the objects of an SGEO, GLB, STL, OBJ or IFC file (``data`` is base64) to the model. ``unit`` is the file's length unit where the
        format does not say (STL, OBJ). The conversion report comes back with the count."""
        fmt = text(p.get("format"), "format", 8).lower()
        name = text(p.get("name") or "Imported file", "name", 120)
        return IO.import_model(project, fmt, IO.decode(p.get("data")), name=name, unit=choice_of(p.get("unit") or "mm", tuple(IO.UNIT_M), "unit"))

    @staticmethod
    @command(_drawing_target("Import into drawing"))
    def draw__import(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Add the entities of an SDRW, SVG or DXF file (``data`` is base64) to a drawing, converted from the file's unit to the drawing's."""
        fmt = text(p.get("format"), "format", 8).lower()
        doc = project.drawing(p["drawing"])
        name = text(p.get("name") or "Imported file", "name", 120)
        unit = text(p["unit"], "unit", 8) if p.get("unit") else None        # without one the file's own declaration applies
        return IO.import_drawing(doc, fmt, IO.decode(p.get("data")), name=name, unit=unit)

    # -- animation ---------------------------------------------------------------------------------------------------------
    @staticmethod
    @command(_model_target("Edit animation"))
    def anim__edit(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """One edit of the model's animation, carried out by the SLAI Animation Agent (``operation`` is one of its edit operations,
        ``payload`` its arguments). It is a project command like any other: one revision, undoable, and rolled back if the agent or SGEO refuses."""
        operation = text(p.get("operation"), "operation", 40)
        payload = p.get("payload", {})
        if not isinstance(payload, dict):
            raise BadRequest("payload must be an object")
        allowed = AB.edit_operations(AB.BRIDGE)
        if not allowed:
            raise BadRequest("The SLAI Animation Agent is not available, so the animation cannot be edited", details={"reason": AB.BRIDGE.reason})
        if operation not in allowed:
            raise BadRequest(f"'{operation}' is not an animation edit", details={"operations": allowed})
        result = AB.BRIDGE.request(project.model, operation, payload)
        return {"operation": operation, "scene_revision": result.get("revision")}

    # -- animation: authoring ----------------------------------------------------------------------------------------------
    # Each command reads the model's animation, changes it with ``animation_authoring`` and hands the whole document to the Animation Agent
    # (``set_animation_v2``), which has SGEO validate and commit it. One command is one revision and one undo step.
    @staticmethod
    @command(_model_target("Set key"))
    def anim__key(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """A key for one property of one element at a time (a key already at that frame is replaced). ``value`` is in UI units: metres for
        ``translation`` and ``scale`` factors (three numbers), degrees for ``turn``, true / false for ``visibility``."""
        prop = choice_of(p.get("property"), AA.PROPERTIES, "property")
        oid = project._animatable(p.get("id"))
        spec, fps = project._authoring_spec(True)
        notes = AA.set_key(spec, oid, prop, _finite(p.get("time"), "time"), AA.spec_value(prop, p.get("value")), fps=fps,
                           interpolation=choice_of(p.get("interpolation") or "smooth", AA.INTERPOLATIONS, "interpolation"))
        project._commit_animation(spec)
        return {"notes": notes}

    @staticmethod
    @command(_model_target("Set pose"))
    def anim__pose(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Keys for several properties of one element at one time, in one step (what the Pose panel and dragging in the 3D view do)."""
        oid = project._animatable(p.get("id"))
        values = p.get("values")
        if not isinstance(values, dict) or not values:
            raise BadRequest("values must name at least one property")
        spec, fps = project._authoring_spec(True)
        notes: list[str] = []
        for prop in values:
            choice_of(prop, AA.PROPERTIES, "property")
        for prop, value in values.items():
            notes += AA.set_key(spec, oid, prop, _finite(p.get("time"), "time"), AA.spec_value(prop, value), fps=fps,
                                interpolation=choice_of(p.get("interpolation") or "smooth", AA.INTERPOLATIONS, "interpolation"))
        project._commit_animation(spec)
        return {"notes": notes}

    @staticmethod
    @command(_model_target("Delete key"))
    def anim__delete_key(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        prop = choice_of(p.get("property"), AA.PROPERTIES, "property")
        spec, fps = project._authoring_spec(False)
        if not AA.delete_key(spec, text(p.get("id"), "id", 80), prop, _finite(p.get("time"), "time"), fps=fps):
            raise NotFound("There is no key there")
        project._commit_animation(spec)
        return {}

    @staticmethod
    @command(_model_target("Move key"))
    def anim__move_key(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        prop = choice_of(p.get("property"), AA.PROPERTIES, "property")
        spec, fps = project._authoring_spec(False)
        to = AA.move_key(spec, text(p.get("id"), "id", 80), prop, _finite(p.get("time"), "time"), _finite(p.get("to"), "to"), fps=fps)
        project._commit_animation(spec)
        return {"time": to}

    @staticmethod
    @command(_model_target("Change interpolation"))
    def anim__interpolation(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        prop = choice_of(p.get("property"), AA.PROPERTIES, "property")
        spec, _ = project._authoring_spec(False)
        AA.set_interpolation(spec, text(p.get("id"), "id", 80), prop, choice_of(p.get("interpolation"), AA.INTERPOLATIONS, "interpolation"))
        project._commit_animation(spec)
        return {}

    @staticmethod
    @command(_model_target("Delete track"))
    def anim__delete_track(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        prop = choice_of(p.get("property"), AA.PROPERTIES, "property")
        spec, _ = project._authoring_spec(False)
        AA.delete_track(spec, text(p.get("id"), "id", 80), prop)
        project._commit_animation(spec)
        return {}

    @staticmethod
    @command(_model_target("Add marker"))
    def anim__marker(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        spec, fps = project._authoring_spec(True)
        mid = AA.add_marker(spec, _finite(p.get("time"), "time"), text(p.get("name") or "Marker", "name", 80), fps=fps)
        project._commit_animation(spec)
        return {"id": mid}

    @staticmethod
    @command(_model_target("Delete marker"))
    def anim__delete_marker(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        spec, _ = project._authoring_spec(False)
        AA.delete_marker(spec, text(p.get("marker"), "marker", 80))
        project._commit_animation(spec)
        return {}

    @staticmethod
    @command(_model_target("Animation preset"))
    def anim__preset(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """A common motion in one step: slide, spin, grow, appear or disappear between ``start`` and ``end`` seconds."""
        oid = project._animatable(p.get("id"))
        spec, fps = project._authoring_spec(True)
        start = AA.frame_time(_finite(p.get("start", 0.0), "start"), fps, spec["duration"])
        end = AA.frame_time(_finite(p.get("end", spec["duration"]), "end"), fps, spec["duration"])
        params = p.get("params") or {}
        if not isinstance(params, dict):
            raise BadRequest("params must be an object")
        notes = AA.apply_preset(spec, oid, choice_of(p.get("kind"), tuple(AA.PRESETS), "kind"), params, fps=fps, start=start, end=end)
        project._commit_animation(spec)
        return {"notes": notes}

    @staticmethod
    @command(_model_target("Swing door"))
    def anim__swing_door(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Open a single-leaf door on its hinge between ``start`` and ``end`` seconds: the direction comes from the door's hinge and swing side, and the leaf is swept
        against the other elements at its height first (an overlap of ``tolerance_mm``, 5 by default, is not counted). Refused if it would hit something before
        ``degrees`` unless ``allow_obstructed`` is true."""
        oid = project._animatable(p.get("id"))
        plan = DS.plan(project, oid, p.get("degrees"), tolerance_mm=p.get("tolerance_mm", DS.PENETRATION * 1000))
        if plan["obstructions"] and not p.get("allow_obstructed"):
            raise Conflict(f"The door would hit {', '.join(plan['obstructions'])} after opening {abs(plan['clear_to_degrees']):g} of {plan['requested_degrees']:g} degrees",
                           hint="Ask for a smaller angle, move the obstruction, or pass allow_obstructed to animate it anyway")
        spec, fps = project._authoring_spec(True)
        start = AA.frame_time(_finite(p.get("start", 0.0), "start"), fps, spec["duration"])
        end = AA.frame_time(_finite(p.get("end", spec["duration"]), "end"), fps, spec["duration"])
        notes = AA.apply_preset(spec, oid, "spin", {"degrees": plan["turn_degrees"]}, fps=fps, start=start, end=end)
        project._commit_animation(spec)
        return {**plan, "notes": notes}

    @staticmethod
    @command(_model_target("Motion law"))
    def anim__law(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """A motion written as a law of time, authored as keys and measured against the law: ``kind`` 'linear' (``velocity`` m/s as three numbers, optional ``offset``, so x(t) = x0 + v t)
        or 'sinusoid' (``amplitude`` and ``offset`` in degrees, ``period`` in seconds, so theta(t) = theta0 + A sin(2 pi t / period), a turn about the vertical axis), between ``start`` and
        ``end`` seconds. Refused if the evaluated animation differs from the law by more than ``tolerance`` (metres / degrees). Kinematic only."""
        return ML.apply(project, project._animatable(p.get("id")), p)

    @staticmethod
    @command(_model_target("Add model constraint"))
    def model__constraint_add(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Constrain the plan geometry of walls, beams and columns: ``kind`` (coincident, distance, fixed, parallel, perpendicular, equal_length, angle, horizontal, vertical,
        point_on_line), ``refs`` (each ``{element, part}``, ``part`` being 'start' or 'end' for a wall or beam end) and ``value`` (mm, degrees) where the kind needs one."""
        return MC.add(project, p)

    @staticmethod
    @command(_model_target("Delete model constraint"))
    def model__constraint_delete(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        return MC.delete(project, p.get("id"))

    @staticmethod
    @command(_model_target("Solve model constraints"))
    def model__constraints_solve(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Move the constrained elements so the stored constraints hold, keeping the ``fixed`` elements; refused when they conflict or do not converge, and rolled back if the
        real elements, measured again, do not meet them."""
        return MC.solve(project, p)

    @staticmethod
    @command(_model_target("Resize door about its hinge"))
    def model__resize_door(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """A door's ``width`` (mm) changed keeping its hinge where it is in the world (``anchor``: 'hinge', the default) or its centre ('centre', what a plain width edit does).
        The leaf is rebuilt about the same hinge axis, so a swing animation stays on its pivot; the swept-leaf clearance is not re-checked (run anim.swing_door again)."""
        return DS.resize_hinged(project, project._animatable(p.get("id")), p.get("width"), p.get("anchor", "hinge"))

    @staticmethod
    @command(_model_target("Animation settings"))
    def anim__settings(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Frame rate and loop (kept in the project manifest) and the length of the animation (kept in the SGEO animation)."""
        settings = dict(project.manifest.get("animation") or {})
        if p.get("fps") is not None:
            fps = p["fps"]
            if isinstance(fps, bool) or not isinstance(fps, int) or not AA.FPS_RANGE[0] <= fps <= AA.FPS_RANGE[1]:
                raise BadRequest(f"fps must be a whole number from {AA.FPS_RANGE[0]} to {AA.FPS_RANGE[1]}")
            settings["fps"] = fps
        if p.get("loop") is not None:
            settings["loop"] = boolean(p["loop"], "loop")
        if p.get("duration") is not None:
            duration = number(p["duration"], "duration", 0.1, 3600.0)
            settings["duration"] = duration
            spec = project.model.animation()
            if spec is not None:
                spec = AA.clean_spec(spec)
                spec["duration"] = duration
                last = max((k["time"] for t in spec["tracks"] for k in t["keyframes"]), default=0.0)
                if duration < last - 1e-9:
                    raise BadRequest(f"The animation cannot be shorter than its last key ({last:g} s)", hint="Move or delete the later keys first")
                project._commit_animation(spec)
        project.manifest["animation"] = settings
        return {"settings": project.animation_settings()}

    # -- project properties ------------------------------------------------------------------------------------------------
    @staticmethod
    @command(_model_target("Edit project properties"))
    def project__set(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """The project's name and description (the unit is fixed once drawings exist in it)."""
        if not any(k in p for k in ("name", "description", "client", "number")):
            raise BadRequest("Nothing to change: give a name, a description, a client or a project number")
        for key, limit in (("client", 80), ("number", 40)):
            if key in p:
                project.manifest[key] = text(p[key], key, limit, empty=True)                 # printed in every sheet's title block
        if "name" in p:
            project.manifest["name"] = text(p["name"], "name", 80)
        if "description" in p:
            project.manifest["description"] = text(p["description"], "description", 2000, empty=True, multiline=True)
        return {"name": project.name}

    # -- project structure -------------------------------------------------------------------------------------------------
    # -- documentation views -----------------------------------------------------------------------------------------------
    @staticmethod
    @command(_model_target("Add section"))
    def view__add_section(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """A section along the line a → b (drawing units), looking to the left of that line, ``depth`` beyond it."""
        to_m = MM_PER[project.manifest["unit"]] / 1000.0
        a, b = _point(p.get("a"), "a"), _point(p.get("b"), "b")
        if math.hypot(b[0] - a[0], b[1] - a[1]) * to_m < 0.01:
            raise BadRequest("A section line needs two points at least 10 mm apart")
        depth = number(p["depth"], "depth", 1e-6, 1e9) * to_m if p.get("depth") is not None else D.SECTION_DEPTH
        name = text(p["name"], "name", 80) if p.get("name") else _next_section_name(project)
        _unique_view_name(project, name)
        vid = new_id()
        project.manifest["views"].append({"id": vid, "kind": "section", "name": name, "a": [a[0] * to_m, a[1] * to_m], "b": [b[0] * to_m, b[1] * to_m], "depth": depth})
        project.drawings[vid] = SDRWDocument.new(name, unit=project.manifest["unit"])
        return {"id": vid, "name": name}

    @staticmethod
    @command(_model_target("Add elevation"))
    def view__add_elevation(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        side = choice_of(p.get("side"), tuple(D.SIDES), "side")
        if any(v["kind"] == "elevation" and v["side"] == side for v in project.manifest["views"]):
            raise Conflict(f"The {side} elevation already exists")
        name = side.title()
        _unique_view_name(project, name)
        vid = new_id()
        project.manifest["views"].append({"id": vid, "kind": "elevation", "name": name, "side": side})
        project.drawings[vid] = SDRWDocument.new(name, unit=project.manifest["unit"])
        return {"id": vid, "name": name}

    @staticmethod
    @command(_model_target("Add schedule"))
    def view__add_schedule(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        category = choice_of(p.get("category"), tuple(D.SCHEDULES), "category")
        if any(v["kind"] == "schedule" and v["category"] == category for v in project.manifest["views"]):
            raise Conflict(f"The {D.SCHEDULES[category]['title'].lower()} already exists")
        name = D.SCHEDULES[category]["title"]
        _unique_view_name(project, name)
        vid = new_id()
        project.manifest["views"].append({"id": vid, "kind": "schedule", "name": name, "category": category})
        return {"id": vid, "name": name}

    @staticmethod
    @command(_model_target("New 3D view"))
    def view__add_3d(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Another 3D view of the same model. It starts with the visualization of the view it is made from (the first 3D view unless ``source`` names one) and
        keeps its own from then on: each 3D view has its own mode, shadows and sun."""
        views = project.manifest["views"]
        source = project.view(text(p["source"], "source", 80)) if p.get("source") else next((v for v in views if v["kind"] == "3d"), None)
        if source is not None and source["kind"] != "3d":
            raise BadRequest(f"'{source['name']}' is not a 3D view")
        taken = {v["name"].lower() for v in views}
        name = text(p["name"], "name", 80) if p.get("name") else next(f"3D View {n}" for n in range(2, 10_000) if f"3d view {n}" not in taken)
        _unique_view_name(project, name)
        vid = new_id()
        views.append({"id": vid, "kind": "3d", "name": name, "visual": VZ.normalise(source.get("visual") if source else None)})
        return {"id": vid, "name": name}

    @staticmethod
    @command(_model_target("Schedule custom columns and filters"))
    def view__set_schedule(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        view = _editable_view(project, p.get("id"))
        if view["kind"] != "schedule" or view["category"] == "family" or D.SCHEDULES[view["category"]].get("summary"):
            raise BadRequest("Custom filters apply to category schedules")
        key = choice_of(p.get("key"), ("custom_columns", "custom_filters", "hidden_columns"), "schedule setting")
        raw = p.get("value")
        if key == "hidden_columns":
            known = {c["key"] for c in D.COLUMNS[view["category"]]} | {"*empty*"}
            names = [s.strip() for s in (raw if isinstance(raw, list) else str(raw or "").split(",")) if str(s).strip()]
            if any(n not in known for n in names):
                raise BadRequest("Name columns of this schedule by key, or '*empty*' for every empty column", details={"columns": sorted(known)})
            view[key] = list(dict.fromkeys(names))
        elif key == "custom_columns":
            names = [s.strip() for s in str(raw or "").split(",") if s.strip()]
            if len(names) > 20 or len(set(names)) != len(names) or any(not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,39}", n) for n in names):
                raise BadRequest("List up to 20 distinct custom property names, separated by commas")
            view[key] = names
        else:
            try:
                filters = json.loads(raw) if isinstance(raw, str) else raw
            except (TypeError, ValueError) as exc:
                raise BadRequest("Filters must be a JSON array of {name, op, value} objects") from exc
            if not isinstance(filters, list) or len(filters) > 20:
                raise BadRequest("Filters must be a list of at most 20 rules")
            for f in filters:
                if not isinstance(f, dict) or not isinstance(f.get("name"), str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,39}", f["name"]) or f.get("op") not in ("==", "!=", ">", ">=", "<", "<=", "contains") or not isinstance(f.get("value"), (str, int, float, bool)):
                    raise BadRequest("Each filter needs a custom property name, op (==, !=, >, >=, <, <=, contains), and a scalar value")
            view[key] = filters
        return {"id": view["id"], key: view[key]}

    @staticmethod
    @command(_model_target("Add family schedule"))
    def view__add_family_schedule(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """A schedule of one family: its typed parameters as columns, one row per placed instance, with the source of every value (instance, type, default or formula)."""
        return FS.add_view(project, p.get("family"))

    @staticmethod
    @command(_model_target("Rename view"))
    def view__rename(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        view = _editable_view(project, p.get("id"))
        name = text(p.get("name"), "name", 80)
        _unique_view_name(project, name, ignore=view["id"])
        view["name"] = name
        return {"id": view["id"]}

    @staticmethod
    @command(_model_target("Edit section"))
    def view__set_section(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        view = _editable_view(project, p.get("id"))
        if view["kind"] != "section":
            raise BadRequest("Only a section has a cut line and a depth")
        to_m = MM_PER[project.manifest["unit"]] / 1000.0
        if p.get("depth") is not None:
            view["depth"] = number(p["depth"], "depth", 0.01, 1e5)                      # metres: the panel shows metres
        for key in ("a", "b"):
            if p.get(key) is not None:
                x, y = _point(p[key], key)
                view[key] = [x * to_m, y * to_m]
        if p.get("angle") is not None:
            angle = math.radians(number(p["angle"], "section angle (degrees)", -36000, 36000))
            span = math.dist(view["a"], view["b"])
            cx = (view["a"][0] + view["b"][0]) / 2
            cy = (view["a"][1] + view["b"][1]) / 2
            vx, vy = math.cos(angle) * span / 2, math.sin(angle) * span / 2
            view["a"], view["b"] = [cx - vx, cy - vy], [cx + vx, cy + vy]
        if math.dist(view["a"], view["b"]) < 0.01:
            raise BadRequest("A section line needs two points at least 10 mm apart")
        return {"id": view["id"]}

    @staticmethod
    @command(_model_target("Open level plan"))
    def level__ensure_plan(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Create the missing plan of an existing level once, including legacy projects without a roof plan."""
        level = project.level(text(p.get("id"), "id", 80))
        existing = DT.plan_view(project, level["id"])
        if existing:
            return {"id": existing["id"], "name": existing["name"], "created": False}
        name = level["name"]
        taken = {v["name"].lower() for v in project.manifest["views"]}
        if name.lower() in taken:
            name += " (plan)"
        vid = new_id()
        project.manifest["views"].append({"id": vid, "kind": "plan", "name": name, "level_id": level["id"]})
        project.drawings[vid] = SDRWDocument.new(name, unit=project.manifest["unit"])
        return {"id": vid, "name": name, "created": True}

    @staticmethod
    @command(_model_target("Set plan cut plane"))
    def view__set_cut_plane(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        view = project.view(text(p.get("id"), "id", 80))
        if view["kind"] != "plan":
            raise BadRequest("Only a floor plan has a plan cut plane")
        key = choice_of(p.get("key"), ("cut_reference", "cut_offset", "range_top", "range_bottom", "range_depth", "range_depth_enabled"), "key")
        level_z = project.level(view["level_id"])["elevation"]
        if key == "range_depth_enabled":
            ref_z = project.level(view.get("cut_reference_level") or view["level_id"])["elevation"]
            try:
                current = VR.with_depth_enabled(VR.from_view(view, level_z=level_z, reference_z=ref_z), VR.parse_switch(p.get("value")))
            except VR.ViewRangeError as error:
                raise BadRequest(str(error), hint="Lower the view depth value (or raise the bottom) first, then turn the view depth on") from None
            if current.depth_enabled:
                view.pop("range_depth_enabled", None)                       # on is the default: a view that has it on stores nothing, exactly as before
            else:
                view["range_depth_enabled"] = False
        elif key == "cut_reference":
            reference = text(p.get("value"), "reference level", 80)
            project.level(reference)
            view["cut_reference_level"] = reference
            view["cut_offset"] = 0.0 if reference != view["level_id"] else 1.5
            ref_z = project.level(reference)["elevation"]
            current = VR.from_view(view, level_z=level_z, reference_z=ref_z)
        else:
            ref_z = project.level(view.get("cut_reference_level") or view["level_id"])["elevation"]
            value = number(p.get("value"), f"{key} (mm)", -1000000, 1000000) / 1000.0
            try:
                current = VR.with_change(VR.from_view(view, level_z=level_z, reference_z=ref_z), key, value)
            except VR.ViewRangeError as error:
                raise BadRequest(str(error), hint="The view range must satisfy depth ≤ bottom ≤ cut plane ≤ top") from None
            view[key] = value
        # The whole range is checked after every change, while command rollback still protects the project, so an impossible range never reaches a viewport.
        try:
            current.validate()
        except VR.ViewRangeError as error:
            raise BadRequest(str(error), hint="The view range must satisfy depth ≤ bottom ≤ cut plane ≤ top") from None
        return {"id": view["id"], "reference": view.get("cut_reference_level") or view["level_id"], "offset": view.get("cut_offset", 1.5), "view_range": current.describe()}

    @staticmethod
    @command(_model_target("3D visualization"))
    def view__set_visual(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """How a 3D view is drawn (mode, Lined edge thickness, shadows, sun): a setting of the view, never of the model. ``patch`` holds only what changes."""
        view = project.view(text(p.get("id"), "id", 80))
        if view["kind"] != "3d":
            raise BadRequest(f"'{view['name']}' is a {view['kind']} view; only a 3D view has a visualization mode")
        patch = p.get("patch")
        if not isinstance(patch, dict) or not patch:
            raise BadRequest("Say what to change in the visualization")
        try:
            view["visual"] = VZ.updated(view.get("visual"), patch)
        except VZ.VisualError as error:
            raise BadRequest(str(error)) from None
        return {"id": view["id"], "visual": view["visual"]}

    @staticmethod
    @command(_model_target("View option"))
    def view__set_option(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Per-view drawing options, for floor plans, sections and elevations. ``opening_direction``: whether the doors' and windows'
        opening-direction symbols are drawn (plan arcs, or the solid/dashed lines of a section or elevation). ``material_hatching``: whether
        cut elements are hatched by their material (off: plain filled cut)."""
        view = project.view(text(p.get("id"), "id", 80))
        if p.get("key") == "references" and view["kind"] in ("3d", "plan", "section", "elevation"):
            view["show_references"] = boolean(p.get("value"), "value")
            return {"id": view["id"], "show_references": view["show_references"]}
        if view["kind"] not in ("plan", "section", "elevation"):
            raise BadRequest(f"'{view['name']}' is a {view['kind']} view; it draws no door or window symbols")
        key = text(p.get("key"), "key", 40)
        field = VIEW_OPTIONS.get(key)
        if field is None:
            raise BadRequest(f"'{key}' is not a view option", hint="The options are " + ", ".join(VIEW_OPTIONS))
        value = p.get("value")
        view[field] = boolean(value, "value") if not isinstance(value, str) else choice_of(value, ("shown", "hidden"), "value") == "shown"
        return {"id": view["id"], field: view[field]}

    @staticmethod
    @command(_model_target("Cut hatching"))
    def hatch__set(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Assign a hatch pattern to a material for the whole project (every section and plan). ``pattern`` null returns the material to its
        default. The patterns are SPADRA's configurable ones, not NEN 47 (see ``documentation.HATCH_NOTE``)."""
        material = choice_of(p.get("material"), tuple(D.DEFAULT_HATCH), "material")
        table = project.manifest.setdefault("hatching", {})
        pattern = p.get("pattern")
        if pattern in (None, "", "default"):
            table.pop(material, None)
        else:
            table[material] = choice_of(pattern, tuple(D.HATCH_PATTERNS), "pattern")
        return {"material": material, "pattern": (D.hatch_pattern(project, material) or {}).get("pattern")}

    @staticmethod
    @command(_model_target("Flip section"))
    def view__flip_section(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        view = _editable_view(project, p.get("id"))
        if view["kind"] != "section":
            raise BadRequest("Only a section can be flipped")
        view["a"], view["b"] = view["b"], view["a"]
        return {"id": view["id"]}

    @staticmethod
    @command(_model_target("Delete view"))
    def view__delete(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        view = _editable_view(project, p.get("id"))
        for sheet in project.manifest["sheets"]:
            if any(vp.get("view_id") == view["id"] for vp in sheet.get("viewports", [])):
                raise Conflict(f"{view['name']} is placed on sheet {sheet['number']}", hint="Remove its viewport from the sheet first")
        project.manifest["views"].remove(view)                       # its drawing stays in memory so that Undo brings the whole view back
        return {"removed": view["id"]}

    @staticmethod
    @command(_model_target("Add sheet"))
    def sheet__create(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        number_ = text(p.get("number") or f"A{101 + len(project.manifest['sheets'])}", "number", 20)
        if any(s["number"] == number_ for s in project.manifest["sheets"]):
            raise Conflict(f"A sheet numbered {number_} already exists")
        sheet = {"id": new_id(), "number": number_, "name": text(p.get("name", ""), "name", 80, empty=True), "paper": "A1 Landscape",
                 "scale": "1:100", "revision": "01", "viewports": [], "titleblock": SH.blank_titleblock(), "notes": [], "revisions": [],
                 "name_element": {"visible": True}}
        project.manifest["sheets"].append(sheet)
        return {"id": sheet["id"]}

    @staticmethod
    @command(_model_target("Edit sheet"))
    def sheet__set(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        sheet = SH.find(project, p.get("id"))
        key, value = text(p.get("key"), "key", 20), p.get("value")
        if key == "number":
            value = text(value, "number", 20)
            if any(s["number"] == value and s is not sheet for s in project.manifest["sheets"]):
                raise Conflict(f"A sheet numbered {value} already exists")
        elif key == "name":
            value = text(value, "name", 80, empty=True)
        elif key == "paper":
            if isinstance(value, str) and value.startswith("Custom "):
                width, height = paper_size(value)
                if not 210 <= width <= 5000 or not 210 <= height <= 5000:
                    raise BadRequest("Custom sheet dimensions must be 210–5000 mm on each side")
            else:
                value = choice_of(value, PAPERS, "paper")
        elif key == "scale":
            value = choice_of(value, SCALES, "scale")
        elif key == "revision":
            if sheet["revisions"]:
                raise Conflict("This sheet has an issued revision history, so its revision follows it", hint="Issue a new revision instead")
            value = text(value, "revision", 20)
        else:
            SH.set_field(project, sheet, key, value)
            return {"id": sheet["id"]}
        sheet[key] = value
        return {"id": sheet["id"]}

    @staticmethod
    @command(_model_target("Delete sheet"))
    def sheet__delete(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        sheet = SH.find(project, p.get("id"))
        if sheet["revisions"] and not p.get("confirm"):
            raise Conflict(f"Sheet {sheet['number']} has {len(sheet['revisions'])} issued revision(s)", hint="Confirm to delete it with its history")
        project.manifest["sheets"].remove(sheet)
        for group in project.manifest.get("sheet_sets", []):
            group["sheets"] = [i for i in group["sheets"] if i != sheet["id"]]
        project.manifest["sheet_sets"] = [g for g in project.manifest.get("sheet_sets", []) if g["sheets"]]          # a set with no sheet left is gone with them
        return {"removed": sheet["id"]}

    @staticmethod
    @command(_model_target("Edit sheet name"))
    def sheet__set_name_element(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """The sheet-name element on the paper: ``visible``, ``locked``, its offset ``dx``/``dy`` from the top left of the frame, ``font``, ``size``, ``weight``,
        ``style``, ``color``, ``halign``, ``valign``, ``rotation``; ``reset`` restores place and look. The text is the sheet's name, so renaming the sheet is how it is
        changed (``sheet.set`` key ``name``); hiding the element changes nothing else."""
        sheet = _sheet(project, p.get("id"))
        changes = {k: v for k, v in p.items() if k not in ("id", "op")}
        if not changes:
            raise BadRequest("Say what to change")
        return {"id": sheet["id"], "name_element": SH.set_name_element(sheet, changes, SV.NAME_DEFAULTS)}

    @staticmethod
    @command(_model_target("Set sheet guides"))
    def sheet__set_guides(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        sheet = _sheet(project, p.get("id"))
        return {"guides": SH.set_guides(sheet, p.get("guides"))}

    @staticmethod
    @command(_model_target("Save set of sheets"))
    def sheet__save_set(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """A named, reusable set of sheets, in the order they are to be printed or exported."""
        return SH.save_set(project, p)

    @staticmethod
    @command(_model_target("Delete set of sheets"))
    def sheet__delete_set(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        return SH.delete_set(project, p.get("set"))

    @staticmethod
    @command(_model_target("Duplicate sheet"))
    def sheet__duplicate(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """A copy of a sheet with its viewports (and the pictures of its snapshots), notes, title block fields, sheet-name element and guides, under a new number. Its
        revision history is not copied: the copy starts at revision 01 and has never been issued."""
        import copy
        source = _sheet(project, p.get("id"))
        number_ = text(p.get("number") or f"A{101 + len(project.manifest['sheets'])}", "number", 20)
        while any(s["number"] == number_ for s in project.manifest["sheets"]):
            if p.get("number"):
                raise Conflict(f"A sheet numbered {number_} already exists")
            number_ = f"A{int(re.sub(r'[^0-9]', '', number_) or 100) + 1}"
        sheet = {**copy.deepcopy({k: v for k, v in source.items() if k not in ("id", "number", "revisions", "revision", "viewports")}),
                 "id": new_id(), "number": number_, "name": text(p.get("name") or f"{source['name']} (copy)", "name", 80, empty=True), "revision": "01", "revisions": [], "viewports": []}
        for vp in source.get("viewports", []):
            clone = copy.deepcopy(vp)
            clone["id"] = new_id()
            if SV.kind_of(vp) == "snapshot" and vp["id"] in project.snapshots:
                project.snapshots[clone["id"]] = project.snapshots[vp["id"]]
            sheet["viewports"].append(clone)
        project.manifest["sheets"].append(sheet)
        return {"id": sheet["id"], "number": number_}

    @staticmethod
    @command(_model_target("Issue revision"))
    def sheet__issue(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Issue a revision of a sheet: record its label, description, author and date, and fingerprint what the sheet shows."""
        return SH.issue(project, SH.find(project, p.get("id")), p)

    @staticmethod
    @command(_model_target("Add sheet note"))
    def sheet__add_note(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        sheet = SH.find(project, p.get("id"))
        return {"note": SH.add_note(sheet, p, *paper_size(sheet["paper"]))}

    @staticmethod
    @command(_model_target("Edit sheet note"))
    def sheet__set_note(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        sheet = SH.find(project, p.get("id"))
        SH.set_note(sheet, p, *paper_size(sheet["paper"]))
        return {"note": p.get("note")}

    @staticmethod
    @command(_model_target("Remove sheet note"))
    def sheet__remove_note(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        sheet = SH.find(project, p.get("id"))
        sheet["notes"].remove(SH.note_of(sheet, p.get("note")))
        return {"removed": p.get("note")}

    @staticmethod
    @command(_model_target("Place view"))
    def sheet__place_view(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Put a drawing, a schedule or the 3D model on a sheet. The viewport remembers which drawing point sits at (x, y) on the paper, so it stays put as
        the drawing grows. A 3D view is placed as the model seen from ``azimuth`` and ``elevation`` (degrees), drawn as vector shapes at the viewport's scale."""
        sheet = _sheet(project, p.get("id"))
        view_id = text(p.get("view_id"), "view_id", 80)
        view = project.view(view_id)
        width, height = paper_size(sheet["paper"])
        dx, dy = SV.cascade(sheet, width, height)
        vp = {"id": new_id(), "view_id": view_id, "x": number(p.get("x", dx), "x", -1e5, 1e5), "y": number(p.get("y", dy), "y", -1e5, 1e5),
              "scale": choice_of(p.get("scale", sheet["scale"]), SCALES, "scale")}
        if "x" in p or "y" in p:
            vp["manual"] = True
        if view["kind"] == "3d":
            az, el = SV.check_camera(p.get("azimuth", SV.DEFAULT_AZIMUTH), p.get("elevation", SV.DEFAULT_ELEVATION))
            shown = SV.model_view(project, az, el, 1000.0 / MM_PER[project.manifest["unit"]])
            if not shown["bounds"]:
                raise BadRequest("The model has nothing to show yet")
            vp.update({"kind": "model", "azimuth": az, "elevation": el, "anchor": [float(shown["bounds"][0][0]), float(shown["bounds"][0][1])]})
        elif view["kind"] == "schedule":
            vp["anchor"] = [0.0, 0.0]
        else:
            data = project.drawing_data(view_id)                      # the extent of what the view shows, drawing and model together
            vp["anchor"] = [float(data["bounds"][0][0]), float(data["bounds"][0][1])] if data["bounds"] else [0.0, 0.0]
        crowded = "x" not in p and "y" not in p and not SV.place_free(project, sheet, vp)
        sheet.setdefault("viewports", []).append(vp)
        return {"id": vp["id"], "crowded": crowded}

    @staticmethod
    @command(_model_target("Place 3D snapshot"))
    def sheet__place_snapshot(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Put a picture of the 3D view on a sheet. ``data`` is the PNG (base64) the browser drew; ``camera`` records where it was taken from. The picture is
        stored in the project and does not change when the model does."""
        sheet = _sheet(project, p.get("id"))
        data, w_px, h_px = SV.decode_png(p.get("data"))
        camera = p.get("camera") if isinstance(p.get("camera"), dict) else {}
        shot = {k: (number(camera[k], k, -1e6, 1e6) if k in camera else None) for k in ("azimuth", "elevation")}
        paper_w, paper_h = paper_size(sheet["paper"])
        wide = number(p.get("width", min(0.4 * paper_w, 0.7 * paper_h * w_px / h_px)), "width", 10, paper_w)
        dx, dy = SV.cascade(sheet, paper_w, paper_h)
        vp = {"id": new_id(), "kind": "snapshot", "x": number(p.get("x", dx), "x", -1e5, 1e5), "y": number(p.get("y", dy), "y", -1e5, 1e5),
              "width": wide, "title": text(p.get("title", ""), "title", 80, empty=True), "image": SV.image_entry(data, w_px, h_px, shot, project.revision)}
        project.snapshots[vp["id"]] = data
        crowded = False
        if "x" in p or "y" in p:
            vp["manual"] = True
        else:
            crowded = not SV.place_free(project, sheet, vp)
        sheet.setdefault("viewports", []).append(vp)
        return {"id": vp["id"], "bytes": len(data), "crowded": crowded}

    @staticmethod
    @command(_model_target("Place report"))
    def sheet__place_report(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Put the text and tables of a report on a sheet, in a box ``width`` mm wide with text ``size`` mm high and at most ``lines`` lines."""
        sheet = _sheet(project, p.get("id"))
        entry = RP.find(project, p.get("report"))
        paper_w, paper_h = paper_size(sheet["paper"])
        w, size, lines = SV.check_report_box(p.get("width", 0.4 * paper_w), p.get("size", 2.6), p.get("lines", 60), paper_w)
        dx, dy = SV.cascade(sheet, paper_w, paper_h)
        vp = {"id": new_id(), "kind": "report", "report_id": entry["id"], "x": number(p.get("x", dx), "x", -1e5, 1e5), "y": number(p.get("y", dy), "y", -1e5, 1e5),
              "width": w, "size": size, "lines": lines, "title": text(p.get("title", ""), "title", 80, empty=True)}
        SV.report_box(project, vp)                                    # read it back now: a report that cannot be laid out is refused here, not when the sheet is drawn
        crowded = False
        if "x" in p or "y" in p:
            vp["manual"] = True
        else:
            crowded = not SV.place_free(project, sheet, vp)
        sheet.setdefault("viewports", []).append(vp)
        return {"id": vp["id"], "crowded": crowded}

    @staticmethod
    @command(_model_target("Edit viewport"))
    def sheet__set_viewport(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        sheet = _sheet(project, p.get("id"))
        vp = _viewport(sheet, p.get("viewport"))
        kind = SV.kind_of(vp)
        key, value = text(p.get("key"), "key", 20), p.get("value")
        paper_w, _ = paper_size(sheet["paper"])
        if key == "scale" and kind in ("view", "model"):
            vp["scale"] = choice_of(value, SCALES, "scale")
        elif key == "title":
            vp["title"] = text(value, "title", 80, empty=True)                        # printed under the view; empty uses the view's name
        elif key in ("x", "y"):
            if vp.get("locked"):
                raise Conflict("That viewport is locked", hint="Unlock it to move it")
            vp[key] = number(value, key, -1e5, 1e5)
            vp["manual"] = True                                                        # placed by hand: Arrange leaves it where it is unless asked to move everything
        elif key == "position":                                                        # a drop: [x, y], snapping to edges when asked
            if not isinstance(value, (list, tuple)) or len(value) != 2:
                raise BadRequest("position is [x, y]")
            x, y = number(value[0], "x", -1e5, 1e5), number(value[1], "y", -1e5, 1e5)
            if vp.get("locked"):
                raise Conflict("That viewport is locked", hint="Unlock it to move it")
            vp["x"], vp["y"] = SV.snap(project, sheet, vp, x, y, float(p.get("grid") or 0.0)) if p.get("snap") else (x, y)
            vp["manual"] = True
        elif key == "rot":
            if vp.get("locked"):
                raise Conflict("That viewport is locked", hint="Unlock it to turn it")
            before = SV.rect_of(project, vp)
            vp["rot"] = round(float(number(value, "rotation", -3600, 3600)) % 360.0, 6)
            if vp["rot"] == 0.0:
                vp.pop("rot")
            if p.get("keep_corner") is not False:                                      # turning a viewport keeps the middle of what it occupies where it was
                after = SV.rect_of(project, vp)
                SV._put(project, vp, (before[0] + before[2] - (after[2] - after[0])) / 2, (before[1] + before[3] - (after[3] - after[1])) / 2)
            vp["manual"] = True
        elif key == "locked":
            if value not in (True, False, "locked", "free"):
                raise BadRequest("locked must be true, false, 'locked' or 'free'")
            vp["locked"] = value is True or value == "locked"
        elif kind == "model" and key in ("azimuth", "elevation"):
            az, el = SV.check_camera(value if key == "azimuth" else vp["azimuth"], value if key == "elevation" else vp["elevation"])
            shown = SV.model_view(project, az, el, 1000.0 / MM_PER[project.manifest["unit"]])
            if shown["bounds"]:
                vp["anchor"] = [float(shown["bounds"][0][0]), float(shown["bounds"][0][1])]
            vp["azimuth"], vp["elevation"] = az, el
        elif kind == "snapshot" and key == "width":
            vp["width"] = number(value, "width", 10, paper_w)
        elif kind == "report" and key in ("width", "size", "lines"):
            vp["width"], vp["size"], vp["lines"] = SV.check_report_box(value if key == "width" else vp["width"], value if key == "size" else vp["size"], value if key == "lines" else vp["lines"], paper_w)
            SV.report_box(project, vp)
        else:
            raise BadRequest(f"'{key}' is not an editable property of this viewport")
        return {"id": vp["id"]}

    @staticmethod
    @command(_model_target("Import sheet"))
    def sheet__import(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Make a new sheet from a ``.sldc`` sheet file (``data`` is the file, base64). Viewports whose views are not in this project are listed, not guessed."""
        import base64
        import binascii
        try:
            raw = base64.b64decode(str(p.get("data", "")), validate=True)
        except (binascii.Error, ValueError) as exc:
            raise BadRequest("data must be the .sldc file, base64 encoded") from exc
        return SH.import_sldc(project, raw)

    @staticmethod
    @command(_model_target("Arrange sheet"))
    def sheet__arrange(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Lay the sheet's viewports out so that none covers another, the title block, the notes, the sheet name or the frame (what a viewport occupies includes the
        annotations around it and its title). ``strategy`` is automatic (default: moves only what is in conflict), grid, compact, hierarchy or selection (``selection``
        lists the viewports to move); ``spacing`` is the clear space between viewports, a number or [horizontal, vertical]. Locked viewports never move. Scales,
        rotations and contents are never changed, and a viewport is never moved to another sheet. ``plan_digest`` from a preview makes the command refuse if the
        sheet changed since. The older ``mode`` (auto or all) and ``rescale`` still work."""
        sheet = _sheet(project, p.get("id"))
        return SL.arrange(project, sheet, p)

    @staticmethod
    @command(_model_target("Move viewports"))
    def sheet__move_viewports(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Move several viewports together by ``delta`` [dx, dy] mm (a group drag, an arrow key), optionally snapping the group's outline. ``name_element`` true moves the sheet's name
        with them, so a gesture that holds both is one change and one Undo. Locked ones stay where they are and are listed in ``skipped`` (the name as ``@name``); the others move as
        one, so the arrangement between them is kept."""
        sheet = _sheet(project, p.get("id"))
        ids, with_name = p.get("viewports", []), boolean(p.get("name_element", False), "name_element")
        if not isinstance(ids, list) or not (ids or with_name) or not all(isinstance(i, str) for i in ids) or len(set(ids)) != len(ids):
            raise BadRequest("viewports must be a list of viewport ids")
        chosen = [_viewport(sheet, i) for i in ids]
        delta = p.get("delta")
        if not isinstance(delta, (list, tuple)) or len(delta) != 2:
            raise BadRequest("delta is [dx, dy] in millimetres")
        dx, dy = number(delta[0], "dx", -1e5, 1e5), number(delta[1], "dy", -1e5, 1e5)
        moving = [vp for vp in chosen if not vp.get("locked")]
        skipped = [vp["id"] for vp in chosen if vp.get("locked")]
        if p.get("snap") and moving:
            box = SV._union([SV.rect_of(project, vp) for vp in moving])
            sx, sy = SV.snap_rect(project, sheet, {vp["id"] for vp in moving}, (box[0] + dx, box[1] + dy, box[2] + dx, box[3] + dy))
            dx, dy = sx - box[0], sy - box[1]
        for vp in moving:
            vp["x"], vp["y"] = round(vp["x"] + dx, 3), round(vp["y"] + dy, 3)
            vp["manual"] = True
        moved = [vp["id"] for vp in moving]
        if with_name:
            element = {**SV.NAME_DEFAULTS, **(sheet.get("name_element") or {})}
            if element["locked"]:
                skipped.append("@name")
            else:
                SH.set_name_element(sheet, {"dx": element["dx"] + dx, "dy": element["dy"] + dy}, SV.NAME_DEFAULTS)
                moved.append("@name")
        return {"moved": moved, "skipped": skipped, "delta": [round(dx, 3), round(dy, 3)]}

    @staticmethod
    @command(_model_target("Edit viewports"))
    def sheet__edit_viewports(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Several viewport edits as one change and one Undo: ``changes`` lists what ``sheet.set_viewport`` takes (``viewport``, ``key``, ``value``) or ``{"viewport", "remove": true}``.
        If one is refused none is made."""
        sheet = _sheet(project, p.get("id"))
        changes = p.get("changes")
        if not isinstance(changes, list) or not 1 <= len(changes) <= 500 or not all(isinstance(c, dict) for c in changes):
            raise BadRequest("changes must be a list of 1 to 500 viewport edits")
        for c in changes:
            if boolean(c.get("remove", False), "remove"):
                _Commands.sheet__remove_viewport(project, {"id": sheet["id"], "viewport": c.get("viewport")})
            else:
                _Commands.sheet__set_viewport(project, {**{k: v for k, v in c.items() if k != "remove"}, "id": sheet["id"]})
        return {"edited": list(dict.fromkeys(c.get("viewport") for c in changes))}

    @staticmethod
    @command(_model_target("Align viewports"))
    def sheet__align(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        sheet = _sheet(project, p.get("id"))
        ids = p.get("viewports")
        if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
            raise BadRequest("viewports must be a list of viewport ids")
        return {"moved": SV.align(project, sheet, ids, str(p.get("how", "")))}

    @staticmethod
    @command(_model_target("Reorder viewport"))
    def sheet__order_viewport(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        """Change what is drawn on top: ``to`` is front, back, forward or backward."""
        sheet = _sheet(project, p.get("id"))
        vp = _viewport(sheet, p.get("viewport"))
        items = sheet["viewports"]
        i = items.index(vp)
        j = {"front": len(items) - 1, "back": 0, "forward": min(i + 1, len(items) - 1), "backward": max(i - 1, 0)}.get(str(p.get("to")))
        if j is None:
            raise BadRequest("to must be front, back, forward or backward")
        items.insert(j, items.pop(i))
        return {"order": [v["id"] for v in items]}

    @staticmethod
    @command(_model_target("Remove viewport"))
    def sheet__remove_viewport(project: Project, p: dict[str, Any]) -> dict[str, Any]:
        sheet = _sheet(project, p.get("id"))
        vp = _viewport(sheet, p.get("viewport"))
        sheet["viewports"].remove(vp)
        return {"removed": vp["id"]}


def _curve(doc: SDRWDocument, eid: Any, kinds: tuple[str, ...], verb: str) -> dict[str, Any]:
    """An entity of one of ``kinds`` or a plain-language refusal."""
    eid = text(eid, "id", 80)
    try:
        e = doc.get(eid)
    except SpatialFormatError as exc:
        raise NotFound(f"Entity {eid} does not exist in this drawing") from exc
    if e["kind"] not in kinds:
        names = ", ".join(k + "s" for k in kinds)
        raise BadRequest(f"{verb} works on {names}, not on a {e['kind']}")
    return e


def _chain_of(e: Mapping[str, Any]) -> tuple[list[tuple[float, float]], bool]:
    g = e["geometry"]
    if e["kind"] == "line":
        return [tuple(g["start"]), tuple(g["end"])], False        # type: ignore[list-item]
    return [tuple(q) for q in g["points"]], bool(g.get("closed"))  # type: ignore[misc]


def _chain_geometry(e: Mapping[str, Any], pts: list[tuple[float, float]], closed: bool) -> dict[str, Any]:
    if e["kind"] == "line":
        return {"start": list(pts[0]), "end": list(pts[-1])}
    return {"points": [list(q) for q in pts], "closed": closed}


def _cutters(doc: SDRWDocument, target: str, edges: Any) -> list[tuple]:
    """Cutting/boundary edges for trim and extend: the ones named, or - like most CAD programs - every other curve in the drawing."""
    ids = _ids(edges, "edges") if edges else [i for i in all_ids(doc) if i != target]
    out: list[tuple] = []
    for i in ids:
        if i == target:
            continue
        e = doc.get(i)
        out += G.cutters_for(e["kind"], e["geometry"])
    return out


def _write_pieces(doc: SDRWDocument, e: Mapping[str, Any], pieces: list[list[tuple[float, float]]]) -> list[str]:
    """Replace a trimmed entity by what is left of it: the first piece keeps its id, a second becomes a new entity on the same layer."""
    if not pieces:
        doc.remove([e["id"]])
        return []
    doc.update(e["id"], geometry=_chain_geometry(e, pieces[0], False))
    ids = [e["id"]]
    for piece in pieces[1:]:
        if e["kind"] == "line":
            ids.append(doc.add_line(piece[0], piece[-1], layer=e["layer"]))
        else:
            ids.append(doc.add_polyline(piece, closed=False, layer=e["layer"]))
    return ids


def _mirrored(e: Mapping[str, Any], a: tuple[float, float], b: tuple[float, float]) -> dict[str, Any]:
    """The geometry of ``e`` reflected across the line ab. Text keeps reading left to right, as in other CAD programs."""
    kind, g = e["kind"], dict(e["geometry"])
    r = lambda q: list(G.reflect(tuple(q), a, b))                       # noqa: E731
    phi = G.axis_angle(a, b)
    if kind == "line":
        g["start"], g["end"] = r(g["start"]), r(g["end"])
    elif kind == "polyline":
        g["points"] = [r(q) for q in g["points"]]
    elif kind == "circle":
        g["center"] = r(g["center"])
    elif kind == "arc":
        g["center"] = r(g["center"])
        start, end = 2 * phi - g["end_angle"], 2 * phi - g["start_angle"]
        while end <= start:
            end += 2 * math.pi
        g["start_angle"], g["end_angle"] = start, end
    elif kind == "text":
        g["position"] = r(g["position"])
    elif kind == "dimension" and g.get("dim_type") == "aligned":
        for key in ("p1", "p2", "dimline_point"):
            g[key] = r(g[key])
    elif kind == "hatch":
        loops = []
        for loop in g["boundary"]:
            loop = dict(loop)
            if loop["kind"] == "polygon":
                loop["points"] = [r(q) for q in loop["points"]]
            elif loop["kind"] == "circle":
                loop["center"] = r(loop["center"])
            else:
                raise BadRequest("Only hatches with polygon or circle outlines can be mirrored")
            loops.append(loop)
        g["boundary"] = loops
        if "angle" in g:
            g["angle"] = 2 * phi - g["angle"]
    else:
        raise BadRequest(f"A {kind} cannot be mirrored")
    return g


def _viewport_rows(project: Project, vp: dict[str, Any]) -> list[dict[str, Any]]:
    """The Properties rows of one viewport on a sheet, by what it shows, then where it is on the paper and whether it is locked there."""
    return _viewport_content_rows(project, vp) + _viewport_place_rows(project, vp)


def _name_element_group(sheet: dict[str, Any]) -> dict[str, Any]:
    """The Properties rows of the sheet-name element: the text is the sheet's own name (the Sheet Name row above), so these are only where it is and how it looks."""
    el = SV.name_element(sheet)
    key = lambda field: f"nameel:{field}"                                                                      # noqa: E731
    text_of = lambda v: ("true" if v else "false") if isinstance(v, bool) else v                                # a choice row carries text, a flag travels as "true" / "false"   # noqa: E731
    choice = lambda field, label, options: {"key": key(field), "label": label, "type": "choice", "value": text_of(el[field]), "choices": [{"value": text_of(v), "label": t} for v, t in options]}   # noqa: E731
    number_row = lambda field, label, unit: {"key": key(field), "label": label, "type": "number", "unit": unit, "value": el[field]}                                          # noqa: E731
    return {"title": "Sheet name on the paper", "rows": [
        choice("visible", "Shown", [(True, "Shown"), (False, "Hidden")]), choice("locked", "Position", [(False, "Free to move"), (True, "Locked")]),
        choice("font", "Font", [(f, f) for f in SH.NAME_FONTS]), number_row("size", "Text height", "mm"),
        choice("weight", "Weight", [("normal", "Regular"), ("bold", "Bold")]), choice("style", "Style", [("normal", "Upright"), ("italic", "Italic")]),
        {"key": key("color"), "label": "Colour (#rrggbb, empty is the ink colour)", "type": "text", "value": el["color"]},
        choice("halign", "Horizontal alignment", [("left", "Left"), ("center", "Centre"), ("right", "Right")]),
        choice("valign", "Vertical alignment", [("top", "Top"), ("middle", "Middle"), ("bottom", "Bottom")]),
        number_row("rotation", "Rotation", "°"), number_row("dx", "Offset right", "mm"), number_row("dy", "Offset up", "mm")],
        "action": {"label": "Reset position and look", "command": "sheet.set_name_element", "params": {"id": sheet["id"], "reset": True}}}


def _viewport_place_rows(project: Project, vp: dict[str, Any]) -> list[dict[str, Any]]:
    kind = SV.kind_of(vp)
    if kind == "snapshot":
        name = vp.get("title") or "3D snapshot"
    elif kind == "report":
        name = next((r["name"] for r in project.manifest["reports"] if r["id"] == vp["report_id"]), "(missing report)")
    else:
        name = project.view(vp["view_id"])["name"]
        name = SV.model_name({"name": name}) if kind == "model" else name
    key = lambda field: f"vp:{vp['id']}:{field}"
    return [{"key": key("x"), "label": f"{name}: x", "type": "number", "unit": "mm", "value": vp["x"]},
            {"key": key("y"), "label": f"{name}: y", "type": "number", "unit": "mm", "value": vp["y"]},
            {"key": key("rot"), "label": f"{name}: rotation", "type": "number", "unit": "°", "value": SV.rotation_of(vp)},
            {"key": key("locked"), "label": f"{name}: position", "type": "choice", "value": "locked" if vp.get("locked") else "free",
             "choices": [{"value": "free", "label": "Free to move"}, {"value": "locked", "label": "Locked"}]}]


def _viewport_content_rows(project: Project, vp: dict[str, Any]) -> list[dict[str, Any]]:
    kind = SV.kind_of(vp)
    key = lambda field: f"vp:{vp['id']}:{field}"
    scale = {"key": key("scale"), "type": "choice", "value": vp.get("scale"), "choices": [{"value": c, "label": c} for c in SCALES]}
    if kind == "snapshot":
        return [{"key": key("width"), "label": f"{vp.get('title') or '3D snapshot'}: width", "type": "number", "unit": "mm", "value": vp["width"]}]
    if kind == "report":
        entry = next((r for r in project.manifest["reports"] if r["id"] == vp["report_id"]), None)
        label = entry["name"] if entry else "(missing report)"
        return [{"key": key("width"), "label": f"{label}: width", "type": "number", "unit": "mm", "value": vp["width"]},
                {"key": key("size"), "label": f"{label}: text height", "type": "number", "unit": "mm", "value": vp["size"]},
                {"key": key("lines"), "label": f"{label}: lines", "type": "number", "value": vp["lines"]}]
    name = project.view(vp["view_id"])["name"]
    if kind == "model":
        name = SV.model_name({"name": name})
        return [{**scale, "label": f"{name}: scale"},
                {"key": key("azimuth"), "label": f"{name}: azimuth", "type": "number", "unit": "deg", "value": vp["azimuth"]},
                {"key": key("elevation"), "label": f"{name}: elevation", "type": "number", "unit": "deg", "value": vp["elevation"]}]
    return [{**scale, "label": name}]


def _sheet(project: Project, sheet_id: Any) -> dict[str, Any]:
    return SH.find(project, sheet_id)


def _viewport(sheet: dict[str, Any], vid: Any) -> dict[str, Any]:
    vp = next((v for v in sheet.get("viewports", []) if v["id"] == vid), None)
    if vp is None:
        raise NotFound("That viewport is not on this sheet")
    return vp


def choice_of(value: Any, allowed: Iterable[str], label: str) -> str:
    if value not in tuple(allowed):
        raise BadRequest(f"{label} must be one of {', '.join(allowed)}")
    return str(value)


class ProjectCommitLedger:
    """``applications.tools.commit_host.CommitLedger`` over a project's manifest."""

    def __init__(self, project: Project) -> None:
        self.project = project

    def get(self, key: str) -> dict[str, Any] | None:
        entry = self.project.manifest.get("commits", {}).get(key)
        return _clone(entry) if entry is not None else None

    def put(self, key: str, entry: dict[str, Any]) -> None:
        self.project.manifest.setdefault("commits", {})[key] = _clone(entry)
        self.project.dirty = True                                    # a decision was made; it is saved with the project
