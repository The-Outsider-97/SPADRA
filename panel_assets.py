"""Custom 3D panels for windows and doors: an imported ``.sgeo`` file that is the leaf (the sash or door leaf), not the whole hosted element.

Ownership
    The frame (``opening_profile``) is the frame. The *panel* is what a leaf is made of: the generated glass or slab, or an asset the person chose. One asset is
    one leaf. A file that holds a complete window (frame, sash and glass in one) is a baked assembly: it is refused as a leaf when it does not fit the leaf, and it
    is never silently treated as operable, because SPADRA moves exactly the sashes its operation descriptors name and an asset is only ever placed inside one.

Assets are managed, not linked
    An imported file is validated, converted to metres, centred and stored *inside the project manifest* (``panel_assets``) as compact binary buffers, with the
    file's SHA-256 and a revision. The project folder therefore carries everything it needs: no path to the original file is kept or needed. Importing the same
    bytes again reuses the asset; replacing an asset's content keeps its id (every element that uses it follows) and bumps its revision. The manifest is part of
    the undo snapshot, so every import, assignment, replacement and removal is one undoable step, and a failed import changes nothing.

Panel-local coordinates
    Origin at the centre of the leaf rectangle, at mid thickness. ``+x`` along the wall (the wall's start to its end), ``+y`` across the wall (toward the far, left
    face of the wall's path), ``+z`` up. An asset is authored in the same convention (width along x, thickness along y, height along z) and is centred on its own
    bounding box on import. ``panel_rotation`` turns it in the wall plane (about y) in quarter turns, ``panel_mirror`` reverses x, ``panel_face`` (+1/-1) turns it
    half a turn about z (which is what flipping a wall does, so the panel keeps its face toward the room), ``panel_dx/dy/dz`` offset it (metres in the model, mm in the UI).

Fit
    ``intrinsic``: the asset keeps its own size and must fit the leaf. ``contain``: a *uniform* scale (the asset's proportions are never changed) so it fills the
    leaf as far as its proportions allow; its depth scales with it. There is no non-uniform stretch: a panel whose proportions do not suit the leaf is refused with
    the numbers, not deformed. SGEO families with builtin generators exist in the format, but SPADRA does not regenerate an imported family's parameters; the
    imported panel is the tessellated result (documented limitation: parametric panels are SPADRA's own generated ones).

Limits
    SGEO stores one material per object and a mesh carries only vertices, faces and UVs, so a hosted element has one material. An asset with several material groups
    keeps its groups (names and colours) for information and is built as the element's single material; the dominant group is reported.
"""
from __future__ import annotations

import base64
import hashlib
import math
import sys
import time
from array import array
from collections import OrderedDict
from typing import Any, Mapping, Sequence

from ..tools.errors import BadRequest, NotFound
from . import window_ops as WO

KEY = "panel_assets"
MAX_ASSET_BYTES = 32 * 1024 * 1024
MAX_OBJECTS = 500
MAX_VERTICES = 200_000
MAX_TRIANGLES = 400_000
MIN_SIZE = 0.005                      # m: a panel smaller than this in any direction is not a panel (probably the wrong unit)
MAX_SIZE = 10.0
MIN_SCALE, MAX_SCALE = 0.01, 100.0
WELD = 1e-7                           # m: vertices closer than this are one vertex when topology is checked
TOL = 1e-6
FITS = ("intrinsic", "contain")
ROTATIONS = (0, 90, 180, 270)
UNIT_M = {"mm": 0.001, "cm": 0.01, "m": 1.0, "in": 0.0254, "ft": 0.3048}
GLAZING_NAMES = ("glazing", "glass")
SCOPES = ("instance", "type")
OPTION_KEYS = ("panel_fit", "panel_rotation", "panel_mirror", "panel_face", "panel_dx", "panel_dy", "panel_dz", "panel_glazing")

_CACHE: "OrderedDict[tuple[str, int, str], tuple[list[list[float]], list[list[int]]]]" = OrderedDict()
_CACHE_MAX = 24


def _m(meta: Mapping[str, Any], key: str, default: Any = None) -> Any:
    return WO.m(meta, key, default)


# ---------------------------------------------------------------------------------------------------------------------- storing
def _pack(values: Sequence[float | int], code: str) -> str:
    a = array(code, values)
    if sys.byteorder == "big":
        a.byteswap()
    return base64.b64encode(a.tobytes()).decode("ascii")


def _unpack(data: str, code: str) -> array:
    a = array(code)
    a.frombytes(base64.b64decode(data))
    if sys.byteorder == "big":
        a.byteswap()
    return a


def _store(project: Any) -> dict[str, dict[str, Any]]:
    return project.manifest.setdefault(KEY, {})


def asset(project: Any, aid: Any) -> dict[str, Any] | None:
    rec = _store(project).get(str(aid)) if aid else None
    return rec if isinstance(rec, dict) else None


