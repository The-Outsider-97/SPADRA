"""``.sgeo`` persistence for Modeller: atomic save, versioned schema, corruption detection, autosave / crash recovery, and import of plain SGEO files.

The *authoritative* data is the model (parameters, objects, bodies with their dimensions, modifier stacks, voids, references, revisions, provenance), stored
compressed in SGEO document metadata under ``modeller:model`` with a SHA-256 over its canonical JSON - the same pattern Profiler uses for ``.sdrw``. The ordinary
SGEO objects written next to it (one group per object, one triangle mesh per body) are a *derived view*, so the file also opens in any SGEO viewer and in
SPADRA's project; they are regenerated on every save and never read back as the source of truth. A file that Modeller did not write (plain SGEO) is imported
into an editable model, and what could not be imported is listed, never dropped silently.
All file writes go through SGEO's own atomic, verify-before-publish save: a failed save leaves the previous file untouched.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import time
import zlib
from pathlib import Path
from typing import Any

from src.utils.sgeo import SGEODocument
from src.utils.spatial_formats.common.errors import ConflictError, SpatialFormatError

from . import geom as G
from . import xform as X
from .errors import ModellerConflict, ModellerError, ModellerNotFound
from .model import SCHEMA, Model
from .session import Session

SCHEMA_VERSION = 1                   # bump when the stored model layout changes; MIGRATIONS upgrades older files
KEY_MODEL = "modeller:model"
KEY_INFO = "modeller:info"
CHUNK = 400_000                      # characters per metadata string (the container limit is 1,000,000)
MAX_JSON = 60 * 1024 * 1024
MIGRATIONS: dict[int, Any] = {}      # from_version -> fn(model_dict) -> model_dict (none yet: v1 is the first schema)
AUTOSAVE_EXT = ".autosave.sgeo"


def canonical(d: dict) -> bytes:
    return json.dumps(d, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")


def encode_model(model: Model) -> dict[str, Any]:
    raw = canonical(model.to_dict())
    if len(raw) > MAX_JSON:
        raise ModellerError("the model is too large to save (%d MB; limit %d MB)" % (len(raw) // 2**20, MAX_JSON // 2**20))
    text = base64.b64encode(zlib.compress(raw, 6)).decode("ascii")
    return {"encoding": "zlib+base64", "schema": SCHEMA, "schema_version": SCHEMA_VERSION, "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest(),
            "chunks": [text[i:i + CHUNK] for i in range(0, len(text), CHUNK)]}


def decode_model(blob: Any) -> tuple[Model, list[str]]:
    """The model and a list of notes (migrations applied). Raises ``ModellerError`` naming the damage if the stored data fails any check."""
    if not isinstance(blob, dict) or blob.get("encoding") != "zlib+base64" or not isinstance(blob.get("chunks"), list):
        raise ModellerError("the Modeller data in this file is damaged or not in a known encoding")
    ver = blob.get("schema_version")
    if not isinstance(ver, int):
        raise ModellerError("the Modeller data has no schema version")
    if ver > SCHEMA_VERSION:
        raise ModellerError("this file was written by a newer Modeller (data version %d; this one reads up to %d): update Modeller to open it" % (ver, SCHEMA_VERSION))
    try:
        raw = zlib.decompress(base64.b64decode("".join(blob["chunks"]).encode("ascii"), validate=True), 0, MAX_JSON + 1)
    except Exception as exc:
        raise ModellerError("the Modeller data in this file is corrupt (%s)" % type(exc).__name__)
    if len(raw) > MAX_JSON:
        raise ModellerError("the Modeller data is larger than the %d MB limit" % (MAX_JSON // 2**20))
    if hashlib.sha256(raw).hexdigest() != blob.get("sha256") or len(raw) != blob.get("bytes"):
        raise ModellerError("the Modeller data in this file does not match its checksum: the file was modified or damaged")
    try:
        data = json.loads(raw.decode("utf-8"))
    except ValueError:
        raise ModellerError("the Modeller data is not valid JSON")
    notes: list[str] = []
    while ver < SCHEMA_VERSION:
        fn = MIGRATIONS.get(ver)
        if fn is None:
            raise ModellerError("no upgrade path from Modeller data version %d" % ver)
        data = fn(data)
        ver += 1
        notes.append("upgraded stored data to version %d" % ver)
    return Model.from_dict(data), notes


# --------------------------------------------------------------------------------------------------------- derived scene
def build_document(S: Session, *, info: dict | None = None) -> SGEODocument:
    """The SGEO package for the session's committed model: derived objects plus the authoritative blob."""
    model = S.model
    d = model.d
    doc = SGEODocument.new(d["name"], unit=d["unit"], document_id=d["id"])
    gid: dict[str, str] = {}
    done: set[str] = set()

    def add(oid: str) -> None:
        if oid in done:
            return
        o = d["objects"][oid]
        if o["parent"] is not None:
            add(o["parent"])
        t = o["transform"]
        gid[oid] = doc.add_group(o["name"], parent=gid.get(o["parent"]), transform=X.flat(X.from_trs(t["pos"], t["rot"], t["scale"])),
                                 metadata={"modeller:object": oid, "modeller:category": o["category"]})
        done.add(oid)
    for oid in d["objects"]:
        add(oid)
    for bid, res in S.state.bodies.items():
        if not res.mesh.f:
            continue
        b = d["bodies"][bid]
        t = G.triangulate(res.mesh)
        rep = S.state.reports.get(bid, {})
        doc.add_mesh(t["vertices"], t["triangles"], name=b["name"], parent=gid[b["object"]],
                     metadata={"modeller:body": bid, "modeller:class": rep.get("class", "unknown"), "modeller:representation": rep.get("representation", "unspecified")})
    meta = {KEY_MODEL: encode_model(model),
            KEY_INFO: {"app": "SPADRA Modeller", "schema": SCHEMA, "schema_version": SCHEMA_VERSION, "unit": d["unit"], "saved_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                       "digest": model.digest(), "revision": d["revision"], **(info or {})}}
    doc.set_metadata(meta)
    return doc


def _check_path(path: str | os.PathLike, *, must_exist: bool = False) -> Path:
    p = Path(path)
    if not str(path).strip():
        raise ModellerError("choose a file name")
    if p.suffix.lower() != ".sgeo":
        raise ModellerError("Modeller files use the .sgeo extension")
    if p.exists() and p.is_dir():
        raise ModellerError("%s is a folder" % p)
    if must_exist and not p.is_file():
        raise ModellerNotFound("file not found: %s" % p)
    if not p.parent.exists():
        raise ModellerError("the folder %s does not exist" % p.parent)
    return p


def save(S: Session, path: str | None = None, *, overwrite: bool | None = None, force: bool = False) -> dict[str, Any]:
    """Save / Save As, atomic and verified (see the module doc). Saving over a file that changed on disk since it was opened or saved raises a conflict
    (``force`` overrides) rather than silently losing the other writer's work."""
    with S.lock:
        if path is None and S.path is None:
            raise ModellerError("this model has not been saved yet: choose a file name (Save As)")
        target = _check_path(path or S.path or "")
        same = S.path is not None and Path(S.path).absolute() == target.absolute()
        if overwrite is None:
            overwrite = same
        if target.exists() and not overwrite:
            raise ModellerConflict("%s already exists: choose another name or confirm replacing it" % target.name, details={"exists": True, "path": str(target)})
        doc = build_document(S)
        kw: dict[str, Any] = {"overwrite": bool(overwrite), "force": force}
        if same and S.meta.get("source_sha256") and not force:
            kw["expected_sha256"] = S.meta["source_sha256"]
        if target.exists() and not same:
            kw["force"] = True
        try:
            res = doc.save(target, **kw)
        except ConflictError as exc:
            raise ModellerConflict("the file changed on disk since you opened it (%s). Save As a new name, or reload it." % (exc.args[0] if exc.args else "conflict"),
                                   details={"path": str(target)})
        except SpatialFormatError as exc:
            raise ModellerError("the file could not be saved: %s" % (exc.args[0] if exc.args else exc))
        except OSError as exc:
            raise ModellerError("the file could not be written: %s" % exc.strerror)
        S.path = str(res.path)
        S.meta["source_sha256"] = res.sha256
        S.mark_saved()
        discard_autosave(S)
        return {"path": S.path, "bytes": res.size, "sha256": res.sha256, "replaced": res.replaced, "status": S.status()}


def open_file(path: str, *, user: str = "user") -> tuple[Session, dict[str, Any]]:
    """Open a ``.sgeo``. Modeller files restore the exact model; any other SGEO file is imported into an editable model."""
    p = _check_path(path, must_exist=True)
    try:
        doc = SGEODocument.open(p, mode="read")
    except (SpatialFormatError, zlib.error) as exc:
        raise ModellerError("%s is not a readable SGEO file: %s" % (p.name, exc.args[0] if exc.args else exc))
    meta = doc.metadata
    report: dict[str, Any] = {"path": str(p), "kind": "modeller", "warnings": [], "notes": []}
    if KEY_MODEL in meta:
        model, notes = decode_model(meta[KEY_MODEL])
        report["notes"] += notes
        info = meta.get(KEY_INFO) or {}
        if info.get("digest") and info["digest"] != model.digest():
            report["warnings"].append("the stored summary does not match the model: the file was edited by another program; the stored model was used")
        if model.d["id"] != doc.document_id:
            model.d["id"] = doc.document_id
    else:
        model, rep = import_document(doc)
        report["kind"] = "imported"
        report.update({k: v for k, v in rep.items() if k not in ("warnings", "notes")})
        report["warnings"] += rep["warnings"]
        report["notes"] += rep["notes"]
    S = Session(model, path=str(p), user=user)
    S.meta["source_sha256"] = doc.source_sha256
    S.saved_digest = model.digest()
    if report["kind"] == "imported":
        S.dirty, S.saved_digest = True, None
    return S, report


def import_document(doc: Any) -> tuple[Model, dict[str, Any]]:
    """Make an editable model from a plain SGEO scene. Boxes, spheres and cylinders become parametric primitives; triangle meshes become editable meshes;
    B-reps are kept as they are (their faces can be selected, referenced, cut and recovered as features, but the surfaces themselves are not edited); groups keep the hierarchy and transforms.
    NURBS objects, and B-reps SGEO cannot tessellate, are skipped and named in ``skipped`` with the reason."""
    unit = doc.unit
    if unit not in ("mm", "cm", "m", "in", "ft"):
        raise ModellerError("this file uses the unit %r, which Modeller does not edit; export it in mm, cm, m, in or ft" % unit)
    model = Model(doc.name or "Imported", unit)
    model.d["id"] = doc.document_id
    mapping: dict[str, str] = {}
    skipped: list[dict] = []
    warnings: list[str] = []
    scene = doc.model
    objs = {o["id"]: o for o in scene.objects}

    def make(sid: str) -> str | None:
        if sid in mapping:
            return mapping[sid]
        o = objs[sid]
        parent = make(o["parent"]) if o.get("parent") else None
        pos, rot, scale, ok = X.decompose(o.get("transform") or X.flat(X.identity()))
        if not ok:
            warnings.append("object %r has a sheared transform; its shear was dropped" % o.get("name"))
        g = o.get("geometry")
        offset = [0.0, 0.0, 0.0]
        base = None
        if g is not None:
            k = g["kind"]
            if k == "box":
                w, dd, h = g["size"]
                base = {"kind": "box", "args": {"width": w, "depth": dd, "height": h}}
                offset = [g["center"][0], g["center"][1], g["center"][2] - h / 2]
            elif k == "sphere":
                base = {"kind": "sphere", "args": {"radius": g["radius"]}}
                offset = list(g["center"])
            elif k == "cylinder":
                base = {"kind": "cylinder", "args": {"radius": g["radius"], "height": g["height"]}}
                offset = [g["center"][0], g["center"][1], g["center"][2] - g["height"] / 2]
            elif k == "mesh":
                pm = G.PolyMesh()
                for i, v in enumerate(g["vertices"]):
                    pm.vertex("v%d" % i, v)
                for i, f in enumerate(g["faces"]):
                    pm.face("f%d" % i, ["v%d" % j for j in f])
                base = {"kind": "mesh", "mesh": pm.to_dict()}
            elif k == "brep":                                                          # kept exactly as it came; the body's mesh is SGEO's own tessellation with one name per B-rep face
                from . import feature as FT
                try:
                    FT.imported_mesh(g, 48)
                    base = {"kind": "sgeo_brep", "args": {"segments": 48}, "brep": g}
                except ModellerError as exc:
                    skipped.append({"id": sid, "name": o.get("name"), "kind": k, "reason": str(exc)})
            else:
                skipped.append({"id": sid, "name": o.get("name"), "kind": k, "reason": "%s geometry cannot be edited in Modeller yet" % k})
                if k in ("point", "segment"):
                    skipped[-1]["reason"] = "a %s is not a body" % k
        if base is not None and (offset != [0.0, 0.0, 0.0]):
            # keep the parametric primitive centred where it was: offset the object by the primitive's own offset (in its local frame)
            local = X.from_trs(pos, rot, scale)
            pos = list(X.apply(local, offset))
        oid = model.add_object(o.get("name") or "Object", parent=parent, transform={"pos": pos, "rot": rot, "scale": scale},
                               category=((o.get("metadata") or {}).get("modeller:category") or "generic"))
        mapping[sid] = oid
        if base is not None:
            model.add_body(oid, base, name=o.get("name") or "Body")
        return oid
    for sid in objs:
        make(sid)
    return model, {"warnings": warnings, "notes": ["imported from a plain SGEO file (no editable Modeller data was stored in it)"], "skipped": skipped, "objects": len(mapping)}


# ------------------------------------------------------------------------------------------------------- autosave / recovery
def _autosave_path(S: Session, folder: str | os.PathLike) -> Path:
    return Path(folder) / (S.model.d["id"] + AUTOSAVE_EXT)


def autosave(S: Session, folder: str | os.PathLike) -> dict[str, Any] | None:
    """Write a recovery copy when there are unsaved changes (a cheap no-op otherwise). Never touches the person's own file."""
    with S.lock:
        if not S.dirty:
            return None
        dg = S.model.digest()
        if S.autosave_digest == dg:
            return None
        folder = Path(folder)
        folder.mkdir(parents=True, exist_ok=True)
        target = _autosave_path(S, folder)
        doc = build_document(S, info={"autosave": True, "origin_path": S.path, "origin_name": S.model.d["name"]})
        res = doc.save(target, overwrite=True, force=True, allow_any_suffix=True)
        S.autosave_digest = dg
        return {"path": str(target), "bytes": res.size, "revision": S.model.d["revision"]}


def discard_autosave(S: Session, folder: str | os.PathLike | None = None) -> None:
    folder = folder or S.meta.get("autosave_dir")
    if not folder:
        return
    try:
        _autosave_path(S, folder).unlink()
    except OSError:
        pass
    S.autosave_digest = None


def recoverable(folder: str | os.PathLike) -> list[dict[str, Any]]:
    """Autosave files left behind by a crash or a close without saving, newest first."""
    out = []
    f = Path(folder)
    if not f.is_dir():
        return out
    for p in f.glob("*" + AUTOSAVE_EXT):
        try:
            doc = SGEODocument.open(p, mode="read")
            info = doc.metadata.get(KEY_INFO) or {}
            origin = info.get("origin_path")
            out.append({"path": str(p), "name": info.get("origin_name") or doc.name, "origin_path": origin, "saved_at": info.get("saved_at"), "mtime": p.stat().st_mtime,
                        "newer_than_original": bool(origin and Path(origin).exists() and p.stat().st_mtime > Path(origin).stat().st_mtime) or not origin or not Path(origin).exists()})
        except Exception as exc:
            out.append({"path": str(p), "damaged": True, "reason": str(exc)[:200], "mtime": p.stat().st_mtime})
    out.sort(key=lambda r: -r["mtime"])
    return out


def recover(path: str, *, user: str = "user") -> tuple[Session, dict[str, Any]]:
    """Open an autosave as an unsaved session bound to the original file name."""
    p = Path(path)
    if not p.is_file():
        raise ModellerNotFound("file not found: %s" % p)
    doc = SGEODocument.open(p, mode="read")
    info = doc.metadata.get(KEY_INFO) or {}
    if KEY_MODEL not in doc.metadata:
        raise ModellerError("%s holds no Modeller data" % p.name)
    model, notes = decode_model(doc.metadata[KEY_MODEL])
    S = Session(model, path=info.get("origin_path") if info.get("origin_path") and Path(info["origin_path"]).parent.exists() else None, user=user)
    S.meta["source_sha256"] = None
    S.meta["recovered_from"] = str(path)
    S.dirty, S.saved_digest = True, None
    return S, {"kind": "modeller", "recovered": True, "notes": notes, "warnings": []}


def save_copy(S: Session, path: str | os.PathLike, *, overwrite: bool = False, info: dict | None = None) -> dict[str, Any]:
    """Write the model to another file without changing which file the session is bound to or marking it saved (Save a Copy, library, export)."""
    with S.lock:
        target = _check_path(path)
        if target.exists() and not overwrite:
            raise ModellerConflict("%s already exists: choose another name or confirm replacing it" % target.name, details={"exists": True, "path": str(target)})
        doc = build_document(S, info=info)
        try:
            res = doc.save(target, overwrite=bool(overwrite), force=True)
        except SpatialFormatError as exc:
            raise ModellerError("the file could not be saved: %s" % (exc.args[0] if exc.args else exc))
        except OSError as exc:
            raise ModellerError("the file could not be written: %s" % exc.strerror)
        return {"path": str(res.path), "bytes": res.size, "sha256": res.sha256}


def session_from_blob(blob: Any, *, user: str = "user") -> Session:
    """A session for a model stored in a project object (the embedded copy), checked like a file."""
    model, _ = decode_model(blob)
    S = Session(model, user=user)
    S.saved_digest = model.digest()
    return S
