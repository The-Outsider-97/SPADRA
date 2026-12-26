"""What is written to IFC, DXF, SDRW and prototype files and read back is the same."""
from __future__ import annotations

import base64
import hashlib
import importlib.util
import json
import os
import tempfile
import unittest
from collections import Counter
from pathlib import Path

from applications.SPADRA import elements as E, interop as IO, procedural as PG
from applications.SPADRA.project import NS, Project
from applications.SPADRA.tests import profiler_env
from applications.SPADRA.tests.harness import ServerCase


# ----------------------------------------------------------------------------------------------------
# interop roundtrip
# Round trips: a model or drawing made here, exported, and imported into a fresh project must come back with the same geometry, and the
# conversion report must say what the format cannot keep. Formats whose library is not installed are skipped, never claimed: DXF needs ezdxf
# (the CI jobs with interop ``on`` install it and fail, rather than skip, when it is missing). GLB's own round trip and the unit scaling of STL are in test_interop.py and are not repeated here.
#
# IFC is import-only (SPADRA has no IFC writer), so it cannot make a round trip; an IFC import needs a reference file from an authoring tool.
HAS_EZDXF = importlib.util.find_spec("ezdxf") is not None
HAS_OCP = importlib.util.find_spec("OCP") is not None
try:
    from jsonschema import Draft202012Validator  # noqa: F401  - SGEO and SDRW validate against 2020-12 schemas
    HAS_SCHEMA_VALIDATOR = True
except ImportError:
    HAS_SCHEMA_VALIDATOR = False

# In CI a missing library is a failure, not a skip, or a broken install would turn the whole suite green: SPADRA_REQUIRE_INTEROP=1 is set by the
# jobs that install requirements-interop.txt, and GitHub sets CI=true for every job (requirements.txt always installs jsonschema).
REQUIRE_INTEROP = os.environ.get("SPADRA_REQUIRE_INTEROP") == "1"
REQUIRE_SCHEMA = os.environ.get("CI") == "true"

FLOAT32 = 1e-5                                   # GLB, STL and OBJ store single precision


def b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode()


def vertex_count(scene) -> int:
    return sum(len(o["vertices"]) for o in scene["objects"])


def entities_of(drawing) -> Counter:
    """What a drawing holds, as (kind, rounded geometry) pairs, so two drawings can be compared whatever order their entities are in."""
    def rounded(value):
        return round(value, 6) if isinstance(value, float) else [rounded(v) for v in value] if isinstance(value, list) else value
    return Counter((e["kind"], repr({k: rounded(v) for k, v in sorted(e["geometry"].items())})) for e in (drawing.get(i) for i in IO._page_ids(drawing)))


class Source(unittest.TestCase):
    def setUp(self) -> None:
        self.a = Project.create("Source")
        level = self.a.manifest["levels"][0]["id"]
        self.a.execute("model.add_wall", {"start": [0, 0], "end": [4000, 0], "level": level, "thickness": 200, "height": 3})
        self.a.execute("model.add_floor", {"points": [[0, 0], [4000, 0], [4000, 3000], [0, 3000]], "level": level, "thickness": 200})
        self.plan = next(v["id"] for v in self.a.manifest["views"] if v["kind"] == "plan")


