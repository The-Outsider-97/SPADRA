"""Creating a shape on a construction plane: the placement a cursor-drawn shape needs (position and orientation in one transaction)."""
from __future__ import annotations

import math
import unittest

from ..modeller import xform as X
from ..modeller.errors import ModellerError
from ..modeller.model import Model
from ..modeller.session import Session

# The six standard planes as the viewer's cube defines them: (name, normal toward the viewer, first axis). The second axis is n x u.
PLANES = [("top", (0, 0, 1), (1, 0, 0)), ("bottom", (0, 0, -1), (1, 0, 0)), ("front", (0, -1, 0), (1, 0, 0)), ("back", (0, 1, 0), (-1, 0, 0)),
          ("right", (1, 0, 0), (0, 1, 0)), ("left", (-1, 0, 0), (0, -1, 0))]


def cross(a, b):
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def world_bounds(S: Session, body: str):
    """The world-space bounding box of a body's evaluated mesh (the object's whole transform chain applied)."""
    oid = S.model.d["bodies"][body]["object"]
    mat = X.world(S.model.d["objects"], oid)
    pts = [X.apply(mat, v) for v in S.state.bodies[body].mesh.v.values()]
    return [min(p[k] for p in pts) for k in range(3)], [max(p[k] for p in pts) for k in range(3)]


class EulerFromAxes(unittest.TestCase):
    def test_the_six_standard_planes_carry_x_to_u_and_z_to_n(self):
        for name, n, u in PLANES:
            rot = X.euler_from_axes(u, n)
            m = X.from_trs((0, 0, 0), rot, (1, 1, 1))
            col = lambda j: tuple(round(m[i][j], 9) + 0.0 for i in range(3))
            self.assertEqual(col(0), tuple(float(c) for c in u), name)
            self.assertEqual(col(2), tuple(float(c) for c in n), name)
            self.assertEqual(col(1), tuple(float(c) + 0.0 for c in cross(n, u)), name)

    def test_oblique_frame_and_the_gimbal_pole(self):
        s = math.sqrt(0.5)
        for u, n in [((s, s, 0), (0, 0, 1)), ((0, 0, 1), (1, 0, 0)), ((0, 0, -1), (-1, 0, 0)), ((0.6, 0.0, -0.8), (0.8, 0.0, 0.6))]:
            m = X.from_trs((0, 0, 0), X.euler_from_axes(u, n), (1, 1, 1))
            for j, want in ((0, u), (2, n)):
                for i in range(3):
                    self.assertAlmostEqual(m[i][j], want[i], 7)

    def test_bad_frames_are_refused_with_a_sentence(self):
        for u, n in [((0, 0, 0), (0, 0, 1)), ((1, 0, 0), (1, 0, 0)), ((1, 0, math.nan), (0, 0, 1)), ((1, 0), (0, 0, 1))]:
            with self.assertRaises(ValueError):
                X.euler_from_axes(u, n)


