"""The object library: models saved to a folder with a summary, so they can be browsed, inserted into a project with their own parameter values, or opened as a
copy to edit. A library item is an ordinary Modeller ``.sgeo`` file; the summary (category, tags, size, the parameters a copy may set) is stored beside the model."""
from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Any

from src.utils.sgeo import SGEODocument

from . import sgeo_io as IO
from . import transfer as T
from .errors import ModellerError, ModellerNotFound
from .session import Session

CATEGORIES = ("generic", "structure", "envelope", "facade", "furniture", "equipment", "landscape", "detail")
MAX_TAGS = 12


def slug(name: str) -> str:
    s = re.sub(r"[^A-Za-z0-9._ -]+", "", name).strip().strip(".")
    s = re.sub(r"\s+", " ", s)
    if not s:
        raise ModellerError("give the library item a name")
    return s[:80]


def _summary(S: Session, name: str, category: str, tags: list[str], description: str) -> dict[str, Any]:
    d = S.model.d
    lo = [float("inf")] * 3
    hi = [float("-inf")] * 3
    from . import xform as X
    for bid, res in S.state.bodies.items():
        b = res.mesh.bounds()
        if not b:
            continue
        mat = X.world(d["objects"], d["bodies"][bid]["object"])
        for cx in (b[0][0], b[1][0]):
            for cy in (b[0][1], b[1][1]):
                for cz in (b[0][2], b[1][2]):
                    p = X.apply(mat, (cx, cy, cz))
                    lo = [min(lo[i], p[i]) for i in range(3)]
                    hi = [max(hi[i], p[i]) for i in range(3)]
    size = [hi[i] - lo[i] for i in range(3)] if lo[0] != float("inf") else None
    return {"name": name, "category": category, "tags": tags, "description": description, "unit": d["unit"], "size": size, "bodies": len(d["bodies"]),
            "parameters": T.exposed_parameters(S.model), "added": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}


def add(S: Session, folder: Path, name: str, *, category: str = "generic", tags: list[str] | None = None, description: str = "", overwrite: bool = False) -> dict[str, Any]:
    name = slug(name)
    if category not in CATEGORIES:
        raise ModellerError("category is one of %s" % ", ".join(CATEGORIES))
    tags = [str(t).strip()[:32] for t in (tags or []) if str(t).strip()][:MAX_TAGS]
    if not S.state.bodies:
        raise ModellerError("the model has no geometry to add to the library")
    folder.mkdir(parents=True, exist_ok=True)
    info = _summary(S, name, category, tags, description[:1000])
    res = IO.save_copy(S, folder / (name + ".sgeo"), overwrite=overwrite, info={"library": info})
    return {**info, "path": res["path"], "bytes": res["bytes"]}


def listing(folder: Path) -> list[dict[str, Any]]:
    out = []
    if not folder.is_dir():
        return out
    for f in sorted(folder.glob("*.sgeo")):
        try:
            doc = SGEODocument.open(f, mode="read")
            lib = (doc.metadata.get(IO.KEY_INFO) or {}).get("library")
            if not isinstance(lib, dict):
                continue
            out.append({**lib, "path": str(f), "file": f.name, "modified": f.stat().st_mtime})
        except Exception as exc:                                    # one damaged file must not hide the rest
            out.append({"name": f.stem, "file": f.name, "path": str(f), "damaged": True, "reason": str(exc)[:200]})
    return out


def path_of(folder: Path, name: str) -> Path:
    p = folder / (slug(name) + ".sgeo")
    if not p.is_file():
        raise ModellerNotFound("there is no library item %r" % name)
    return p


def open_copy(folder: Path, name: str) -> Session:
    S, _ = IO.open_file(str(path_of(folder, name)))
    S.path = None                                                   # an edit of the copy never writes over the library item
    S.meta.pop("source_sha256", None)
    S.dirty, S.saved_digest = True, None
    return S