def asset_ids_in_use(project: Any) -> dict[str, list[str]]:
    """Asset id → the elements (ids) that use it, on the whole leaf or on one sash."""
    from . import elements as E
    use: dict[str, list[str]] = {}
    for oid in E.all_ids(project.model):
        meta = project.model.get(oid)["metadata"]
        found = {_m(meta, "panel_asset")} | {o.get("asset") for o in WO.overrides_of(meta).values()}
        if _m(meta, "category") == "curtainwall":                                           # the window fields and door fields of a curtain wall
            found = found | {(_m(meta, "window") or {}).get("panel_asset")} | {(v.get("win") or {}).get("panel_asset") for v in (_m(meta, "panels") or {}).values()}
        for aid in found:
            if aid:
                use.setdefault(str(aid), []).append(oid)
    return use


def mesh_of(rec: Mapping[str, Any]) -> tuple[list[list[float]], list[list[int]]]:
    """The asset's canonical mesh (metres, centred), decoded once and kept while the asset's id, revision and hash stay the same."""
    key = (str(rec["id"]), int(rec["revision"]), str(rec["source"]["sha256"]))
    hit = _CACHE.get(key)
    if hit is not None:
        _CACHE.move_to_end(key)
        return hit
    try:
        flat = _unpack(rec["v"], "f")
        idx = _unpack(rec["f"], "I")
        nv = len(flat) // 3
        if len(flat) != 3 * int(rec["counts"]["vertices"]) or len(idx) != 3 * int(rec["counts"]["triangles"]) or (len(idx) and max(idx) >= nv):
            raise ValueError("buffer sizes do not match the recorded counts")
        if not all(math.isfinite(c) for c in flat):
            raise ValueError("non-finite coordinate")
    except (KeyError, ValueError, TypeError) as exc:
        raise BadRequest(f"The panel asset '{rec.get('name', rec.get('id'))}' is damaged in this project ({exc})", hint="Replace it with the original .sgeo file or remove it") from exc
    mesh = ([[flat[i], flat[i + 1], flat[i + 2]] for i in range(0, len(flat), 3)], [[idx[i], idx[i + 1], idx[i + 2]] for i in range(0, len(idx), 3)])
    _CACHE[key] = mesh
    while len(_CACHE) > _CACHE_MAX:
        _CACHE.popitem(last=False)
    return mesh


# ---------------------------------------------------------------------------------------------------------------------- reading a file
def _signed_volume(verts: Sequence[Sequence[float]], faces: Sequence[Sequence[int]]) -> float:
    total = 0.0
    for a, b, c in faces:
        p, q, r = verts[a], verts[b], verts[c]
        total += (p[0] * (q[1] * r[2] - q[2] * r[1]) - p[1] * (q[0] * r[2] - q[2] * r[0]) + p[2] * (q[0] * r[1] - q[1] * r[0])) / 6.0
    return total


def _edge_report(verts: Sequence[Sequence[float]], faces: Sequence[Sequence[int]]) -> tuple[int, int, int]:
    """(open edges, non-manifold edges, degenerate triangles), with coincident vertices welded first."""
    weld: dict[tuple[int, int, int], int] = {}
    ident = [weld.setdefault((round(v[0] / WELD), round(v[1] / WELD), round(v[2] / WELD)), len(weld)) for v in verts]
    edges: dict[tuple[int, int], int] = {}
    degenerate = 0
    for a, b, c in faces:
        ia, ib, ic = ident[a], ident[b], ident[c]
        p, q, r = verts[a], verts[b], verts[c]
        ux, uy, uz, vx, vy, vz = q[0] - p[0], q[1] - p[1], q[2] - p[2], r[0] - p[0], r[1] - p[1], r[2] - p[2]
        cx, cy, cz = uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx
        if ia == ib or ib == ic or ia == ic or cx * cx + cy * cy + cz * cz < 1e-20:
            degenerate += 1
            continue
        for u, w in ((ia, ib), (ib, ic), (ic, ia)):
            k = (u, w) if u < w else (w, u)
            edges[k] = edges.get(k, 0) + 1
    return sum(1 for n in edges.values() if n == 1), sum(1 for n in edges.values() if n > 2), degenerate


def _hex(linear: Any) -> str | None:
    """An SGEO material's linear RGB(A) base colour as an sRGB ``#rrggbb`` (None when it has none)."""
    try:
        rgb = [float(c) for c in linear[:3]]
    except (TypeError, ValueError):
        return None
    srgb = [12.92 * c if c <= 0.0031308 else 1.055 * c ** (1 / 2.4) - 0.055 for c in (min(1.0, max(0.0, c)) for c in rgb)]
    return "#" + "".join(f"{round(c * 255):02x}" for c in srgb)


