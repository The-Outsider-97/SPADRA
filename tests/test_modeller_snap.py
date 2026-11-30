"""Snapping and work planes."""
from __future__ import annotations

import unittest

from ..modeller.errors import ModellerError
from ..modeller.model import Model
from ..modeller.session import Session


class Snap(unittest.TestCase):
    def setUp(self):
        self.S = Session(Model("T", "mm"))
        self.o = self.S.run("create_primitive", {"kind": "box", "args": {"width": 1000, "depth": 1000, "height": 1000}})["result"]["object"]
        self.S.run("set_transform", {"object": self.o, "position": [2000, 0, 0]})

    def snap(self, p, **k):
        return self.S.run("snap", {"point": p, "tolerance": 60, **k})["result"]

    def test_vertex_snap_uses_world_position(self):
        r = self.snap([2490, 495, 10])
        self.assertEqual(r["snap"]["kind"], "vertex")
        self.assertEqual(r["point"], [2500.0, 500.0, 0.0])

    def test_nearest_wins_and_nothing_in_range_returns_the_input(self):
        r = self.snap([2000, 0, 1000 - 20], kinds=["vertex", "face"])
        self.assertEqual(r["snap"]["kind"], "face")
        far = self.snap([9000, 9000, 9000])
        self.assertIsNone(far["snap"])
        self.assertEqual(far["point"], [9000.0, 9000.0, 9000.0])

    def test_grid_snap_on_the_work_plane(self):
        self.S.run("set_workplane", {"preset": "xy", "origin": [0, 0, 500]})
        r = self.snap([1234, 5678, 497], kinds=["grid"], tolerance=1e6)
        self.assertEqual(r["snap"]["kind"], "grid")
        self.assertEqual(r["point"][:2], [1200.0, 5700.0])
        self.assertAlmostEqual(r["point"][2], 500.0, 6)

    def test_plane_hit_from_a_ray(self):
        self.S.run("set_workplane", {"preset": "xy", "origin": [0, 0, 0]})
        r = self.S.run("plane_hit", {"origin": [100, 200, 1000], "direction": [0, 0, -1]})["result"]
        self.assertEqual([round(c, 6) for c in r["hit"]], [100.0, 200.0, 0.0])
        self.assertEqual(r["snapped"][:2], [100.0, 200.0])
        self.assertIsNone(self.S.run("plane_hit", {"origin": [0, 0, 1], "direction": [1, 0, 0]})["result"]["hit"])
        self.assertIsNone(self.S.run("plane_hit", {"origin": [0, 0, 1], "direction": [0, 0, 1]})["result"]["hit"])

    def test_workplane_from_a_face_and_errors(self):
        b = self.S.model.d["objects"][self.o]["bodies"][0]
        mesh = self.S.state.bodies[b].mesh
        top = next(f for f in mesh.f if mesh.face_normal(f)[2] > 0.99)
        wp = self.S.run("set_workplane", {"body": b, "face": top})["result"]["workplane"]
        self.assertEqual([round(c, 6) for c in wp["normal"]], [0.0, 0.0, 1.0])
        self.assertAlmostEqual(wp["origin"][2], 1000, 6)
        self.assertAlmostEqual(wp["origin"][0], 2000, 6)
        with self.assertRaises(ModellerError):
            self.snap([0, 0, 0], kinds=["magic"])
        with self.assertRaises(ModellerError):
            self.S.run("set_workplane", {"normal": [0, 0, 0]})


if __name__ == "__main__":
    unittest.main()
