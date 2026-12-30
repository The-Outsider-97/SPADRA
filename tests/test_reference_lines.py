from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from applications.tools.errors import BadRequest
from applications.SPADRA import elements, reference_lines
from applications.SPADRA.project_picker import list_folders
from src.utils.sgeo import SGEODocument


class ReferenceDatumTests(unittest.TestCase):
    def test_reference_datum(self):
        with self.subTest("rotation and native round trip"):
            project = SimpleNamespace(model=SGEODocument.new("Reference"))
            created = reference_lines.update(project, {"start": [0, 0, 0], "end": [1000, 0, 0]}, .001)
            oid = created["id"]
            result = reference_lines.update(project, {"length": 2000, "angle": 90}, .001, oid)
            self.assertEqual([p["id"] for p in result["planes"]], [p["id"] for p in created["planes"]])
            self.assertAlmostEqual(result["planes"][-1]["origin"][1], 2)
            with TemporaryDirectory() as root:
                path = Path(root) / "model.sgeo"
                project.model.save(path)
                with SGEODocument.open(path) as model:
                    self.assertAlmostEqual(elements.m(model.get(oid)["metadata"], "end")[1], 2)
                    self.assertIsNone(model.get(oid).get("geometry"))
        with self.subTest("invalid edit is atomic"):
            project = SimpleNamespace(model=SGEODocument.new("Reference"))
            oid = reference_lines.update(project, {"start": [0, 0], "end": [1, 0]}, 1)["id"]
            before = project.model.revision
            with self.assertRaises(BadRequest):
                reference_lines.update(project, {"end": [0, 0]}, 1, oid)
            self.assertEqual(before, project.model.revision)
        with self.subTest("browse package directly"):
            with TemporaryDirectory() as root:
                folder = Path(root) / "Étage 2.spadra"
                folder.mkdir()
                (Path(root) / "file.txt").touch()
                self.assertEqual(list_folders(Path(root))["folders"], [{"name": folder.name, "path": str(folder.resolve())}])