class ModelRoundTrip(Source):
    # What each format keeps. A mesh format has no object identity, so every object comes back as one.
    KEEPS_OBJECTS = {"glb": True, "obj": True, "stl": False, "sgeo": True}
    RENAMED = {"obj": lambda name: name.replace(" ", "_")}                    # OBJ names cannot hold spaces; the export report says so

    def round_trip(self, fmt):
        raw, export_report = IO.export_model(self.a, fmt)
        b = Project.create("Target")
        out = b.execute("model.import", {"format": fmt, "data": b64(raw), "name": f"file.{fmt}", "unit": "m"})["result"]
        return b, out, export_report

    def check_geometry(self, fmt):
        b, out, export_report = self.round_trip(fmt)
        src, dst = self.a.scene_data(), b.scene_data()
        for lo, hi in zip(src["bounds"], dst["bounds"]):
            for x, y in zip(lo, hi):
                self.assertAlmostEqual(x, y, delta=FLOAT32, msg=f"{fmt}: the overall extent moved")
        self.assertEqual(vertex_count(dst), vertex_count(src), f"{fmt}: vertices were lost or added")
        if self.KEEPS_OBJECTS[fmt]:
            rename = self.RENAMED.get(fmt, lambda name: name)
            self.assertEqual(sorted(o["name"] for o in dst["objects"]), sorted(rename(o["name"]) for o in src["objects"]), f"{fmt}: object names changed")
        else:
            self.assertEqual(len(dst["objects"]), 1, f"{fmt}: a mesh has no objects, so the model should come back as one")
        self.assertIn("accuracy_class", export_report)
        return out, export_report

    def test_glb_keeps_geometry_and_object_names(self):
        self.check_geometry("glb")

    def test_obj_keeps_geometry_and_object_names(self):
        out, export_report = self.check_geometry("obj")
        self.assertTrue(any("unit" in w for w in out["report"]["warnings"]), "an OBJ file states no unit, and the report must say one was assumed")
        self.assertTrue(any("spaces" in a for a in export_report["assumptions"]), "renamed objects must be reported, not silently changed")

    def test_stl_keeps_geometry_but_merges_objects_and_says_the_unit_was_assumed(self):
        out, _ = self.check_geometry("stl")
        self.assertTrue(any("unit" in w for w in out["report"]["warnings"]), "an STL file states no unit, and the report must say one was assumed")

    @unittest.skipUnless(HAS_SCHEMA_VALIDATOR or REQUIRE_SCHEMA, "needs jsonschema >= 4 to validate an SGEO file")
    def test_native_sgeo_keeps_geometry_and_object_names(self):
        self.check_geometry("sgeo")


class DrawingRoundTrip(Source):
    def setUp(self) -> None:
        super().setUp()
        self.a.execute("draw.line", {"drawing": self.plan, "start": [0, 0], "end": [1000, 0]})
        self.a.execute("draw.line", {"drawing": self.plan, "start": [200, 100], "end": [900, 750]})
        self.a.execute("draw.circle", {"drawing": self.plan, "center": [500, 500], "radius": 250})

    def round_trip(self, fmt):
        raw, _ = IO.export_drawing(self.a.drawing(self.plan), fmt, name="plan")
        b = Project.create("Target")
        plan = next(v["id"] for v in b.manifest["views"] if v["kind"] == "plan")
        b.execute("draw.import", {"drawing": plan, "format": fmt, "data": b64(raw), "unit": self.a.drawing(self.plan).unit})
        return entities_of(self.a.drawing(self.plan)), entities_of(b.drawing(plan))

    def test_svg_keeps_every_entity_and_its_geometry(self):
        before, after = self.round_trip("svg")
        self.assertEqual(sum(before.values()), 3)
        self.assertEqual(after, before)

    @unittest.skipUnless(HAS_SCHEMA_VALIDATOR or REQUIRE_SCHEMA, "needs jsonschema >= 4 to validate an SDRW file")
    def test_native_sdrw_keeps_every_entity_and_its_geometry(self):
        before, after = self.round_trip("sdrw")
        self.assertEqual(after, before)

    @unittest.skipUnless(HAS_EZDXF or REQUIRE_INTEROP, "ezdxf is not installed, so DXF conversion was not run here")
    def test_dxf_keeps_every_entity_and_its_geometry(self):
        before, after = self.round_trip("dxf")
        self.assertEqual(after, before)


class WhatIsNotConverted(unittest.TestCase):
    def test_conversions_that_do_not_exist_say_so_and_why(self):
        investigated = IO.availability()["investigated"]
        for key in ("ifcExport", "gltf"):
            self.assertFalse(investigated[key]["available"], key)
            self.assertTrue(investigated[key]["reason"], key)
        self.assertEqual("OCP" in investigated["step"]["reason"], not HAS_OCP, "STEP names the missing Open CASCADE exactly when it is missing")
        self.assertFalse(investigated["step"]["available"], "STEP retains the file and writes one box; it is not a conversion")


# ----------------------------------------------------------------------------------------------------
# sdrw roundtrip
# A profile authored in Profiler and saved as its own ``.sdrw`` file, then used in a *separate* SPADRA project: units, closed topology, orientation,
# the frame and glazing-bar consumers, editing, persistence, and refusal of damaged or unsuitable files. Everything goes through the HTTP routes.
# A deliberately asymmetric section in mm: 40 across the face, 60 deep, one corner cut. Mirrored or rotated it would not match.
SECTION = [(0, 0), (40, 0), (40, 45), (25, 60), (0, 60)]
AREA_MM2 = 40 * 60 - 15 * 15 / 2


def area(points):
    return sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(points, points[1:] + points[:1])) / 2


