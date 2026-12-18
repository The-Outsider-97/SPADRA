"""A profile authored in Profiler and saved as its own ``.sdrw`` file, then used in a *separate* SPADRA project: units, closed topology, orientation,
the frame and glazing-bar consumers, editing, persistence, and refusal of damaged or unsuitable files. Everything goes through the HTTP routes."""
from __future__ import annotations

import base64
import tempfile
import unittest
from pathlib import Path

from . import profiler_env  # noqa: F401
from .harness import ServerCase
from .. import elements as E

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


if __name__ == "__main__":
    unittest.main()