def read(raw: bytes, name: str = "panel.sgeo", *, keep_origin: bool = False) -> dict[str, Any]:
    """Validate an ``.sgeo`` file as a panel and return its canonical record. The file is only ever parsed as data. Raises ``BadRequest`` with what is wrong and what to do.
    A panel is centred on its bounding box; with ``keep_origin`` (a handle, whose origin is where it is turned and mounted) the file's own origin is kept and the box is recorded as ``lo`` / ``hi``."""
    from src.utils.sgeo import SGEODocument
    from . import elements as E
    if not isinstance(raw, (bytes, bytearray)) or not raw:
        raise BadRequest("The panel file is empty")
    if len(raw) > MAX_ASSET_BYTES:
        raise BadRequest(f"The panel file is {len(raw) / 1048576:.1f} MB; a panel may be at most {MAX_ASSET_BYTES // 1048576} MB", hint="Simplify the model or reduce its triangle count")
    try:
        doc = SGEODocument.from_bytes(bytes(raw), mode="read")
    except Exception as exc:                                                    # damaged, not SGEO, wrong version, over a package limit: the reader says which
        raise BadRequest(f"'{name}' is not a readable SGEO file: {exc}", hint="Choose a .sgeo file saved by SPADRA, the Modeller or another SLAI app") from exc
    unit = str(doc.unit)
    if unit not in UNIT_M:
        raise BadRequest(f"The panel file uses the unit '{unit}', which SPADRA cannot convert", hint="Save it in mm, cm, m, in or ft")
    k = UNIT_M[unit]
    geometric = [i for i in E.all_ids(doc) if doc.get(i).get("geometry")]
    if not geometric:
        raise BadRequest("The panel file holds no geometry", hint="Model the panel as a solid and save it again")
    if len(geometric) > MAX_OBJECTS:
        raise BadRequest(f"The panel file holds {len(geometric)} objects; a panel may have at most {MAX_OBJECTS}", hint="Merge the parts of the panel into fewer objects")
    verts: list[list[float]] = []
    faces: list[list[int]] = []
    groups: list[dict[str, Any]] = []
    region: list[float] | None = None
    warnings: list[str] = []
    for oid in geometric:
        obj = doc.get(oid)
        label = obj.get("name") or oid
        try:
            tess = doc.tessellate(oid)
            t = doc.world_transform(oid)
        except Exception as exc:
            raise BadRequest(f"The object '{label}' in the panel file cannot be built: {exc}") from exc
        base = len(verts)
        local = [[(t[0] * x + t[1] * y + t[2] * z + t[3]) * k, (t[4] * x + t[5] * y + t[6] * z + t[7]) * k, (t[8] * x + t[9] * y + t[10] * z + t[11]) * k] for x, y, z in tess["vertices"]]
        if not all(math.isfinite(c) for v in local for c in v):
            raise BadRequest(f"The object '{label}' has a coordinate that is not a finite number", hint="Repair the model and save it again")
        tri = [[int(f[0]), int(f[1]), int(f[2])] for f in tess["faces"]]
        if any(min(f) < 0 or max(f) >= len(local) for f in tri):
            raise BadRequest(f"The object '{label}' has a face that points at a vertex that does not exist", hint="Repair the mesh and save it again")
        if tri and _signed_volume(local, tri) < 0:                              # faces wound inward: turned the right way round rather than refused
            tri = [[a, c, b] for a, b, c in tri]
            warnings.append(f"The faces of '{label}' pointed inward; they were turned outward")
        tags = " ".join(f"{key} {v}" for key, v in (obj.get("metadata") or {}).items()).lower()
        glazing = any(g in str(label).lower() for g in GLAZING_NAMES) or "panel:role glazing" in tags
        if glazing and local:
            lo, hi = [min(v[i] for v in local) for i in range(3)], [max(v[i] for v in local) for i in range(3)]
            region = [lo[0], lo[2], hi[0], hi[2]] if region is None else [min(region[0], lo[0]), min(region[1], lo[2]), max(region[2], hi[0]), max(region[3], hi[2])]
        try:
            material = doc.material_of(oid)
        except Exception:
            material = None
        groups.append({"name": str(material["name"]) if isinstance(material, Mapping) and material.get("name") else str(label), "color": _hex(material.get("base_color")) if isinstance(material, Mapping) else None,
                       "faces": [len(faces), len(faces) + len(tri)], "glazing": glazing})
        verts += local
        faces += [[a + base, b + base, c + base] for a, b, c in tri]
        if len(verts) > MAX_VERTICES or len(faces) > MAX_TRIANGLES:
            raise BadRequest(f"The panel has more than {MAX_VERTICES:,} vertices or {MAX_TRIANGLES:,} triangles", hint="Reduce its detail before importing it")
    if not faces:
        raise BadRequest("The panel file holds no surfaces", hint="A panel needs solid geometry, not only points or lines")
    lo = [min(v[i] for v in verts) for i in range(3)]
    hi = [max(v[i] for v in verts) for i in range(3)]
    size = [hi[i] - lo[i] for i in range(3)]
    open_edges, non_manifold, degenerate = _edge_report(verts, faces)
    if non_manifold and keep_origin:                                            # a handle is built from parts that touch (a plate and its grip); it is only drawn, never cut or quantified
        warnings.append(f"{non_manifold} edge(s) are shared by more than two faces, where parts of the handle touch")
    elif non_manifold:
        raise BadRequest(f"The panel has {non_manifold} edges shared by more than two faces", hint="Make each part a manifold solid and save it again")
    if open_edges:
        raise BadRequest(f"The panel is not a closed solid: {open_edges} edges have a face on one side only", hint="Close the holes in the mesh; a panel is cut, scheduled and quantified as a solid")
    if degenerate > len(faces) // 4:
        raise BadRequest(f"{degenerate} of the panel's {len(faces)} triangles have no area", hint="Remove the zero-area faces and save it again")
    if min(size) < MIN_SIZE or max(size) > MAX_SIZE:
        raise BadRequest(f"The panel measures {size[0] * 1000:.1f} × {size[1] * 1000:.1f} × {size[2] * 1000:.1f} mm (width × thickness × height)",
                         hint=f"A panel is between {MIN_SIZE * 1000:.0f} mm and {MAX_SIZE:.0f} m in every direction; check the unit it was saved in ({unit})")
    if degenerate:
        warnings.append(f"{degenerate} zero-area triangles were found")
    if size[1] > max(size[0], size[2]):
        warnings.append("The panel is thickest across the wall (y); if it lies flat, turn it with the panel rotation")
    centre = [(lo[i] + hi[i]) / 2 for i in range(3)]
    if keep_origin:
        centre = [0.0, 0.0, 0.0]
    verts = [[v[0] - centre[0], v[1] - centre[1], v[2] - centre[2]] for v in verts]
    if region is not None:
        region = [region[0] - centre[0], region[1] - centre[2], region[2] - centre[0], region[3] - centre[2]]
    dominant = max(groups, key=lambda g: g["faces"][1] - g["faces"][0])
    return {"name": name, "source": {"name": name, "sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw), "unit": unit},
            "size": size, "counts": {"vertices": len(verts), "triangles": len(faces), "objects": len(geometric)}, "closed": True, "region": region, "groups": groups,
            "dominant": dominant["name"], "warnings": warnings, **({"lo": lo, "hi": hi} if keep_origin else {}), "v": _pack([c for v in verts for c in v], "f"), "f": _pack([i for f in faces for i in f], "I")}


def summary(rec: Mapping[str, Any]) -> dict[str, Any]:
    """What the person is shown about an asset (no buffers)."""
    return {"id": rec.get("id"), "name": rec.get("name"), "revision": rec.get("revision"), "sha256": str(rec["source"]["sha256"])[:12], "source": rec["source"].get("name"),
            "size_mm": [round(c * 1000, 2) for c in rec["size"]], "triangles": rec["counts"]["triangles"], "materials": len(rec.get("groups") or []), "dominant": rec.get("dominant"),
            "glazing_region": bool(rec.get("region")), "warnings": list(rec.get("warnings") or [])}


def inspect(raw: bytes, name: str = "panel.sgeo") -> dict[str, Any]:
    """Look into a file before it is used: validity, size, groups and a preview mesh. Changes nothing."""
    try:
        rec = read(raw, name)
    except BadRequest as exc:
        return {"valid": False, "error": str(exc), "hint": getattr(exc, "hint", None)}
    out: dict[str, Any] = {"valid": True, **summary({**rec, "id": None, "revision": 0}), "groups": rec["groups"], "warnings": rec["warnings"]}
    if rec["counts"]["triangles"] <= 20_000:
        verts, faces = mesh_of({**rec, "id": "preview", "revision": 0})
        out["preview"] = {"vertices": [[round(c, 6) for c in v] for v in verts], "faces": faces}
    else:
        s = [c / 2 for c in rec["size"]]
        out["preview"] = {"vertices": [[x * s[0], y * s[1], z * s[2]] for x in (-1, 1) for y in (-1, 1) for z in (-1, 1)],
                          "faces": [[0, 1, 3], [0, 3, 2], [4, 6, 7], [4, 7, 5], [0, 4, 5], [0, 5, 1], [2, 3, 7], [2, 7, 6], [0, 2, 6], [0, 6, 4], [1, 5, 7], [1, 7, 3]], "box_only": True}
    return out


# ---------------------------------------------------------------------------------------------------------------------- fitting
def options_of(meta: Mapping[str, Any]) -> dict[str, Any]:
    return {"fit": _m(meta, "panel_fit", "intrinsic"), "rotation": int(_m(meta, "panel_rotation", 0)), "mirror": bool(_m(meta, "panel_mirror", False)),
            "face": -1 if int(_m(meta, "panel_face", 1)) < 0 else 1, "offset": (float(_m(meta, "panel_dx", 0.0)), float(_m(meta, "panel_dy", 0.0)), float(_m(meta, "panel_dz", 0.0)))}


def _extents(rec: Mapping[str, Any], opt: Mapping[str, Any]) -> tuple[float, float, float]:
    """The asset's width, depth and height after its quarter turn (a quarter turn swaps width and height)."""
    w, d, h = rec["size"]
    return (h, d, w) if opt["rotation"] in (90, 270) else (w, d, h)


def fit(rec: Mapping[str, Any], width: float, height: float, wall_t: float, opt: Mapping[str, Any], label: str = "The panel") -> tuple[float, tuple[float, float, float]]:
    """The uniform scale that places the asset in a leaf of ``width × height`` inside a wall ``wall_t`` thick, and its size. Raises an actionable ``BadRequest`` when it cannot."""
    if opt["fit"] not in FITS:
        raise BadRequest(f"The panel fit must be one of {', '.join(FITS)}")
    if opt["rotation"] not in ROTATIONS:
        raise BadRequest("The panel rotation must be 0, 90, 180 or 270 degrees")
    w, d, h = _extents(rec, opt)
    mm = lambda v: f"{v * 1000:.0f}"                                           # noqa: E731
    if opt["fit"] == "intrinsic":
        s = 1.0
        if w > width + TOL or h > height + TOL:
            raise BadRequest(f"{label} '{rec['name']}' is {mm(w)} × {mm(h)} mm but the leaf is {mm(width)} × {mm(height)} mm",
                             hint="Choose 'Fit inside the leaf' (it keeps the panel's proportions), enlarge the window, or choose a smaller panel")
    else:
        s = min(width / w, height / h)
        if not MIN_SCALE <= s <= MAX_SCALE:
            raise BadRequest(f"{label} '{rec['name']}' would have to be scaled by {s:.3f} to fit a {mm(width)} × {mm(height)} mm leaf",
                             hint=f"Fit scales are limited to {MIN_SCALE:g}..{MAX_SCALE:g}; choose a panel closer to this size")
    if d * s > wall_t + TOL:
        raise BadRequest(f"{label} '{rec['name']}' is {mm(d * s)} mm thick but the wall is {mm(wall_t)} mm thick",
                         hint="Choose a thinner panel or a thicker wall")
    return s, (w * s, d * s, h * s)


def _turn(x: float, z: float, opt: Mapping[str, Any]) -> tuple[float, float]:
    """A point of the asset's own (x, z) after the mirror, the quarter turn about y and the half turn about z (its x only; y is handled by the caller)."""
    if opt["mirror"]:
        x = -x
    a = math.radians(opt["rotation"])
    ca, sa = round(math.cos(a), 12), round(math.sin(a), 12)
    x, z = x * ca + z * sa, -x * sa + z * ca
    return (-x if opt["face"] < 0 else x), z


def _transform(rec: Mapping[str, Any], scale: float, opt: Mapping[str, Any], centre: tuple[float, float, float]) -> tuple[list[list[float]], list[list[int]]]:
    verts, faces = mesh_of(rec)
    out = []
    for x, y, z in verts:
        xr, zr = _turn(x, z, opt)
        out.append([centre[0] + xr * scale, centre[1] + (-y if opt["face"] < 0 else y) * scale, centre[2] + zr * scale])
    flips = (1 if opt["mirror"] else 0) + (0 if opt["face"] > 0 else 0)          # a mirror reverses the winding; the quarter turn and the half turn about z are proper rotations
    return out, ([[a, c, b] for a, b, c in faces] if flips % 2 else [list(f) for f in faces])


def place(rec: Mapping[str, Any], rect: tuple[float, float, float, float], y: float, wall_t: float, opt: Mapping[str, Any], label: str = "The panel") -> tuple[list[list[float]], list[list[int]], dict[str, Any]]:
    """The asset fitted into the leaf rectangle ``(x0, x1, z0, z1)`` centred on ``y`` in the wall's frame: ``(vertices, faces, info)`` with the scale, depth and bounds."""
    x0, x1, z0, z1 = rect
    scale, (w, depth, h) = fit(rec, x1 - x0, z1 - z0, wall_t, opt, label)
    dx, dy, dz = opt["offset"]
    cx, cy, cz = (x0 + x1) / 2 + dx, y + dy, (z0 + z1) / 2 + dz
    if cx - w / 2 < x0 - TOL or cx + w / 2 > x1 + TOL or cz - h / 2 < z0 - TOL or cz + h / 2 > z1 + TOL:
        raise BadRequest(f"{label} '{rec['name']}' moved by {dx * 1000:.0f} / {dz * 1000:.0f} mm would leave its leaf", hint="Reduce the offset or fit the panel inside the leaf")
    if abs(cy) + depth / 2 > wall_t / 2 + TOL:
        raise BadRequest(f"{label} '{rec['name']}' moved by {dy * 1000:.0f} mm would stand outside the wall", hint="Reduce the depth offset")
    verts, faces = _transform(rec, scale, opt, (cx, cy, cz))
    return verts, faces, {"scale": scale, "depth": depth, "bounds": [[cx - w / 2, cy - depth / 2, cz - h / 2], [cx + w / 2, cy + depth / 2, cz + h / 2]]}


# ---------------------------------------------------------------------------------------------------------------------- what the elements call
def _wall_thickness(lay: Mapping[str, Any]) -> float:
    return float(lay.get("wall_thickness") or 1e9)


def _asset_for(project: Any, meta: Mapping[str, Any], d: Mapping[str, Any] | None) -> dict[str, Any] | None:
    aid = (d["overrides"].get("asset") if d is not None else None) or _m(meta, "panel_asset")
    rec = asset(project, aid) if aid else None
    if rec is None:
        return None
    try:
        mesh_of(rec)
    except BadRequest:                                                          # damaged: the generated panel stands in, and ``rows`` says so
        return None
    return rec


def sash_depths(project: Any, meta: Mapping[str, Any], lay: Mapping[str, Any]) -> dict[str, float]:
    """The fitted depth of every sash that has an asset: it is the sash's thickness for the hinge, the swing arc and the symbols."""
    opt = options_of(meta)
    out: dict[str, float] = {}
    for d in WO.descriptors(meta, lay, None):
        rec = _asset_for(project, meta, d)
        if rec is not None:
            out[d["id"]] = fit(rec, d["x1"] - d["x0"], d["z1"] - d["z0"], _wall_thickness(lay), opt, f"The panel of sash {d['id']}")[1][1]
    return out


def sash_mesh(project: Any, meta: Mapping[str, Any], d: Mapping[str, Any], lay: Mapping[str, Any]):
    """The sash's panel in the wall's frame, or None when it uses the generated panel (no asset, or the asset is missing, which ``rows`` reports)."""
    rec = _asset_for(project, meta, d)
    if rec is None:
        return None
    verts, faces, _ = place(rec, (d["x0"], d["x1"], d["z0"], d["z1"]), d["y"], _wall_thickness(lay), options_of(meta), f"The panel of sash {d['id']}")
    return verts, faces


def leaf_depth(project: Any, meta: Mapping[str, Any], width: float, height: float, wall_t: float) -> float | None:
    """A door leaf's fitted depth (None for the generated leaf or a missing asset)."""
    rec = asset(project, _m(meta, "panel_asset"))
    return None if rec is None else fit(rec, width, height, wall_t, options_of(meta), "The door panel")[1][1]


def leaf_mesh(project: Any, meta: Mapping[str, Any], rect: tuple[float, float, float, float], y: float, wall_t: float):
    """A door leaf's panel in the wall's frame (None for the generated leaf)."""
    rec = asset(project, _m(meta, "panel_asset"))
    if rec is None:
        return None
    verts, faces, _ = place(rec, rect, y, wall_t, options_of(meta), "The door panel")
    return verts, faces


def glazing_region(project: Any, meta: Mapping[str, Any], d: Mapping[str, Any], lay: Mapping[str, Any]) -> tuple[float, float, float, float] | None:
    """The rectangle ``(x0, x1, z0, z1)`` in the wall frame that a glazing grid may fill in this sash. The generated panel: the whole sash. A custom panel: the asset's
    explicit glazing region, or the rectangle the person confirmed (``panel_glazing``: left, bottom, right, top in mm from the leaf centre). Never an asset's whole
    bounding box. None: there is no safe region (the grid is then refused with the way to give one)."""
    rec = _asset_for(project, meta, d)
    if rec is None:
        return (d["x0"], d["x1"], d["z0"], d["z1"])
    cx, cz = (d["x0"] + d["x1"]) / 2, (d["z0"] + d["z1"]) / 2
    user = _m(meta, "panel_glazing")
    if isinstance(user, (list, tuple)) and len(user) == 4:
        a, b, c, e = (float(v) / 1000.0 for v in user)
        return cx + a, cx + c, cz + b, cz + e
    region = rec.get("region")
    if not region:
        return None
    opt = options_of(meta)
    scale = fit(rec, d["x1"] - d["x0"], d["z1"] - d["z0"], _wall_thickness(lay), opt)[0]
    ox, oz = cx + opt["offset"][0], cz + opt["offset"][2]
    pts = [_turn(x, z, opt) for x, z in ((region[0], region[1]), (region[2], region[1]), (region[2], region[3]), (region[0], region[3]))]
    xs, zs = [ox + p[0] * scale for p in pts], [oz + p[1] * scale for p in pts]
    return min(xs), max(xs), min(zs), max(zs)


# ---------------------------------------------------------------------------------------------------------------------- commands
def unsupported_door(meta: Mapping[str, Any]) -> bool:
    """A door built from a list of panels (several leaves, or a sliding door) has no single leaf for a custom panel to be."""
    from . import elements as E
    return E.m(meta, "category") == "door" and E.has_panels(meta)


def _targets(project: Any, ids: Sequence[str]) -> list[str]:
    from . import elements as E
    out = []
    for oid in ids:
        if not E.alive(project, oid) or E.category(project, oid) not in ("window", "door"):
            raise BadRequest("A panel belongs to a window or a door")
        out.append(oid)
    if not out:
        raise BadRequest("Select a window or a door")
    return out


def _refit(project: Any, elements: Sequence[str]) -> None:
    from . import elements as E
    for wall in dict.fromkeys(str(E.m(E.meta_of(project, o), "host")) for o in elements):
        E.regenerate_wall(project, wall)


def add(project: Any, raw: bytes, name: str) -> dict[str, Any]:
    """Validate and store an asset (the same bytes reuse the asset they already are). Nothing is stored when the file is refused."""
    rec = read(raw, name)
    for existing in _store(project).values():
        if existing["source"]["sha256"] == rec["source"]["sha256"]:
            return existing
    base = "pa-" + rec["source"]["sha256"][:12]
    aid, n = base, 1
    while aid in _store(project):                                               # a different file with the same hash prefix: effectively impossible, but never overwrite
        n += 1
        aid = f"{base}-{n}"
    rec = {**rec, "id": aid, "revision": 1, "created": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "name": str(name).replace("\\", "/").rsplit("/", 1)[-1].rsplit(".", 1)[0][:80] or "Panel"}
    _store(project)[aid] = rec
    return rec


def _own(meta: Mapping[str, Any], sash: str | None) -> Any:
    return _m(meta, "panel_asset") if sash is None else (WO.overrides_of(meta).get(sash) or {}).get("asset")


def assign(project: Any, ids: Sequence[str], aid: str | None, *, scope: str = "instance", sash: str | None = None, options: Mapping[str, Any] | None = None,
           data: bytes | None = None, name: str = "panel.sgeo") -> dict[str, Any]:
    """Give the leaf (or one sash) an asset, or take it away (``aid`` None), on the elements and, for ``scope='type'``, on every element of the same type that still uses
    what these used. The whole change is one command: any refusal leaves everything as it was."""
    from . import elements as E
    if scope not in SCOPES:
        raise BadRequest(f"scope must be one of {', '.join(SCOPES)}")
    ids = _targets(project, ids)
    options = _clean_options(options or {})
    rec = add(project, data, name) if data is not None else (asset(project, aid) if aid else None)
    if aid and data is None and rec is None:
        raise NotFound(f"The panel asset {aid} is not in this project")
    chosen = rec["id"] if rec else None
    if chosen:
        for o in ids:
            if unsupported_door(E.meta_of(project, o)):
                raise BadRequest("A custom panel is one leaf: this door has several leaves or slides",
                                 hint="Make the door a single hinged leaf first (Door type: Hinged, one panel), or keep the generated leaves", details={"id": o})
    if sash is not None and any(E.category(project, o) != "window" or sash not in WO.sash_ids(E.meta_of(project, o)) for o in ids):
        raise BadRequest(f"These windows have no sash '{sash}'")
    changed: list[str] = []
    skipped: list[str] = []
    for oid in ids:
        meta = E.meta_of(project, oid)
        targets = [oid]
        if scope == "type":
            previous, tname, cat = _own(meta, sash), E.m(meta, "type"), E.m(meta, "category")
            for other in E.all_ids(project.model):
                if other == oid or other in ids or E.category(project, other) != cat:
                    continue
                om = E.meta_of(project, other)
                if E.m(om, "type") == tname:
                    (targets if _own(om, sash) == previous else skipped).append(other)
        for t in targets:
            tm = E.meta_of(project, t)
            values: dict[str, Any] = dict(options)
            if sash is None:
                values["panel_asset"] = chosen
            else:
                over = {k: dict(v) for k, v in WO.overrides_of(tm).items()}
                over.setdefault(sash, {})["asset"] = chosen
                over[sash] = {k: v for k, v in over[sash].items() if v is not None}
                values["sash_overrides"] = {k: v for k, v in over.items() if v} or None
            if chosen is None and sash is None:                                 # removing the panel resets how it was placed
                values.update({k: None for k in OPTION_KEYS if k not in options})
            E._attach(project, t, values)
            changed.append(t)
    _refit(project, changed)                                                    # an asset that does not fit raises here, and the command is rolled back whole
    prune(project)
    return {"changed": changed, "skipped_with_their_own_panel": skipped, "asset": summary(rec) if rec else None}


def set_options(project: Any, ids: Sequence[str], options: Mapping[str, Any]) -> list[str]:
    from . import elements as E
    ids = _targets(project, ids)
    values = _clean_options(options)
    for oid in ids:
        E._attach(project, oid, values)
    _refit(project, ids)
    return list(ids)


def _clean_options(options: Mapping[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in options.items():
        if key not in OPTION_KEYS:
            raise BadRequest(f"Unknown panel option '{key}'")
        if key == "panel_fit" and value not in FITS:
            raise BadRequest(f"panel_fit must be one of {', '.join(FITS)}")
        if key == "panel_rotation" and (isinstance(value, bool) or value not in ROTATIONS):
            raise BadRequest("panel_rotation must be 0, 90, 180 or 270")
        if key == "panel_face" and (isinstance(value, bool) or value not in (1, -1)):
            raise BadRequest("panel_face must be 1 or -1")
        if key == "panel_mirror" and not isinstance(value, bool):
            raise BadRequest("panel_mirror must be true or false")
        if key in ("panel_dx", "panel_dy", "panel_dz"):
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or abs(value) > 5000:
                raise BadRequest(f"{key} must be a number of millimetres between -5000 and 5000")
            value = float(value) / 1000.0
        if key == "panel_glazing" and value is not None:
            if not isinstance(value, (list, tuple)) or len(value) != 4 or any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in value) or value[0] >= value[2] or value[1] >= value[3]:
                raise BadRequest("panel_glazing is [left, bottom, right, top] in mm from the leaf centre, with left < right and bottom < top")
            value = [float(v) for v in value]
        out[key] = value
    return out


def replace(project: Any, aid: str, data: bytes, name: str) -> dict[str, Any]:
    """Replace an asset's content everywhere it is used. The asset keeps its identity and gets a new revision; a file that is refused, or that does not fit one of the
    leaves that use it, changes nothing."""
    rec = asset(project, aid)
    if rec is None:
        raise NotFound(f"The panel asset {aid} is not in this project")
    fresh = read(data, name)
    if fresh["source"]["sha256"] == rec["source"]["sha256"]:
        return {"asset": summary(rec), "unchanged": True}
    new = {**fresh, "id": rec["id"], "revision": int(rec["revision"]) + 1, "created": rec.get("created"), "name": rec["name"]}
    _store(project)[aid] = new
    users = asset_ids_in_use(project).get(aid, [])
    _refit(project, users)
    return {"asset": summary(new), "elements": users}


def prune(project: Any) -> list[str]:
    """Drop assets nothing uses any more, so a project never carries a panel nobody can see."""
    use = asset_ids_in_use(project)
    gone = [aid for aid in list(_store(project)) if aid not in use]
    for aid in gone:
        del _store(project)[aid]
    return gone


# ---------------------------------------------------------------------------------------------------------------------- properties
def status(project: Any, meta: Mapping[str, Any]) -> tuple[str, dict[str, Any] | None]:
    aid = _m(meta, "panel_asset")
    if not aid:
        return "generated", None
    rec = asset(project, aid)
    if rec is None:
        return "missing", None
    try:
        mesh_of(rec)
    except BadRequest:
        return "damaged", rec
    return "asset", rec


def rows(project: Any, oid: str, meta: Mapping[str, Any]) -> list[dict[str, Any]]:
    state, rec = status(project, meta)
    opt = options_of(meta)
    text = {"generated": "Default (generated) panel", "asset": f"Custom: {rec['name']} (revision {rec['revision']})" if rec else "",
            "missing": "Missing from this project: the generated panel is shown", "damaged": "Damaged in this project: the generated panel is shown"}[state]
    out: list[dict[str, Any]] = [{"key": "panel_asset", "label": "Panel geometry", "type": "panel_asset", "value": _m(meta, "panel_asset") or "", "panel": {"state": state, "id": _m(meta, "panel_asset"), "asset": summary(rec) if rec else None},
                                  "text": text, "actions": ["browse"] if state == "generated" else ["browse", "replace", "remove"]}]
    if unsupported_door(meta) and state != "generated":
        out.append({"label": "Problem", "type": "readonly", "value": "This door has several leaves or slides, so its custom panel is not used. Remove it, or make the door a single hinged leaf."})
    if state in ("missing", "damaged"):
        out.append({"label": "Problem", "type": "readonly", "value": f"The panel asset is {state}. Choose the file again (Replace) or remove it."})
    if state == "asset" and rec:
        out.append({"label": "Panel size", "type": "readonly", "value": " × ".join(f"{c * 1000:.0f}" for c in rec["size"]) + " mm (width × thickness × height)"})
        if len(rec.get("groups") or []) > 1:
            out.append({"label": "Materials", "type": "readonly", "value": f"{len(rec['groups'])} material groups in the file; built as the element's one material (dominant: {rec['dominant']})"})
        out.append({"key": "panel_fit", "label": "Fit", "type": "choice", "value": opt["fit"],
                    "choices": [{"value": "intrinsic", "label": "Keep the panel's own size"}, {"value": "contain", "label": "Fit inside the leaf (keeps proportions)"}]})
        out.append({"key": "panel_rotation", "label": "Turn in the wall plane", "type": "choice", "value": str(opt["rotation"]), "choices": [{"value": str(r), "label": f"{r}°"} for r in ROTATIONS]})
        out.append({"key": "panel_mirror", "label": "Mirror left-right", "type": "choice", "value": "yes" if opt["mirror"] else "no", "choices": [{"value": "no", "label": "No"}, {"value": "yes", "label": "Yes"}]})
        for i, (key, label) in enumerate((("panel_dx", "Offset along the wall"), ("panel_dy", "Offset across the wall"), ("panel_dz", "Offset up"))):
            out.append({"key": key, "label": label, "type": "number", "value": round(opt["offset"][i] * 1000, 3), "unit": "mm"})
    return out