class RoundTrip(ServerCase):
    def setUp(self):
        super().setUp()
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)

    # -- author, in a project of its own ------------------------------------------------------------------------------
    def authored(self, points=SECTION, name="section.sdrw") -> bytes:
        self.api.post("/api/project/new", {"name": "Author", "unit": "mm", "discard": True})
        sid = self.api.post("/api/profiler/new", {"template": "blank"})["status"]["id"]
        for a, b in zip(points, points[1:] + points[:1]):
            self.api.post(f"/api/profiler/{sid}/op", {"op": "line", "args": {"a": list(a), "b": list(b)}})
        path = Path(self.folder.name) / name
        self.api.post(f"/api/profiler/{sid}/save", {"path": str(path)})
        return path.read_bytes()

    # -- consume, in another one --------------------------------------------------------------------------------------
    def host(self):
        """A project in metres, so the millimetre profile has to be converted."""
        self.api.post("/api/project/new", {"name": "Consumer", "unit": "m", "discard": True})
        self.project = self.app.require()
        self.drawing = next(iter(self.project.drawings))
        level = self.api.get("/api/project/tree")["levels"][0]["id"]
        wall = self.cmd("model.add_wall", level=level, start=[0, 0], end=[6, 0], height=3, thickness=200)["id"]
        self.window = self.cmd("model.add_window", wall=wall, offset=2, width=1200, height=1200, sill=900)["id"]

    def cmd(self, op, **params):
        return self.api.post("/api/command", {"op": op, "params": params})["result"]

    def command_status(self, op, **params):
        return self.api.call("POST", "/api/command", {"op": op, "params": params})

    def bring_in(self, raw, **extra):
        self.cmd("draw.import", drawing=self.drawing, format="sdrw", data=base64.b64encode(raw).decode(), name="section.sdrw", **extra)

    def outline(self):
        found = [e for e in self.project.drawing(self.drawing).model.entities if (e.get("metadata") or {}).get("profiler:outline")]
        self.assertEqual(len(found), 1, "one closed outline for one closed region")
        return found[0]

    def meta(self, oid):
        return self.project.model.get(oid)["metadata"]

    def test_the_outline_arrives_closed_in_the_consumers_unit_with_its_orientation(self):
        raw = self.authored()
        self.host()
        self.bring_in(raw)
        geometry = self.outline()["geometry"]
        self.assertTrue(geometry["closed"])
        points = [tuple(round(c * 1000, 6) for c in p) for p in geometry["points"]]                  # the drawing is in metres
        self.assertEqual(sorted(points), sorted((float(x), float(y)) for x, y in SECTION))
        self.assertAlmostEqual(abs(area(points)), AREA_MM2, places=3)

    def test_it_serves_as_frame_and_glazing_bar_profile_and_survives_save_and_reopen(self):
        raw = self.authored()
        self.host()
        self.bring_in(raw)
        entity = self.outline()["id"]
        frame = self.cmd("model.add_opening_profile", opening=self.window, profile_drawing=self.drawing, profile_entity=entity)["id"]
        self.assertAlmostEqual(self.meta(frame)["spadra:face_width"], 0.040)
        self.assertAlmostEqual(self.meta(frame)["spadra:depth"], 0.060)
        self.cmd("model.set_property", id=self.window, key="grid_enabled", value="on")
        self.cmd("model.set_property", id=self.window, key="grid_profile_source", value={"drawing": self.drawing, "entity": entity})
        self.assertAlmostEqual(self.meta(self.window)["spadra:grid_width"], 0.040)
        self.assertEqual(E.solid_status(self.project, frame).state, "solid")
        volume = E.solid_status(self.project, frame).volume

        folder = Path(self.folder.name) / "consumer.spadra"
        self.api.post("/api/project/save", {"path": str(folder)})
        self.api.post("/api/project/open", {"path": str(folder)})
        self.project = self.app.require()
        self.assertEqual(self.meta(frame)["spadra:section_source"], {"drawing": self.drawing, "entity": entity})
        self.assertEqual(self.meta(self.window)["spadra:grid_section_source"], {"drawing": self.drawing, "entity": entity})
        self.assertAlmostEqual(E.solid_status(self.project, frame).volume, volume, places=9)

    def test_editing_the_imported_outline_updates_every_profile_made_from_it_in_one_undo_step(self):
        raw = self.authored()
        self.host()
        self.bring_in(raw)
        entity = self.outline()["id"]
        frame = self.cmd("model.add_opening_profile", opening=self.window, profile_drawing=self.drawing, profile_entity=entity)["id"]
        self.cmd("model.set_property", id=self.window, key="grid_enabled", value="on")
        self.cmd("model.set_property", id=self.window, key="grid_profile_source", value={"drawing": self.drawing, "entity": entity})
        wider = [[x * 1.5 if x > 0.001 else x, y] for x, y in self.outline()["geometry"]["points"]]              # 40 mm -> 60 mm across the face
        self.cmd("draw.set_geometry", drawing=self.drawing, id=entity, geometry={"points": wider})
        self.assertAlmostEqual(self.meta(frame)["spadra:face_width"], 0.060)
        self.assertAlmostEqual(self.meta(self.window)["spadra:grid_width"], 0.060)
        self.api.post("/api/undo")
        self.assertAlmostEqual(self.meta(frame)["spadra:face_width"], 0.040)
        self.assertAlmostEqual(self.meta(self.window)["spadra:grid_width"], 0.040)

    def test_the_source_of_a_bar_profile_cannot_be_deleted_from_under_the_window(self):
        raw = self.authored()
        self.host()
        self.bring_in(raw)
        entity = self.outline()["id"]
        self.cmd("model.set_property", id=self.window, key="grid_enabled", value="on")
        self.cmd("model.set_property", id=self.window, key="grid_profile_source", value={"drawing": self.drawing, "entity": entity})
        status, body = self.command_status("draw.delete", drawing=self.drawing, ids=[entity])
        self.assertEqual(status, 400, body)
        self.outline()                                                                                          # still there
        self.cmd("model.set_property", id=self.window, key="grid_width", value=30)                              # a rectangle again: no longer linked
        self.cmd("draw.delete", drawing=self.drawing, ids=[entity])

    def test_damaged_and_unsuitable_files_change_nothing(self):
        raw = self.authored()
        bow = self.authored([(0, 0), (40, 60), (40, 0), (0, 60)], "bow.sdrw")
        self.host()
        before = (self.project.revision, len(self.project.drawing(self.drawing).model.entities))
        for data in (raw[: len(raw) // 2], b"not a drawing"):
            status, _ = self.command_status("draw.import", drawing=self.drawing, format="sdrw", data=base64.b64encode(data).decode(), name="x.sdrw")
            self.assertEqual(status, 400)
        self.assertEqual((self.project.revision, len(self.project.drawing(self.drawing).model.entities)), before)
        self.bring_in(bow)                                                                                      # crossing lines are a valid drawing ...
        outlines = [e for e in self.project.drawing(self.drawing).model.entities if (e.get("metadata") or {}).get("profiler:outline")]
        for e in outlines:                                                                                      # ... but never a usable profile
            status, _ = self.command_status("model.add_opening_profile", opening=self.window, profile_drawing=self.drawing, profile_entity=e["id"])
            self.assertEqual(status, 400)


# ----------------------------------------------------------------------------------------------------
# prototype roundtrip
# P1-03 (report Table 17): three procedural family prototypes (a façade, a structural frame and a designed stair) regenerate and round-trip through save,
# reopen and SGEO export/import *without leaking parallel state*: every generated element is the model's own object, every recipe refers only to objects that
# exist, and a deleted prototype leaves nothing behind.
def element_rows(p: Project) -> list[tuple]:
    """Every model object as geometry and placement only (no ids): what a person would see, independent of how it was named."""
    rows = []
    for oid in p.model.query_ids(limit=10000):
        o = p.model.get(oid)
        rows.append((o.get("name"), json.dumps(o.get("geometry"), sort_keys=True, default=str), json.dumps([round(v, 9) for v in o["transform"]]),
                     o["metadata"].get(f"{NS}:category")))
    return sorted(rows)


def with_ids(p: Project) -> str:
    return hashlib.sha256(json.dumps([(oid, p.model.get(oid)["transform"], p.model.get(oid).get("geometry")) for oid in sorted(p.model.query_ids(limit=10000))],
                                     sort_keys=True, default=str).encode()).hexdigest()


class Prototypes(unittest.TestCase):
    def setUp(self) -> None:
        self.p = Project.create("Prototypes")
        self.l0 = self.p.manifest["levels"][0]["id"]
        self.x("model.add_wall", level=self.l0, start=[0, 0], end=[8000, 0], thickness=200, height=3.0)
        self.wall = next(i for i in self.p.model.query_ids(limit=1000) if self.p.model.get(i)["metadata"].get(f"{NS}:category") == "wall")
        self.x("model.add_door", wall=self.wall, offset=2.0, width=900)
        self.facade = self.x("procedural.facade", wall=self.wall, panel_width=1500, panel_height=1000)["id"]
        self.frame = self.x("procedural.frame", level=self.l0, origin=[0, 6000], bays_x=[5000, 5000], bays_y=[4000])["id"]
        self.stair = self.x("model.design_stair", level=self.l0, start=[10000, 0], end=[14500, 0], width=1000, layout="L", turn="left")

    def x(self, op, **kw):
        return self.p.execute(op, kw)["result"]

    # ------------------------------------------------------------------------------------------------ no parallel state
    def test_every_recipe_member_is_a_real_model_object_and_every_generated_object_is_in_a_recipe(self) -> None:
        ids = set(self.p.model.query_ids(limit=10000))
        for g in self.p.manifest["procedural"]:
            self.assertTrue(g["members"], g["id"])
            self.assertLessEqual(set(g["members"].values()), ids, f"group {g['id']} names objects the model does not have")
        recorded = {oid for g in self.p.manifest["procedural"] for oid in g["members"].values()}
        tagged = {i for i in ids if self.p.model.get(i)["metadata"].get(f"{NS}:procedural")}
        self.assertEqual(tagged, recorded, "a generated object is tagged without a recipe, or a recipe member is not tagged")

    # ------------------------------------------------------------------------------------------------ regeneration
    def test_regenerating_unchanged_prototypes_reproduces_the_same_model_and_the_same_ids(self) -> None:
        before = with_ids(self.p)
        for gid in (self.facade, self.frame):
            self.x("procedural.regenerate", id=gid)
        self.assertEqual(with_ids(self.p), before)

    def test_generation_is_deterministic_across_independent_projects(self) -> None:
        other = Project.create("Prototypes")
        level = other.manifest["levels"][0]["id"]
        other.execute("model.add_wall", {"level": level, "start": [0, 0], "end": [8000, 0], "thickness": 200, "height": 3.0})
        wall = next(i for i in other.model.query_ids(limit=1000) if other.model.get(i)["metadata"].get(f"{NS}:category") == "wall")
        other.execute("model.add_door", {"wall": wall, "offset": 2.0, "width": 900})
        other.execute("procedural.facade", {"wall": wall, "panel_width": 1500, "panel_height": 1000})
        other.execute("procedural.frame", {"level": level, "origin": [0, 6000], "bays_x": [5000, 5000], "bays_y": [4000]})
        other.execute("model.design_stair", {"level": level, "start": [10000, 0], "end": [14500, 0], "width": 1000, "layout": "L", "turn": "left"})
        self.assertEqual(element_rows(other), element_rows(self.p))

    # ------------------------------------------------------------------------------------------------ round trips
    def test_save_and_reopen_give_back_the_identical_model_and_recipes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "p.spadra"
            self.p.save(path)
            q = Project.open(path)
        self.assertEqual(with_ids(q), with_ids(self.p))
        self.assertEqual(q.manifest["procedural"], self.p.manifest["procedural"])
        q.execute("procedural.regenerate", {"id": self.facade})                                 # and the reopened recipe still regenerates
        self.assertEqual(with_ids(q), with_ids(self.p))

    def test_an_sgeo_export_imported_elsewhere_has_the_same_elements(self) -> None:
        from applications.SPADRA import interop as IO
        raw, _report = IO.export_model(self.p, "sgeo")
        q = Project.create("Elsewhere")
        q.execute("model.import", {"format": "sgeo", "name": "p.sgeo", "data": base64.b64encode(raw).decode()})
        self.assertEqual(element_rows(q), element_rows(self.p))

    # ------------------------------------------------------------------------------------------------ no residue
    def test_deleting_a_prototype_leaves_nothing_of_it_and_undo_brings_all_of_it_back(self) -> None:
        before = with_ids(self.p)
        members = set(PG.group(self.p, self.frame)["members"].values())
        self.x("procedural.delete", id=self.frame)
        ids = set(self.p.model.query_ids(limit=10000))
        self.assertFalse(members & ids)
        self.assertNotIn(self.frame, [g["id"] for g in self.p.manifest["procedural"]])
        self.assertFalse([i for i in ids if self.frame in json.dumps(self.p.model.get(i)["metadata"], default=str)])
        self.p.undo()
        self.assertEqual(with_ids(self.p), before)


if __name__ == "__main__":
    unittest.main()
