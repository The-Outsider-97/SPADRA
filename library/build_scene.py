"""Builds ``scene/Library showcase.spadra``: one SPADRA project that uses every library item, as a person would use them in SPADRA.

* each Profiler profile is imported into a drawing (SPADRA adds the closed outline of a Profiler file as one closed polyline) and chosen as a door frame, a window
  frame or a glazing-bar profile through the same commands the interface sends;
* each door panel is set as the leaf of a door (``model.set_panel_asset``), the glazed one with its Glazing region;
* the handles are imported into the model and placed on the leaves and sashes;
* SPADRA paints materials in flat colours, so each texture is represented by its average colour (see textures/textures.json).

Run: ``python -m applications.SPADRA.library.build_scene`` (builds the library first when it is missing).
"""
from __future__ import annotations

import base64
import json
import shutil
import sys
from pathlib import Path

from applications.SPADRA.project import Project

ROOT = Path(__file__).resolve().parent
NAME = "Library showcase"


def b64(path: Path) -> str:
    return base64.b64encode(path.read_bytes()).decode("ascii")


class Scene:
    def __init__(self) -> None:
        self.p = Project.create(NAME)
        self.level = self.p.manifest["levels"][0]["id"]
        self.log: list[str] = []

    def cmd(self, op: str, **params):
        return self.p.execute(op, params)["result"]

    def import_profiles(self) -> dict[str, dict]:
        """Import every profile file into the roof-level plan drawing (it holds the profile outlines only) and return {stem: {drawing, entity}}."""
        view = next(v for v in self.p.manifest["views"] if v["kind"] == "plan" and v["name"] == "Roof Level")["id"]
        sources: dict[str, dict] = {}
        for f in sorted((ROOT / "profiles").glob("*.sdrw")):
            before = set(self.p.drawing(view).entity_ids()) if hasattr(self.p.drawing(view), "entity_ids") else set()
            self.cmd("draw.import", drawing=view, format="sdrw", data=b64(f), name=f.name)
            doc = self.p.drawing(view)
            from applications.SPADRA import elements as E
            found = [i for i in E.all_ids(doc) if doc.get(i).get("layer") == "Profile outline" and doc.get(i).get("name") == self._profile_name(f)]
            sources[f.stem] = {"drawing": view, "entity": found[-1]}
        return sources

    @staticmethod
    def _profile_name(f: Path) -> str:
        from applications.SPADRA.profiler import sdrw_io as PIO
        S, _ = PIO.open_file(str(f))
        return str(S.sk.d["name"])


FACE = {"door_frame_timber_rebated": 70, "door_frame_timber_architrave": 120, "door_frame_steel_channel": 64}


def _sized_panel(self, name: str, width: float, height: float) -> Path:
    """A door panel is parametric, so the leaf of a framed door is made by opening the library model in Modeller and giving Width and Height the clear leaf size
    (the opening less the frame faces and 3 mm clearance each side); the copy is saved next to the scene."""
    from applications.SPADRA.modeller import library as ML
    from applications.SPADRA.modeller import sgeo_io as MIO
    S = ML.open_copy(models_dir(), name)
    S.run("set_param", {"key": "Width", "value": width})
    S.run("set_param", {"key": "Height", "value": height})
    target = ROOT / "scene" / "panels" / ("%s %dx%d.sgeo" % (name, round(width), round(height)))
    target.parent.mkdir(parents=True, exist_ok=True)
    MIO.save_copy(S, str(target), overwrite=True, info={"library": {"name": name, "sized_for": "%d x %d mm clear leaf" % (round(width), round(height))}})
    return target


def models_dir() -> Path:
    return ROOT / "models"


Scene.sized_panel = _sized_panel


def _oriented_handle(self, name: str, u: tuple, n: tuple) -> Path:
    """A copy of a handle model turned so its grip (local x) points along ``u`` and its projection (local z) along ``n``: made in Modeller by rotating the model's root object."""
    from applications.SPADRA.modeller import library as ML
    from applications.SPADRA.modeller import sgeo_io as MIO
    from applications.SPADRA.modeller import xform as X
    S = ML.open_copy(models_dir(), name)
    root = next(o for o, rec in S.model.d["objects"].items() if rec["parent"] is None)
    S.run("set_transform", {"object": root, "rotation": X.euler_from_axes(u, n)})
    target = ROOT / "scene" / "handles" / ("%s placed.sgeo" % name)
    target.parent.mkdir(parents=True, exist_ok=True)
    MIO.save_copy(S, str(target), overwrite=True, info={"library": {"name": name, "oriented": "grip %s, projection %s" % (u, n)}})
    return target