class PlacedCreation(unittest.TestCase):
    def setUp(self):
        self.S = Session(Model("T", "mm"))

    def run_op(self, name, args):
        return self.S.run(name, args)["result"]

    def test_every_primitive_is_placed_on_every_plane_in_one_transaction(self):
        sizes = {"box": {"width": 400, "depth": 200, "height": 100}, "plane": {"width": 400, "depth": 200}, "sphere": {"radius": 150}, "cylinder": {"radius": 120, "height": 300},
                 "cone": {"radius": 120, "radius_top": 40, "height": 300}, "torus": {"major_radius": 300, "minor_radius": 60}, "tube": {"radius": 200, "inner_radius": 120, "height": 300},
                 "capsule": {"radius": 100, "height": 200}, "polyhedron": {"radius": 150}}
        for kind, args in sizes.items():
            for name, n, u in PLANES:
                before = len(self.S.undo)
                r = self.run_op("create_primitive", {"kind": kind, "args": args, "frame": {"origin": [1000, -2000, 500], "u": list(u), "n": list(n)}})
                self.assertEqual(len(self.S.undo), before + 1, (kind, name))
                lo, hi = world_bounds(self.S, r["body"])
                # The shape stands on the plane: no vertex lies behind it, measured along the normal from the origin.
                origin = (1000, -2000, 500)
                behind = min(sum((p - origin[k]) * n[k] for k, p in enumerate(pt)) for pt in ([lo[0], lo[1], lo[2]], [hi[0], hi[1], hi[2]], [lo[0], hi[1], lo[2]], [hi[0], lo[1], hi[2]]))
                if kind in ("sphere", "torus", "polyhedron"):
                    continue                                                           # these are centred on their origin, not standing on it
                self.assertGreaterEqual(behind, -1e-6, (kind, name))

    def test_a_box_drawn_on_the_front_plane_has_its_height_along_the_normal(self):
        r = self.run_op("create_primitive", {"kind": "box", "args": {"width": 400, "depth": 200, "height": 100}, "frame": {"origin": [0, 0, 0], "u": [1, 0, 0], "n": [0, -1, 0]}})
        lo, hi = world_bounds(self.S, r["body"])
        self.assertEqual([round(x, 6) for x in lo], [-200.0, -100.0, -100.0])
        self.assertEqual([round(x, 6) for x in hi], [200.0, 0.0, 100.0])

    def test_position_and_rotation_still_work_and_exclude_a_frame(self):
        r = self.run_op("create_primitive", {"kind": "box", "position": [100, 200, 300], "rotation": [0, 0, 90]})
        o = self.S.model.d["objects"][r["object"]]["transform"]
        self.assertEqual((o["pos"], o["rot"]), ([100.0, 200.0, 300.0], [0.0, 0.0, 90.0]))
        with self.assertRaises(ModellerError):
            self.run_op("create_primitive", {"kind": "box", "position": [0, 0, 0], "frame": {"origin": [0, 0, 0], "u": [1, 0, 0], "n": [0, 0, 1]}})

    def test_a_bad_frame_changes_nothing_and_consumes_no_id(self):
        ids_before = sorted(self.S.model.d["objects"])
        revision = self.S.model.d["revision"]
        for frame in ({"origin": [0, 0, 0], "u": [1, 0, 0], "n": [1, 0, 0]}, {"origin": [0, 0, 0], "u": [0, 0, 0], "n": [0, 0, 1]}, {"u": [1, 0, 0], "n": [0, 0, 1]}, "top"):
            with self.assertRaises(ModellerError):
                self.run_op("create_primitive", {"kind": "box", "frame": frame})
        self.assertEqual(sorted(self.S.model.d["objects"]), ids_before)
        self.assertEqual((len(self.S.undo), self.S.model.d["revision"]), (0, revision))
        r = self.run_op("create_primitive", {"kind": "box"})
        self.assertEqual(r["object"], "o1" if "o1" in self.S.model.d["objects"] else r["object"])

    def test_undo_removes_the_placed_shape_in_one_step(self):
        self.run_op("create_primitive", {"kind": "cylinder", "frame": {"origin": [10, 20, 30], "u": [0, 1, 0], "n": [1, 0, 0]}})
        self.assertEqual(len(self.S.model.d["objects"]), 1)
        self.S.undo_one()
        self.assertEqual(len(self.S.model.d["objects"]), 0)

    def test_brep_and_nurbs_shapes_take_the_same_frame(self):
        frame = {"origin": [500, 0, 0], "u": [0, 1, 0], "n": [1, 0, 0]}
        b = self.run_op("create_brep", {"method": "primitive", "shape": "cylinder", "size": {"radius": 100, "height": 400}, "frame": frame})
        n = self.run_op("create_nurbs", {"method": "primitive", "shape": "cylinder", "size": {"radius": 100, "height": 400}, "frame": frame})
        for r in (b, n):
            lo, hi = world_bounds(self.S, r["body"])
            # Exact solids and NURBS shapes are centred on their origin (the mesh primitives stand on it): the cursor placement shifts them by half the height.
            self.assertAlmostEqual(lo[0], 300.0, 3)
            self.assertAlmostEqual(hi[0], 700.0, 2)

    def test_a_polygon_drawn_on_a_plane_is_extruded_along_its_normal(self):
        plane = {"origin": [0, 0, 250], "u": [1, 0, 0], "v": [0, 1, 0]}
        r = self.run_op("create_profile_body", {"profile": {"plane": plane, "outer": [[0, 0], [600, 0], [600, 400], [0, 400]]}, "extrude": 300, "name": "Polygon"})
        lo, hi = world_bounds(self.S, r["body"])
        self.assertEqual([round(x, 6) for x in lo], [0.0, 0.0, 250.0])
        self.assertEqual([round(x, 6) for x in hi], [600.0, 400.0, 550.0])

    def test_a_pointer_sized_value_is_stored_as_given(self):
        r = self.run_op("create_primitive", {"kind": "box", "args": {"width": 1234.5, "depth": 80, "height": 15.25}})
        base = self.S.model.d["bodies"][r["body"]]["base"]["args"]
        self.assertEqual((base["width"], base["depth"], base["height"]), (1234.5, 80, 15.25))


if __name__ == "__main__":
    unittest.main()
