"""Modeller's HTTP API. Thin, like the rest of SPADRA's routes: unpack, call, return. The rules live in ``session``, ``ops`` and ``sgeo_io``.

Open models live in memory for the running application; the file on disk changes only when the person saves.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any

from ...tools.errors import BadRequest, NotFound
from ...tools.server import Request, created, file_response
from ...tools.validation import boolean, choice, text
from . import render as RN
from . import agent as AG
from . import gameexport as GX
from . import interop as IP
from . import library as LB
from . import sgeo_io as IO
from . import templates as TP
from . import transfer as T
from .errors import ModellerConflict, ModellerError
from .session import OPERATIONS, Session, jsonable

UNITS = ("mm", "cm", "m", "in", "ft")


def _dirs(app) -> tuple[Path, Path]:
    root = app.settings.data_dir / "modeller"
    return root / "models", root / "autosave"


def _resolve(app, path: str) -> str:
    """A bare or relative name lands in the models folder; an absolute path is used as given."""
    p = Path(path).expanduser()
    if not p.is_absolute():
        folder = _dirs(app)[0]
        folder.mkdir(parents=True, exist_ok=True)
        p = folder / p
    return str(p)


def _profile_path(app, path: str) -> str:
    p = Path(path).expanduser()
    return str(p if p.is_absolute() else app.settings.data_dir / "profiler" / "profiles" / p)


def _saved_models(app) -> list[dict[str, Any]]:
    """The .sgeo files in the models folder, newest first: what the Open dialog offers, so nobody has to type a path."""
    folder = _dirs(app)[0]
    out = []
    if folder.is_dir():
        for f in folder.glob("*.sgeo"):
            try:
                st = f.stat()
            except OSError:
                continue
            out.append({"name": f.name, "path": str(f), "modified": st.st_mtime, "size": st.st_size})
    return sorted(out, key=lambda r: -r["modified"])


def _library(app) -> Path:
    return app.settings.data_dir / "modeller" / "library"


def _free_name(folder: Path, name: str) -> Path:
    stem = Path(name).stem or "Model"
    p = folder / (stem + ".sgeo")
    n = 2
    while p.exists():
        p = folder / ("%s (%d).sgeo" % (stem, n))
        n += 1
    return p


def boolean_backend() -> dict[str, Any]:
    ok = all(importlib.util.find_spec(m) is not None for m in ("trimesh", "manifold3d"))
    return {"available": ok, "reason": None if ok else "Boolean cut, union and voids need the 'trimesh' and 'manifold3d' packages, which are not installed here."}


def _view(S: Session, *, full: bool = True) -> dict[str, Any]:
    out: dict[str, Any] = {"status": S.status()}
    if full:
        out["scene"] = S.run("scene", {})["result"]
        out["params"] = S.run("params", {})["result"]
        out["diagnostics"] = S.run("diagnostics", {})["result"]
    return out


def register(router) -> None:
    from ..app import SpadraApp

    @router.route("GET", "/api/modeller")
    def modeller_info(app: SpadraApp, req: Request) -> Any:
        with app.lock:
            models, auto = _dirs(app)
            return {"templates": TP.listing(), "units": list(UNITS), "operations": sorted(OPERATIONS), "boolean": boolean_backend(),
                    "open": [s.status() for s in app.modeller_sessions.all()], "models": _saved_models(app), "folders": {"models": str(models), "autosave": str(auto)},
                    "recoverable": IO.recoverable(auto), "library": LB.listing(_library(app)), "categories": list(LB.CATEGORIES), "modes": list(T.MODES),
                    "project": ({"open": True, "unit": app.project.manifest["unit"], "name": app.project.name} if app.project else {"open": False})}

    @router.route("GET", "/api/modeller/catalog")
    def modeller_catalog(app: SpadraApp, req: Request) -> Any:
        from .session import Session as _S
        from .model import Model
        return _S(Model("catalog", "mm")).run("catalog", {})["result"]

    @router.route("POST", "/api/modeller/new")
    def modeller_new(app: SpadraApp, req: Request) -> Any:
        b = req.json()
        unit = choice(b.get("unit") or (app.project.manifest["unit"] if app.project else "mm"), UNITS, "unit")
        with app.lock:
            model = TP.build(choice(b.get("template", "blank"), tuple(TP.TEMPLATES), "template"), text(b.get("name", "Model"), "name", 80), unit, b.get("values"))
            S = app.modeller_sessions.add(Session(model))
            S.dirty, S.saved_digest = True, None
            S.meta["autosave_dir"] = str(_dirs(app)[1])
            return created(_view(S))

    @router.route("POST", "/api/modeller/open")
    def modeller_open(app: SpadraApp, req: Request) -> Any:
        b = req.json()
        with app.lock:
            if b.get("recover"):
                S, rep = IO.recover(text(b["recover"], "recover", 1024))
            elif b.get("project_object"):                                        # edit the model an object was made from
                project = app.require()
                from .. import elements as E
                oid = text(b["project_object"], "project_object", 80)
                if not E.alive(project, oid):
                    raise NotFound("Element %s does not exist" % oid)
                link = E.m(E.meta_of(project, oid), T.LINK_KEY)
                if not isinstance(link, dict):
                    raise ModellerError("this object was not made from a Modeller model")
                S = T.source_session(link)
                S.meta["linked_object"] = oid
                rep = {"kind": "modeller", "warnings": [], "notes": ["opened the %s model this object was made from" % link.get("mode")], "linked_object": oid,
                       "overrides": link.get("overrides") or {}}
            elif b.get("library"):
                S = LB.open_copy(_library(app), text(b["library"], "library", 120))
                rep = {"kind": "modeller", "warnings": [], "notes": ["opened a copy of the library item: saving asks for a new name"]}
            else:
                S, rep = IO.open_file(_resolve(app, text(b.get("path"), "path", 1024)))
            S.meta["autosave_dir"] = str(_dirs(app)[1])
            app.modeller_sessions.add(S)
            return {**_view(S), "report": rep}

    @router.route("POST", "/api/modeller/import")
    def modeller_open_upload(app: SpadraApp, req: Request) -> Any:
        """Open a .sgeo the person picked on their computer with the browser's file chooser. A copy lands in the models folder (never overwriting a file there)."""
        raw = req.bytes(256 * 1024 * 1024)
        name = Path(text(req.query.get("name") or "Model.sgeo", "name", 200)).name
        if Path(name).suffix.lower() != ".sgeo":
            raise ModellerError("Modeller files use the .sgeo extension")
        if not raw:
            raise ModellerError("that file is empty")
        with app.lock:
            folder = _dirs(app)[0]
            folder.mkdir(parents=True, exist_ok=True)
            same = next((f for f in folder.glob("*.sgeo") if f.stat().st_size == len(raw) and f.read_bytes() == raw), None)     # the same file again: open the copy already there
            dest = same or _free_name(folder, name)
            if not same:
                dest.write_bytes(raw)
            try:
                S, rep = IO.open_file(str(dest))
            except Exception:
                if not same:
                    dest.unlink(missing_ok=True)
                raise
            S.meta["autosave_dir"] = str(_dirs(app)[1])
            app.modeller_sessions.add(S)
            return {**_view(S), "report": rep}

    @router.route("GET", "/api/modeller/library")
    def library_list(app: SpadraApp, req: Request) -> Any:
        with app.lock:
            return {"items": LB.listing(_library(app)), "categories": list(LB.CATEGORIES), "folder": str(_library(app))}

    @router.route("GET", "/api/modeller/{sid}")
    def modeller_state(app: SpadraApp, req: Request) -> Any:
        with app.lock:
            return _view(app.modeller_sessions.get(req.params["sid"]))

    @router.route("POST", "/api/modeller/{sid}/op")
    def modeller_op(app: SpadraApp, req: Request) -> Any:
        b = req.json()
        with app.lock:
            S = app.modeller_sessions.get(req.params["sid"])
            name = text(b.get("op"), "op", 60)
            args = b.get("args") or {}
            if not isinstance(args, dict):
                raise BadRequest("args must be an object")
            expected = b.get("expected_revision")
            out = S.run(name, args, expected_revision=int(expected) if expected is not None else None)
            if boolean(b.get("view", out.get("changed", False)), "view"):
                out.update({k: v for k, v in _view(S).items() if k != "status"})
            out["status"] = S.status()
            return out

    @router.route("POST", "/api/modeller/{sid}/preview")
    def modeller_preview(app: SpadraApp, req: Request) -> Any:
        """What an operation would do, without doing it: nothing is committed, recorded or marked as changed."""
        b = req.json()
        with app.lock:
            S = app.modeller_sessions.get(req.params["sid"])
            name = text(b.get("op"), "op", 60)
            args = b.get("args") or {}
            if not isinstance(args, dict):
                raise BadRequest("args must be an object")
            out = S.preview(name, args)
            return {"result": out["result"], "scene": RN.scene(out["model"], out["state"], detail=boolean(b.get("detail", True), "detail"))}

    @router.route("POST", "/api/modeller/{sid}/undo")
    def modeller_undo(app: SpadraApp, req: Request) -> Any:
        with app.lock:
            S = app.modeller_sessions.get(req.params["sid"])
            return {"undone": S.undo_one(), **_view(S)}

    @router.route("POST", "/api/modeller/{sid}/redo")
    def modeller_redo(app: SpadraApp, req: Request) -> Any:
        with app.lock:
            S = app.modeller_sessions.get(req.params["sid"])
            return {"redone": S.redo_one(), **_view(S)}

    @router.route("POST", "/api/modeller/{sid}/save")
    def modeller_save(app: SpadraApp, req: Request) -> Any:
        b = req.json()
        with app.lock:
            S = app.modeller_sessions.get(req.params["sid"])
            path = _resolve(app, text(b["path"], "path", 1024)) if b.get("path") else None
            S.meta["autosave_dir"] = str(_dirs(app)[1])
            res = IO.save(S, path, overwrite=b.get("overwrite"), force=boolean(b.get("force", False), "force"))
            return jsonable(res)

    @router.route("POST", "/api/modeller/{sid}/autosave")
    def modeller_autosave(app: SpadraApp, req: Request) -> Any:
        with app.lock:
            S = app.modeller_sessions.get(req.params["sid"])
            return {"autosaved": IO.autosave(S, _dirs(app)[1]), "status": S.status()}

    @router.route("POST", "/api/modeller/{sid}/close")
    def modeller_close(app: SpadraApp, req: Request) -> Any:
        b = req.json()
        with app.lock:
            S = app.modeller_sessions.get(req.params["sid"])
            if S.dirty and not boolean(b.get("discard", False), "discard"):
                raise ModellerConflict("the model has unsaved changes", details={"unsaved": True, "name": S.model.d["name"]})
            IO.discard_autosave(S, _dirs(app)[1])
            app.modeller_sessions.close(S.id)
            return {"closed": S.id}


    # ------------------------------------------------------------------------------------------------------ copies, library
    @router.route("POST", "/api/modeller/{sid}/export")
    def modeller_export(app: SpadraApp, req: Request) -> Any:
        """Save a copy to another file; the open model stays bound to its own file."""
        b = req.json()
        with app.lock:
            S = app.modeller_sessions.get(req.params["sid"])
            return IO.save_copy(S, _resolve(app, text(b.get("path"), "path", 1024)), overwrite=boolean(b.get("overwrite", False), "overwrite"))

    @router.route("GET", "/api/modeller/{sid}/export_game")
    def modeller_export_game(app: SpadraApp, req: Request) -> Any:
        """Download the open model as a GLB for a game engine or a rigging tool (parts, joints and materials kept). Nothing is changed or saved."""
        with app.lock:
            S = app.modeller_sessions.get(req.params["sid"])
            data, _ = GX.export_glb(S)
            return file_response(data, "%s.glb" % (S.model.d["name"] or "Model"), "model/gltf-binary")

    @router.route("POST", "/api/modeller/library/add")
    def library_add(app: SpadraApp, req: Request) -> Any:
        b = req.json()
        with app.lock:
            S = app.modeller_sessions.get(text(b.get("sid"), "sid", 64))
            tags = b.get("tags") or []
            if not isinstance(tags, list):
                raise BadRequest("tags must be a list")
            return created(LB.add(S, _library(app), text(b.get("name") or S.model.d["name"], "name", 80), category=choice(b.get("category", "generic"), LB.CATEGORIES, "category"),
                                  tags=tags, description=text(b.get("description", ""), "description", 1000, empty=True, multiline=True),
                                  overwrite=boolean(b.get("overwrite", False), "overwrite")))

    @router.route("POST", "/api/modeller/library/remove")
    def library_remove(app: SpadraApp, req: Request) -> Any:
        b = req.json()
        with app.lock:
            p = LB.path_of(_library(app), text(b.get("name"), "name", 120))
            p.unlink()
            return {"removed": p.name}

    @router.route("POST", "/api/modeller/library/insert")
    def library_insert(app: SpadraApp, req: Request) -> Any:
        """Put a library item into the project with its own parameter values: one SPADRA command, all or nothing."""
        b = req.json()
        with app.lock:
            project = app.require()
            S = LB.open_copy(_library(app), text(b.get("name"), "name", 120))
            payload = T.prepare(S, _options({**b, "mode": b.get("mode", "embedded")}, project))
            outcome = project.execute("modeller.send", {"payload": payload}, expected_revision=int(b["expected_revision"]) if b.get("expected_revision") is not None else None)
            return {**outcome, "project": project.summary(), "warnings": payload["warnings"]}

    # ------------------------------------------------------------------------------------------------------------ hand-off
    def _options(b: dict, project) -> dict[str, Any]:
        o = dict(b.get("options") or {})
        for k in ("mode", "overrides", "objects", "at", "rotation", "allow_open", "material", "level", "name", "file"):
            if k in b:
                o[k] = b[k]
        o["project_unit"] = project.manifest["unit"]
        return o

    @router.route("POST", "/api/modeller/{sid}/check")
    def modeller_check(app: SpadraApp, req: Request) -> Any:
        """What sending would do, without doing it: the pieces, their classes, and the reasons anything is refused."""
        b = req.json()
        with app.lock:
            S = app.modeller_sessions.get(req.params["sid"])
            project = app.project
            opts = _options(b, project) if project else {**(b.get("options") or {}), **{k: b[k] for k in ("overrides", "objects", "allow_open") if k in b}}
            try:
                p = T.prepare(S, opts)
            except ModellerError as exc:
                return {"ok": False, "reason": exc.message, "problems": (exc.details or {}).get("problems", [])}
            return {"ok": True, "pieces": [{k: v for k, v in pc.items() if k not in ("vertices", "faces")} | {"triangles": len(pc["faces"])} for pc in p["pieces"]], "warnings": p["warnings"]}

    @router.route("POST", "/api/modeller/{sid}/send")
    def modeller_send(app: SpadraApp, req: Request) -> Any:
        """Upload to SPADRA. ``close`` closes the model afterwards - only after the project accepted it (and, if it has unsaved changes, only if linked ones were saved)."""
        b = req.json()
        close = boolean(b.get("close", False), "close")
        with app.lock:
            S = app.modeller_sessions.get(req.params["sid"])
            project = app.require()
            payload = T.prepare(S, _options(b, project))
            expected = b.get("expected_revision")
            outcome = project.execute("modeller.send", {"payload": payload}, expected_revision=int(expected) if expected is not None else None)
            res: dict[str, Any] = {**outcome, "project": project.summary(), "warnings": payload["warnings"], "closed": False}
            if close:
                if S.dirty and payload["link"]["mode"] == "linked":
                    res["close_blocked"] = "the model has unsaved changes"
                else:
                    IO.discard_autosave(S, _dirs(app)[1])
                    app.modeller_sessions.close(S.id)
                    res["closed"] = True
            return res

    @router.route("POST", "/api/modeller/resync")
    def modeller_resync(app: SpadraApp, req: Request) -> Any:
        """Bring objects made from a model up to date: from an open model (``sid``) or from the file / embedded copy they are linked to. ``overrides`` change this
        copy's own parameter values."""
        b = req.json()
        with app.lock:
            project = app.require()
            from .. import elements as E
            oid = text(b.get("id"), "id", 80)
            if not E.alive(project, oid):
                raise NotFound("Element %s does not exist" % oid)
            link = E.m(E.meta_of(project, oid), T.LINK_KEY)
            if not isinstance(link, dict) or link.get("tool") != "modeller":
                raise ModellerError("this object was not made from a Modeller model")
            S = app.modeller_sessions.get(text(b["sid"], "sid", 64)) if b.get("sid") else T.source_session(link)
            place = link.get("placement") or {}
            opts = {**(link.get("options") or {}), **(b.get("options") or {}), "mode": link.get("mode", "embedded"),
                    "overrides": {**(link.get("overrides") or {}), **(b.get("overrides") or {})}, "at": place.get("at"), "rotation": place.get("rotation", 0.0),
                    "project_unit": project.manifest["unit"]}
            if opts["mode"] == "linked":
                opts["file"] = link.get("file")
                if b.get("sid") and not S.path:
                    opts["mode"] = "embedded"
            payload = T.prepare(S, opts)
            outcome = project.execute("modeller.resync", {"id": oid, "payload": payload})
            return {**outcome, "project": project.summary(), "warnings": payload["warnings"]}

    @router.route("GET", "/api/modeller-link")
    def modeller_linked(app: SpadraApp, req: Request) -> Any:
        """Does an object come from a Modeller model, and has its source moved on?"""
        with app.lock:
            project = app.require()
            from .. import elements as E
            oid = text(req.query.get("id") or "", "id", 80)
            if not E.alive(project, oid):
                raise NotFound("Element %s does not exist" % oid)
            link = E.m(E.meta_of(project, oid), T.LINK_KEY)
            if not isinstance(link, dict) or link.get("tool") != "modeller":
                return {"linked": False}
            out = {"linked": True, "mode": link.get("mode"), "model_name": link.get("model_name"), "revision": link.get("revision"), "overrides": link.get("overrides"),
                   "file": link.get("file"), "group": link.get("group"), "body": link.get("body"), "object": link.get("object")}
            try:
                out["source_changed"] = bool(T.source_changed(link).get("changed"))
            except ModellerError as exc:
                out["source_error"] = exc.message
            return out

    # --------------------------------------------------------------------------------------------------------------- Profiler
    @router.route("POST", "/api/modeller/{sid}/import_profile")
    def modeller_import_profile(app: SpadraApp, req: Request) -> Any:
        """Make a body from a Profiler region: ``from`` is an open profile (``{"sid": ...}``) or a .sdrw (``{"path": ...}``). ``kind``: extrude (``depth``), revolve
        (``angle``, ``axis_point``, ``axis_dir``) or sweep (``path_edges`` of the same profile, the section being the region)."""
        b = req.json()
        with app.lock:
            S = app.modeller_sessions.get(req.params["sid"])
            src = b.get("from") or {}
            if src.get("sid"):
                sk = app.profile_sessions.get(text(src["sid"], "sid", 64)).sk
            elif src.get("path"):
                from ..profiler import sdrw_io as PIO
                sk = PIO.open_file(_profile_path(app, text(src["path"], "path", 1024)))[0].sk
            else:
                raise BadRequest("say which profile to use: {\"from\": {\"sid\": ...}} or {\"from\": {\"path\": ...}}")
            kind = choice(b.get("kind", "extrude"), ("extrude", "revolve", "sweep"), "kind")
            unit = S.model.d["unit"]
            made = IP.profile_from_sketch(sk, unit, edges=b.get("edges"), region_index=b.get("region_index"), plane=b.get("plane", "xy"))
            name = text(b.get("name") or sk.d["name"], "name", 80)
            args = {"kind": kind, "name": name, "profile": made["profile"], "source": made["source"], "position": b.get("position"), "depth": b.get("depth", 1000),
                    **{k: b[k] for k in ("angle", "segments", "axis_point", "axis_dir") if k in b}}
            if kind == "sweep":
                args["path"] = IP.path_from_sketch(sk, unit, b.get("path_edges") or [])
            out = S.run("create_from_profiler", args)
            return {**out, **_view(S), "source": made["source"]}

    @router.route("POST", "/api/modeller/{sid}/refresh_profile")
    def modeller_refresh_profile(app: SpadraApp, req: Request) -> Any:
        """Bring a body up to date with the Profiler region it was made from (an open profile or a file); modifiers and parameters stay."""
        b = req.json()
        with app.lock:
            S = app.modeller_sessions.get(req.params["sid"])
            bid = text(b.get("body"), "body", 40)
            body = S.model.body(bid)
            meta = S.model.object(body["object"])["meta"]
            sketched = body["base"]["kind"] in IP.SKETCH_BASES
            src = meta.get("profile_source")
            if not src and not sketched:
                raise ModellerError("this body was not made from a Profiler profile")
            frm = b.get("from") or {}
            if frm.get("sid"):
                sk = app.profile_sessions.get(text(frm["sid"], "sid", 64)).sk
            elif frm.get("path"):
                from ..profiler import sdrw_io as PIO
                sk = PIO.open_file(_profile_path(app, text(frm["path"], "path", 1024)))[0].sk
            else:
                raise BadRequest("say which profile to refresh from: {\"from\": {\"sid\": ...}} or {\"from\": {\"path\": ...}}")
            if sketched:                                                               # a recovered (or any sketched) feature: its sketch stays lines, arcs and circles, its sizes stay parameters
                got = IP.rings_from_sketch(sk, S.model.d["unit"])
                out = S.run("set_sketch", {"body": bid, **got})
                return {**out, **_view(S), "source": got["source"]}
            made = IP.profile_from_sketch(sk, S.model.d["unit"], edges=src.get("edges") or None, plane=body["base"]["profile"].get("plane", "xy"))
            out = S.run("set_profile", {"body": bid, "profile": made["profile"], "source": made["source"]})
            return {**out, **_view(S), "source": made["source"]}

    @router.route("POST", "/api/modeller/{sid}/sketch_to_profiler")
    def modeller_sketch(app: SpadraApp, req: Request) -> Any:
        """Open the sketch a feature is made from in Profiler, as lines, arcs and circles; ``refresh_profile`` brings the changed drawing back. The model does not change."""
        b = req.json()
        with app.lock:
            S = app.modeller_sessions.get(req.params["sid"])
            P, info = IP.sketch_session(S, text(b.get("body"), "body", 40), text(b["name"], "name", 80) if b.get("name") else None)
            app.profile_sessions.add(P)
            from ..profiler import api as PA
            return {"profiler": PA._view(P), **info}

    @router.route("POST", "/api/modeller/{sid}/section_to_profiler")
    def modeller_section(app: SpadraApp, req: Request) -> Any:
        """Cut a body with a plane and open the outline in Profiler as a new drawing."""
        b = req.json()
        with app.lock:
            S = app.modeller_sessions.get(req.params["sid"])
            P, info = IP.section_session(S, text(b.get("body"), "body", 40), choice(b.get("axis", "z"), ("x", "y", "z"), "axis"), float(b.get("offset", 0.0)),
                                         text(b["name"], "name", 80) if b.get("name") else None)
            app.profile_sessions.add(P)
            from ..profiler import api as PA
            return {"profiler": PA._view(P), **info}

    # --------------------------------------------------------------------------------------------------------------- assistant
    @router.route("GET", "/api/modeller/{sid}/assistant")
    def modeller_assistant(app: SpadraApp, req: Request) -> Any:
        with app.lock:
            return AG.store(app.modeller_sessions.get(req.params["sid"])).view()

    @router.route("POST", "/api/modeller/{sid}/assistant")
    def modeller_assistant_ask(app: SpadraApp, req: Request) -> Any:
        with app.lock:
            S = app.modeller_sessions.get(req.params["sid"])
            return {"message": AG.ask(S, text(req.json().get("request"), "request", 2000)), **AG.store(S).view()}

    @router.route("POST", "/api/modeller/{sid}/assistant/{pid}/approve")
    def modeller_assistant_approve(app: SpadraApp, req: Request) -> Any:
        b = req.json()
        with app.lock:
            S = app.modeller_sessions.get(req.params["sid"])
            out = AG.approve(S, req.params["pid"], expected_revision=b.get("expected_revision"))
            return {**out, **_view(S), **AG.store(S).view()}

    @router.route("POST", "/api/modeller/{sid}/assistant/{pid}/reject")
    def modeller_assistant_reject(app: SpadraApp, req: Request) -> Any:
        with app.lock:
            S = app.modeller_sessions.get(req.params["sid"])
            return {"proposal": AG.reject(S, req.params["pid"]), **AG.store(S).view()}