def _place_handle(self, name: str, u: tuple, n: tuple, at: tuple) -> list[str]:
    """Import the oriented handle into the model and move it so its base centre sits at ``at`` (metres)."""
    from applications.SPADRA import elements as E
    before = set(E.all_ids(self.p.model))
    f = self.oriented_handle(name, u, n)
    self.cmd("model.import", format="sgeo", data=b64(f), name=f.name, unit="mm")
    new = [i for i in E.all_ids(self.p.model) if i not in before]
    roots = [i for i in new if self.p.model.get(i).get("parent") not in new]
    self.cmd("model.move", ids=roots, dx=at[0], dy=at[1], dz=at[2], scope="member")
    return new


Scene.oriented_handle = _oriented_handle
Scene.place_handle = _place_handle


def build(out: Path | None = None) -> Path:
    from . import build_library
    if not (ROOT / "library.json").exists():
        build_library.build()
    sc = Scene()
    cmd, p, lv = sc.cmd, sc.p, sc.level
    tex = {t["name"]: t["average_colour"] for t in json.loads((ROOT / "textures" / "textures.json").read_text())["textures"]}
    models = ROOT / "models"
    corners = [(0, 0), (12000, 0), (12000, 6000), (0, 6000)]
    walls = [cmd("model.add_wall", start=list(a), end=list(b), level=lv, thickness=250, height=3.0)["id"] for a, b in zip(corners, corners[1:] + corners[:1])]
    src = sc.import_profiles()
    # wall faces: the south facade is brick, the others stucco (SPADRA paints flat colours, so a texture is represented by its average colour)
    cmd("model.set_property", id=walls[0], key="color", value=tex["brick"])
    for w in walls[1:]:
        cmd("model.set_property", id=w, key="color", value=tex["stucco"])
    cmd("model.add_floor", points=[list(c) for c in corners], level=lv, thickness=150)
    south = walls[0]
    layout = [
        ("door", 1500, "door_frame_timber_rebated", "Door panel - plank", None),
        ("window", 3300, "window_frame_timber_casement", None, "grid_bar_chamfered_flat"),
        ("door", 5100, "door_frame_timber_architrave", "Door panel - four panel", None),
        ("window", 6900, "window_frame_aluminium_stepped", None, "grid_bar_georgian_ridge"),
        ("door", 8700, "door_frame_steel_channel", "Door panel - glazed", None),
        ("window", 10500, "window_frame_pvc_bevelled", None, None),
    ]
    placed = []
    for kind, x, frame, panel, grid in layout:
        if kind == "door":
            oid = cmd("model.add_door", wall=south, point=[x, 0], width=900, height=2100)["id"]
        else:
            oid = cmd("model.add_window", wall=south, point=[x, 0], width=1200, height=1200, sill=900)["id"]
        fid = cmd("model.add_opening_profile", opening=oid, profile_drawing=src[frame]["drawing"], profile_entity=src[frame]["entity"],
                  material="Timber" if "timber" in frame else "Steel")["id"]
        if "pvc" in frame:
            cmd("model.set_property", id=fid, key="color", value="#F2F2EE")
        if panel:
            f = sc.sized_panel(panel, 900 - 2 * FACE[frame] - 6, 2100 - FACE[frame] - 6)
            cmd("model.set_panel_asset", id=oid, data=b64(f), name=f.name)
        if grid:
            cmd("model.set_property", id=oid, key="grid_enabled", value=True)
            cmd("model.set_property", id=oid, key="grid_h", value=2)
            cmd("model.set_property", id=oid, key="grid_v", value=2)
            cmd("model.set_property", id=oid, key="grid_profile_source", value=src[grid])
        placed.append((kind, x, oid))
    sc.placed = placed
    sc.walls = walls
    add_handles(sc)
    return sc


def leaf_box(sc: Scene, oid: str):
    import numpy as np
    from applications.SPADRA import documentation as D
    v, _ = D.world_mesh(sc.p, oid, sc.p.model._model.world_transforms())
    a = np.array(v)
    return a.min(0), a.max(0)


def add_handles(sc: Scene) -> None:
    """Door handles on the outside face of each leaf near its left edge (grip pointing into the leaf); window handles on the room side of the sash, grip pointing down."""
    door_handles = ["Door handle - lever", "Door handle - knob", "Door handle - lever"]
    window_handles = ["Window handle - tilt and turn", "Window handle - cockspur", "Window handle - tilt and turn"]
    di = wi = 0
    for kind, x, oid in sc.placed:
        lo, hi = leaf_box(sc, oid)
        if kind == "door":
            sc.place_handle(door_handles[di], (1, 0, 0), (0, -1, 0), (lo[0] + 0.075, lo[1], 1.0))
            di += 1
        else:
            sc.place_handle(window_handles[wi], (0, 0, -1), (0, 1, 0), (hi[0] - 0.085, hi[1], (lo[2] + hi[2]) / 2 + 0.05))
            wi += 1


def save(sc: Scene) -> Path:
    target = ROOT / "scene" / (NAME + ".spadra")
    if target.exists():
        shutil.rmtree(target)
    sc.p.save(target)
    return target


if __name__ == "__main__":
    sc = build()
    print(save(sc))
