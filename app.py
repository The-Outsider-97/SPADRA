"""SPADRA's application object, settings and start-up. The shared mechanics (loopback server, token handshake, config, storage, SLAI
lookup) come from ``applications.tools``; only what is specific to a CAD/BIM project is here and in ``project.py``."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
from datetime import datetime, timezone
import secrets
import sys
import threading
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path
from typing import Any

from ..tools import slai
from ..tools.errors import AppError, BadRequest, Conflict
from ..tools.server import Identity, LocalServer, Router, ServerOptions, add_server_arguments, refuse_remote_host, serve
from ..tools.storage import atomic_write_json, default_data_dir
from . import __version__
from . import startup as ST
from .animation_bridge import BRIDGE
from .commits import SpadraCommits
from .diagnostics import Diagnostics, CATEGORIES
from .jobs import RUNNERS as JOB_KINDS, JobManager
from .engineering_bridge import BRIDGE as ENGINEERING
from .optimization_bridge import status as OPTIMIZATION_STATUS
from .simulation_bridge import status as SIMULATION_STATUS
from .spatial_bridge import BRIDGE as SPATIAL
from .project import SUFFIX, AutosaveOwner, Project, slug
from .provenance_bridge import SpadraProvenance
from .utils.spadra_errors import StartupError
from .utils.config_loader import DEFAULT_PORT, Plan, builtin_plan, config_file, load_settings_values

SLUG, TITLE = "spadra", "SPADRA"
HERE = Path(__file__).resolve().parent


@dataclass
class Settings:
    port: int
    max_request_bytes: int
    undo_depth: int
    max_scene_vertices: int
    recent_projects: int
    data_dir: Path
    config_path: Path
    note: str | None = None
    backups_kept: int = 5
    recovery_copy_seconds: int = 60
    plan: Plan = field(default_factory=builtin_plan)


def load_settings(config: str | None = None, data_dir: str | None = None, port: int | None = None, *, plan: str | None = None,
                  plans: str | None = None) -> Settings:
    """Settings from ``spadra_config.yaml`` with the chosen resource plan from ``spadra_plans.yaml`` applied (see utils/config_loader.py)."""
    loaded = load_settings_values(config, plans=plans, port=port, plan=plan)
    values = {k: v for k, v in loaded.values.items() if k != "plan"}
    return Settings(data_dir=Path(data_dir) if data_dir else default_data_dir(SLUG, TITLE), config_path=config_file(config),
                    note=" ".join(loaded.notes) or None, plan=loaded.plan, **values)


class SpadraApp:
    """What every request handler needs. One project is open at a time; ``lock`` serialises every read and change of it."""

    def __init__(self, settings: Settings, root: Path | None) -> None:
        self.settings = settings
        self.root = root
        self.project: Project | None = None
        self.lock = threading.RLock()
        self.projects_dir = settings.data_dir / "projects"
        from . import sheet_print as _SP
        self.print_staging = _SP.Staging()                                         # the drawings of sheets waiting to be written as PDF (see ``sheet_print``)
        self.autosave_dir = settings.data_dir / "autosave"                         # recovery copies of unsaved work, one folder per project id (see ``Project.autosave``)
        self.recent_path = settings.data_dir / "recent.json"
        self.diagnostics = Diagnostics(settings.data_dir / "diagnostics.log")
        self.jobs = JobManager(self, self.diagnostics)
        self.commits = SpadraCommits(self)
        self.provenance = SpadraProvenance(settings.data_dir)
        self.history_check: dict[str, Any] | None = None      # what opening the project found about its saved history (verified, damaged, none)

    @cached_property
    def autosave_owner(self) -> AutosaveOwner:
        """This SPADRA as the owner of its recovery copies; made when the first one is written, and gone (to every other SPADRA) the moment this process ends."""
        return AutosaveOwner(self.autosave_dir)

    @cached_property
    def profile_sessions(self):
        from .profiler.session import SessionStore
        return SessionStore()

    @cached_property
    def modeller_sessions(self):
        from .modeller.session import SessionStore
        return SessionStore()

    # ------------------------------------------------------------------------------------------------------------- lifecycle
    def _adopt(self, project: Project) -> Project:
        """Give a project the settings that are not part of its file."""
        project.backups_kept = self.settings.backups_kept
        return project

    def _switch_project(self, project: Project | None) -> None:
        from .assistant import ASSISTANT
        if self.project is not None:
            ASSISTANT.release(self.project)
            # Reaching here means the project was saved or the person chose to discard its changes, so its recovery copies go - except when the new project IS a copy recovered from
            # them: that copy is unsaved, and its source is the only record of the work until it is saved.
            if getattr(project, "_recovered_from_autosave", None) != str(self.project.manifest["id"]):
                Project.discard_autosaves(self.autosave_dir, str(self.project.manifest["id"]), self._owner())
        self.project = project

    def require(self) -> Project:
        if self.project is None:
            raise BadRequest("No project is open", hint="Create or open a project first")
        return self.project

    def new_project(self, name: str, unit: str, *, discard: bool = False, directory: str | None = None, persist: bool = False) -> Project:
        if not discard:
            self._refuse_if_unsaved()
        candidate = self._adopt(Project.create(name, unit=unit, undo_depth=self.settings.undo_depth))
        if persist:
            parent = Path(directory) if directory else self.projects_dir
            if directory and not parent.is_dir():
                raise BadRequest("Choose an existing project location")
            target = parent / f"{slug(name)}{SUFFIX}"
            try:
                target.mkdir(parents=not directory, exist_ok=False)
            except FileExistsError as exc:
                raise Conflict("A folder with this project name already exists") from exc
            try:
                self.provenance.on_new(candidate)
                candidate.save(target)
            except Exception:
                shutil.rmtree(target)
                raise
            self.remember(target)
        else:
            self.provenance.on_new(candidate)
        self._switch_project(candidate)
        self.history_check = {"state": "new"}
        return self.project

    def open_project(self, path: str, *, discard: bool = False) -> Project:
        if not discard:
            self._refuse_if_unsaved()
        folder = self._resolve(path)
        self._switch_project(self._adopt(Project.open(folder, undo_depth=self.settings.undo_depth)))
        self.history_check = self.provenance.on_open(self.project)
        if self.history_check.get("state") == "damaged":
            self.project.warnings.append("The saved history of this project does not match its record: open the History view for details")
        self.remember(folder)
        return self.project

    def recover_project(self, backup_id: str, *, discard: bool = False, path: str | None = None) -> Project:
        """Open one of a project's backups as a new unsaved copy: of the open project, or of the folder ``path`` (a project too damaged to open). The project it came from is not
        touched."""
        if not discard:
            self._refuse_if_unsaved()
        source = self._resolve(path) if path else self.require().root
        if source is None:
            raise BadRequest("This project has not been saved, so it has no backups")
        self._switch_project(self._adopt(Project.recover(source, backup_id, undo_depth=self.settings.undo_depth)))
        self.provenance.attach(self.project)
        self.provenance.record(self.project, "spadra.project.recover", payload={"backup": backup_id, "from": str(source.name)}, event_id=f"{self.project.manifest['id']}:recover")
        self.history_check = {"state": "recovered", "detail": "A recovered copy starts a new history; the original project's history is unchanged."}
        return self.project

    def autosave_project(self) -> dict[str, Any]:
        """Write a recovery copy of the open project's unsaved changes (nothing if there are none, or none since the last copy)."""
        project = self.require()
        info = project.autosave(self.autosave_dir, self.autosave_owner)
        return {"autosaved": info, "revision": project.revision, "dirty": project.dirty}

    def _owner(self) -> AutosaveOwner | None:
        return self.__dict__.get("autosave_owner")                                # not made just to look

    def list_autosaves(self) -> dict[str, Any]:
        """Every complete autosave on this computer, newest first: which belong to the project that is open now, and which are ``in_use``: written by another SPADRA that is still
        running, so not left behind by a crash."""
        current, owner = str(self.project.manifest["id"]) if self.project is not None else None, self._owner()
        rows = [{**a, "current": a["project"] == current, "in_use": a["in_use"] and (owner is None or a["owner"] != owner.id)} for a in Project.list_autosaves(self.autosave_dir)]
        return {"autosaves": [{k: v for k, v in a.items() if k != "owner"} for a in rows]}

    def recover_autosave(self, project_id: str, autosave_id: str, *, discard: bool = False) -> Project:
        """Open an autosave as a new unsaved copy. The project it came from, and the autosave itself, are not touched until the copy is saved."""
        if not discard:
            self._refuse_if_unsaved()
        recovered = self._adopt(Project.recover_autosave(self.autosave_dir, project_id, autosave_id, undo_depth=self.settings.undo_depth))
        recovered._recovered_from_autosave = project_id
        self._switch_project(recovered)
        self.provenance.attach(self.project)
        self.provenance.record(self.project, "spadra.project.recover_autosave", payload={"autosave": autosave_id, "project": project_id}, event_id=f"{self.project.manifest['id']}:recover")
        self.history_check = {"state": "recovered", "detail": "A recovered copy starts a new history; the original project's history is unchanged."}
        return self.project

    def save_project(self, path: str | None, name: str | None, *, save_as: bool = False) -> dict[str, Any]:
        project = self.require()
        ids = {str(project.manifest["id"])}
        if save_as:                                                    # a copy in a new folder; the original is left as it is
            if not (path or name):
                raise BadRequest("Give the copy a name or a folder")
            target = self._resolve(path) if path else self._unique_folder(name or project.name)
            result = project.save_as(target, name or Path(target).stem)
        else:
            target = None
            if path or name or project.root is None:
                target = self._resolve(path) if path else self._unique_folder(name or project.name)
            result = project.save(target)
        ids |= {str(project.manifest["id"]), str(getattr(project, "_recovered_from_autosave", "") or "")} - {""}       # saved: the recovery copies of what is now on disk are stale
        for pid in ids:
            Project.discard_autosaves(self.autosave_dir, pid, self._owner())
        self.remember(Path(result["path"]))
        return result

    def close_project(self, *, discard: bool) -> None:
        if self.project is not None and self.project.dirty and not discard:
            raise Conflict("The project has unsaved changes", hint="Save it, or close and discard the changes")
        self._switch_project(None)

    def _refuse_if_unsaved(self) -> None:
        if self.project is not None and self.project.dirty:
            raise Conflict("The open project has unsaved changes", hint="Save it or close it (discarding the changes) first")

    def _resolve(self, value: str) -> Path:
        path = Path(value)
        if not path.is_absolute():
            path = self.projects_dir / path
        if path.suffix != SUFFIX:
            raise BadRequest(f"A SPADRA project folder name ends in {SUFFIX}")
        return path

    def _unique_folder(self, name: str) -> Path:
        base = slug(name)
        candidate = self.projects_dir / f"{base}{SUFFIX}"
        n = 2
        while candidate.exists():
            candidate = self.projects_dir / f"{base} ({n}){SUFFIX}"
            n += 1
        return candidate

    # --------------------------------------------------------------------------------------------------------------- recents
    def recents(self) -> list[dict[str, str]]:
        try:
            data = json.loads(self.recent_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        items = data if isinstance(data, list) else []
        return [i for i in items if isinstance(i, dict) and isinstance(i.get("path"), str) and isinstance(i.get("name"), str) and i["path"]][: self.settings.recent_projects]

    def remember(self, folder: Path) -> None:
        if self.settings.recent_projects <= 0:
            return
        entry = {"path": str(folder.resolve()), "name": folder.stem, "accessed": datetime.now(timezone.utc).isoformat()}
        items = [entry] + [i for i in self.recents() if os.path.normcase(os.path.abspath(i["path"])) != os.path.normcase(entry["path"])]
        try:
            atomic_write_json(self.recent_path, items[: self.settings.recent_projects])
        except OSError:
            pass                      # a list of recent projects is a convenience: failing to keep it must never fail an open or a save

    # --------------------------------------------------------------------------------------------------------------- bootstrap
    def bootstrap(self) -> dict[str, Any]:
        return {
            "app": {"name": TITLE, "version": __version__, "slai": slai.status(self.root)},
            "project": self.project.summary() if self.project else None, "recent": self.recents(),
            "units": ["mm", "cm", "m"],
            # Only what works today. A capability turns true when it is implemented and tested, never before.
            "capabilities": {"drawing2d": True, "model3d": True, "walls": True, "sheets": "manifest", "exportSvg": True, "exportGlb": True,
                             "exportStl": True, "sections": True, "elevations": True, "schedules": True, "animation": BRIDGE.available, "engineering": ENGINEERING.available, "assistant": True,
                             "simulation": SIMULATION_STATUS()["available"], "optimization": OPTIMIZATION_STATUS()["available"], "spatial": SPATIAL.status()["available"],
                             "calculator": ENGINEERING.available, "history": self.provenance.available},
            "storage": {"dataDir": str(self.settings.data_dir), "projectsDir": str(self.projects_dir)},
            "recovery_copy_seconds": self.settings.recovery_copy_seconds,
            "plan": self.settings.plan.to_dict(),
            "errors": {code: dict(info) for code, info in CATEGORIES.items()},
            "jobs": sorted(JOB_KINDS),
        }


@dataclass(frozen=True)
class SpadraIdentity(Identity):
    """SPADRA with a sign-in cookie of its own for each running copy. A browser keeps cookies per computer, not per port, so with one shared name opening a second SPADRA signed the first
    one out: its window could no longer save."""
    copy: str = ""

    @property
    def cookie(self) -> str:
        return f"slai_{self.slug}_token_{self.copy}" if self.copy else super().cookie


def build_server(settings: Settings, token: str, *, root: Path | None, client_dir: Path | None = None, host: str = "127.0.0.1") -> tuple[LocalServer, SpadraApp]:
    from .routes import router

    app = SpadraApp(settings, root)
    options = ServerOptions(token=token, client_dir=client_dir or HERE / "dist", host=host, port=settings.port,
                            tools_web_dir=slai.applications_dir() / "tools" / "web",
                            asset_dirs=(HERE / "assets", slai.shared_assets_dir()), max_body_bytes=settings.max_request_bytes)
    copy = str(settings.port) if settings.port else hashlib.sha256(token.encode("utf-8")).hexdigest()[:8]       # the port is fixed for a normal start, so restarting reuses the same cookie
    return LocalServer(app, SpadraIdentity(SLUG, TITLE, copy), router, options), app


def start_communication() -> tuple[Any, str | None]:
    """``(host, notice)`` from SLAI Communication's own launcher hook, before SPADRA serves a request or loads an agent.

    ``host`` is None when the mode is ``off`` (the default), when there is no SLAI checkout, or when ``diagnostic`` mode could not start.
    Mode ``required`` never degrades: every failure, including a missing package, is raised."""
    try:
        from ..tools.communication import start_for_application
        from .agent_hub import HUB
        return start_for_application(HUB)
    except ImportError as exc:
        if os.environ.get("SLAI_COMMUNICATION_MODE", "").strip().lower() == "required":
            raise RuntimeError(f"Protected communication is required but cannot be loaded: {exc}") from exc
        return None, None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m applications.SPADRA", description=f"{TITLE}: CAD, BIM and parametric design on SLAI.")
    add_server_arguments(parser, title=TITLE, default_port=DEFAULT_PORT)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--check", action="store_true", help="report whether this installation can run SPADRA (Python, packages, web client, agents) and exit; 0 when it can")
    modes.add_argument("--build", action="store_true", help="build the web client (npm run build) and exit")
    modes.add_argument("--dev", action="store_true", help="development start: rebuild the web client first when it is missing or older than its sources")
    parser.add_argument("--plan", help="resource plan from spadra_plans.yaml (overrides 'plan' in spadra_config.yaml)")
    parser.add_argument("--plans", help="path to a plans file (default: configs/spadra_plans.yaml)")
    args = parser.parse_args(argv)
    if refuse_remote_host(args.host, TITLE, "your projects"):
        return 2
    root = slai.activate(slai.find_slai_root(args.slai_root))
    client_dir = Path(args.client_dir) if args.client_dir else HERE / "dist"
    try:
        if args.check:
            findings = ST.check_environment(root, client_dir)
            print(f"{TITLE} {__version__} on this installation:\n{ST.render(findings)}")
            return 1 if ST.blocking(findings) else 0
        if args.build or (args.dev and ST.check_client(HERE, client_dir).status != "ok"):
            print(f"Building the web client in {HERE} ...", flush=True)
            ST.build_client(HERE)
            print("Built.", flush=True)
            if args.build:
                return 0
        problems = ST.blocking(ST.check_environment(root, client_dir, agents=False))
        if problems:
            raise StartupError("; ".join(f"{p.name}: {p.detail}" for p in problems), hint=" ".join(p.fix for p in problems if p.fix) or None,
                               details={"check": "python -m applications.SPADRA --check"})
        settings = load_settings(args.config, args.data_dir, args.port, plan=args.plan, plans=args.plans)
        token = args.token or secrets.token_urlsafe(32)
        server, app = build_server(settings, token, root=root, client_dir=client_dir, host=args.host)
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2
    except AppError as exc:
        print(f"{exc.message} {exc.hint or ''}".strip(), file=sys.stderr)
        if exc.details.get("output"):
            print(exc.details["output"], file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"{TITLE} could not start: {exc.strerror or exc}. Is another copy already running? Try --port.", file=sys.stderr)
        return 1
    try:
        host, notice = start_communication()
    except Exception as exc:                                   # CommunicationStartupError in required mode: do not serve without it
        server.server_close()
        print(exc, file=sys.stderr)
        return 1
    notes = [n for n in (settings.note, notice) if n]
    stale = ST.check_client(HERE, client_dir)
    if stale.status == "warn":
        notes.append(f"{stale.detail}. {stale.fix}")
    details = [("Data", str(settings.data_dir)), ("SLAI", str(root) if root else "not found"), ("Config", str(settings.config_path)), ("Plan", settings.plan.display_name)]
    return serve(server, title=TITLE, version=__version__, url=f"http://127.0.0.1:{server.port}/?token={token}", details=details,
                 notes=notes, open_browser=not args.no_browser, on_close=None if host is None else host.stop)