class HostedReferenceTests(unittest.TestCase):
    def test_plane_hosted_wall_follows_with_transactional_undo_and_reload(self):
        from applications.SPADRA.project import Project
        from applications.tools.errors import Conflict
        project = Project.create("Hinged baseline")
        level = project.manifest["levels"][0]["id"]
        host = project.execute("model.add_reference_line", {"start": [0, 0], "end": [1000, 0]})["result"]["id"]
        wall = project.execute("model.place_on_reference", {"host": host, "plane": "longitudinal", "wall": True,
                               "level": level, "start": [0, 0], "end": [2000, 0]})["result"]["id"]
        project.execute("model.set_reference_line", {"id": host, "angle": 90})
        self.assertAlmostEqual(elements.m(elements.meta_of(project, wall), "end")[1], 2)
        with self.assertRaises(Conflict):
            project.execute("model.delete", {"id": host})
        project.undo()
        self.assertAlmostEqual(elements.m(elements.meta_of(project, wall), "end")[0], 2)
        project.redo()
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "Hosted.spadra"
            project.save(root)
            restored = Project.open(root)
            restored.execute("model.set_reference_line", {"id": host, "angle": 180})
            self.assertAlmostEqual(elements.m(elements.meta_of(restored, wall), "end")[0], -2)
            restored.execute("model.detach_reference", {"id": wall})
            restored.execute("model.delete", {"id": host})
            self.assertTrue(elements.alive(restored, wall))

    def test_arc_formula_pin_and_mirror(self):
        from applications.SPADRA.project import Project
        project = Project.create("Arc")
        oid = project.execute("model.add_reference_arc", {"centre": [0, 0], "radius": 900, "sweep": 120})["result"]["id"]
        project.execute("model.set_property", {"id": oid, "key": "radius", "value": "=1.2 m"})
        self.assertAlmostEqual(elements.m(elements.meta_of(project, oid), "radius"), 1.2)
        project.execute("model.set_property", {"id": oid, "key": "pinned", "value": "pinned"})
        with self.assertRaises(BadRequest):
            project.execute("model.set_property", {"id": oid, "key": "sweep", "value": 32})
        project.execute("model.set_property", {"id": oid, "key": "pinned", "value": "free"})
        result = project.execute("model.mirror", {"ids": [oid], "p1": [0, 0], "p2": [1000, 0]})["result"]
        copy = result["ids"][0]
        self.assertNotEqual(copy, oid)
        self.assertEqual(elements.m(elements.meta_of(project, copy), "sweep"), -120)
        self.assertEqual(project.scene_data()["objects"], [])

    def test_polyline_move_visibility_properties_and_undo(self):
        from applications.SPADRA.project import Project
        project = Project.create("Bent datum")
        plans = [v for v in project.manifest["views"] if v["kind"] == "plan"]
        level = plans[-1]["level_id"]
        oid = project.execute("model.add_reference_polyline", {"level": level,
                              "points": [[0, 0], [1000, 0], [1000, 2000]]})["result"]["id"]
        z = project.level(level)["elevation"]
        original = [[0, 0, z], [1, 0, z], [1, 2, z]]
        points = lambda: elements.m(elements.meta_of(project, oid), "points")
        self.assertEqual(points(), original)
        for view in plans:
            self.assertIn(oid, [w["id"] for w in project.plan_overlay(view["id"])])
        plans[0]["show_references"] = False
        self.assertNotIn(oid, [w["id"] for w in project.plan_overlay(plans[0]["id"])])
        project.execute("model.move", {"id": oid, "dx": 2, "dy": -1, "dz": 1})
        translated = [[x+2, y-1, h+1] for x, y, h in original]
        self.assertEqual(points(), translated)
        self.assertEqual(project.scene_data()["references"][0]["points"], translated)
        project.undo()
        self.assertEqual(points(), original)
        project.execute("model.set_property", {"id": oid, "key": "vertex_1_x", "value": 400})
        self.assertEqual(points()[1][0], .4)
        project.execute("model.set_property", {"id": oid, "key": "pinned", "value": "pinned"})
        with self.assertRaises(BadRequest):
            project.execute("model.move", {"id": oid, "dx": 1})
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "Bent.spadra"
            project.save(root)
            self.assertEqual(Project.open(root).scene_data()["references"][0]["points"], points())

    def test_hosted_reference(self):
        with self.subTest("recursive reference deletion is one undo"):
            from applications.SPADRA.project import Project
            project = Project.create("Hosted lines")
            host = project.execute("model.add_reference_line", {"start": [0, 0], "length": 1200})["result"]["id"]
            child = project.execute("model.place_on_reference", {"host": host, "plane": "longitudinal",
                                    "start": [0, 0], "end": [200, 0]})["result"]["id"]
            project.execute("model.delete", {"id": host, "include_reference_dependents": True})
            self.assertFalse(elements.alive(project, child))
            project.undo()
            self.assertTrue(elements.alive(project, host))
            self.assertEqual(project.manifest["reference_hosts"][child]["host"], host)
        with self.subTest("hosted reference move persists in plane and follows parent"):
            from applications.SPADRA.project import Project
            project = Project.create("Hosted move")
            host = project.execute("model.add_reference_line", {"start": [0, 0], "length": 1000})["result"]["id"]
            child = project.execute("model.place_on_reference", {"host": host, "plane": "longitudinal",
                                    "start": [0, 0], "end": [200, 0]})["result"]["id"]
            project.execute("model.move", {"id": child, "dy": 1})
            project.execute("model.move", {"ids": [child, host], "dx": 2})
            start = lambda: elements.m(elements.meta_of(project, child), "start")
            self.assertEqual(start(), [2, 1, 0])
            with self.assertRaises(BadRequest):
                project.execute("model.move", {"id": child, "dz": .5})
            self.assertEqual(start(), [2, 1, 0])
