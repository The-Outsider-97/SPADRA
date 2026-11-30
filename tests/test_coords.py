"""Coordinate conversions on real transforms (rotation, scale, mirror) and a real project: nothing is mocked, every conversion is checked by a round trip and by a
value worked out by hand."""
from __future__ import annotations

import math
import unittest

from src.utils.spatial_formats.common import transforms as T
from applications.SPADRA import coords as C
from applications.SPADRA import georef as GR
from applications.SPADRA.project import Project


def close(a, b, tol=1e-9):
    return all(abs(x - y) <= tol for x, y in zip(a, b))


class WorldLocal(unittest.TestCase):
    def setUp(self):
        self.m = T.compose_many(T.from_translation(3, -2, 1), T.from_rotation_z(math.radians(30)), T.from_scale(2, 1, 0.5))

    def test_round_trip_through_a_rotated_scaled_transform(self):
        for p in [(0, 0, 0), (1, 2, 3), (-4.5, 0.25, 9)]:
            self.assertTrue(close(C.to_local(self.m, C.to_world(self.m, p)), p))

    def test_known_point(self):
        m = T.compose(T.from_translation(1, 2, 3), T.from_rotation_z(math.pi / 2))
        self.assertTrue(close(C.to_world(m, (1, 0, 0)), (1, 3, 3)))

    def test_normals_stay_perpendicular_under_non_uniform_scale(self):
        n_world = C.normal_to_world(self.m, (0, 0, 1))
        edge = C.to_world(self.m, (1, 0, 0))
        edge0 = C.to_world(self.m, (0, 0, 0))
        self.assertAlmostEqual(C._dot(n_world, C._sub(edge, edge0)), 0.0, places=9)
        self.assertTrue(close(C.normal_to_local(self.m, n_world), (0, 0, 1)))

    def test_mirror_is_reported_and_converts_correctly(self):
        mirror = T.from_scale(-1, 1, 1)
        self.assertFalse(C.outward(mirror))
        self.assertTrue(C.outward(self.m))
        self.assertTrue(close(C.to_world(mirror, (2, 1, 1)), (-2, 1, 1)))
        self.assertTrue(close(C.normal_to_world(mirror, (1, 0, 0)), (-1, 0, 0)))

    def test_a_singular_transform_is_refused(self):
        with self.assertRaises(C.CoordError):
            C.to_local(T.from_scale(1, 1, 1e-300) if False else (1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1), (0, 0, 0))

    def test_element_to_element(self):
        a, b = T.from_translation(1, 0, 0), T.from_translation(0, 5, 0)
        self.assertTrue(close(C.convert_point(a, b, (0, 0, 0)), (1, -5, 0)))


class Units(unittest.TestCase):
    def test_units(self):
        self.assertAlmostEqual(C.from_units(5000, "mm"), 5.0)
        self.assertAlmostEqual(C.to_units(5.0, "mm"), 5000.0)
        self.assertAlmostEqual(C.to_units(1.0, "cm"), 100.0)
        with self.assertRaises(C.CoordError):
            C.unit_scale("furlong")


class Sketch(unittest.TestCase):
    def test_vertical_face_frame_has_up_as_v_and_is_right_handed(self):
        f = C.Frame.from_normal((0, -0.125, 0), (0, -1, 0))
        self.assertTrue(close(f.u, (1, 0, 0)))
        self.assertTrue(close(f.v, (0, 0, 1)))
        self.assertTrue(close(C._cross(f.u, f.v), f.normal))
        self.assertTrue(close(f.to_world((2, 1.5)), (2, -0.125, 1.5)))
        self.assertTrue(close(f.to_sketch((2, -0.125, 1.5)), (2, 1.5)))

    def test_horizontal_frames_are_right_handed_for_up_and_down(self):
        for n in [(0, 0, 1), (0, 0, -1)]:
            f = C.Frame.from_normal((0, 0, 3), n)
            self.assertTrue(close(C._cross(f.u, f.v), f.normal))
            self.assertTrue(close(f.to_sketch(f.to_world((1.5, -2))), (1.5, -2)))

    def test_a_point_off_the_plane_is_refused_but_can_be_projected(self):
        f = C.Frame.from_normal((0, 0, 0), (0, 0, 1))
        with self.assertRaises(C.CoordError):
            f.to_sketch((1, 1, 0.5))
        self.assertTrue(close(f.project((1, 2, 0.5)), (1, 2)))

    def test_ray_hit_places_a_point_on_the_plane(self):
        f = C.Frame.from_normal((0, 0, 3), (0, 0, 1))
        self.assertTrue(close(f.ray_hit((1, 2, 10), (0, 0, -1)), (1, 2, 3)))
        self.assertIsNone(f.ray_hit((1, 2, 10), (1, 0, 0)))                   # parallel
        self.assertIsNone(f.ray_hit((1, 2, 10), (0, 0, 1)))                   # behind

    def test_as_transform_maps_sketch_axes_to_world(self):
        f = C.Frame.from_normal((1, 2, 3), (1, 0, 0))
        self.assertTrue(close(T.transform_point(f.as_transform(), (2, 1, 0)), f.to_world((2, 1))))


class Viewer(unittest.TestCase):
    def cam(self, **kw):
        base = {"eye": [0, -10, 1.5], "target": [0, 0, 1.5], "width": 800, "height": 600}
        base.update(kw)
        return C.camera_from_dict(base)

    def test_centre_pixel_looks_at_the_target_and_pixels_round_trip(self):
        cam = self.cam()
        o, d = cam.ray(400, 300)
        self.assertTrue(close(d, (0, 1, 0)))
        for target in [(0, 0, 1.5), (1.0, 2.0, 2.5), (-1.5, 3.0, 0.5)]:
            px, py, depth = cam.project(target)
            o, d = cam.ray(px, py)
            t = depth / C._dot(d, cam.basis()[2])
            self.assertTrue(close(tuple(o[i] + d[i] * t for i in range(3)), target, 1e-7))

    def test_orthographic_rays_are_parallel(self):
        cam = self.cam(ortho_height=4.0)
        (o1, d1), (o2, d2) = cam.ray(100, 100), cam.ray(700, 500)
        self.assertTrue(close(d1, d2))
        self.assertGreater(C._norm(C._sub(o1, o2)) if hasattr(C, "_norm") else math.dist(o1, o2), 1.0)
        px, py, _ = cam.project((1.0, 3.0, 2.0))
        o, d = cam.ray(px, py)
        self.assertAlmostEqual(o[0], 1.0, places=9)
        self.assertAlmostEqual(o[2], 2.0, places=9)

    def test_a_point_behind_the_eye_has_no_pixel(self):
        px, py, depth = self.cam().project((0, -20, 1.5))
        self.assertTrue(math.isnan(px))
        self.assertLess(depth, 0)

    def test_bad_cameras_are_refused(self):
        for bad in [{"eye": [0, 0, 0], "target": [0, 0, 0]}, {"eye": [0, 0, 0], "target": [0, 0, 5], "up": [0, 0, 1]}, {"eye": [0, 0], "target": [1, 1, 1]},
                    {"eye": [0, 0, 0], "target": [1, 0, 0], "fov_deg": 0.1}, {"eye": [0, 0, 0], "target": [1, 0, 0], "width": 0}]:
            with self.assertRaises(C.CoordError):
                C.camera_from_dict(bad)


class WithTheModel(unittest.TestCase):
    def test_a_viewer_click_selects_the_same_face_the_model_binds(self):
        p = Project.create("coords", unit="mm")
        box = p.model.add_box(width=5, depth=0.25, height=3, center=(2.5, 0, 1.5), name="b")
        cam = C.camera_from_dict({"eye": [2.5, -8, 1.5], "target": [2.5, 0, 1.5], "width": 800, "height": 600})
        px, py, _ = cam.project((2.0, -0.125, 1.0))
        o, d = cam.ray(px, py)
        hit = GR.pick(p, {"origin": list(o), "direction": list(d), "tolerance": 0.005})
        self.assertEqual(hit["selected"], "face")
        rid = p.execute("ref.bind", {"id": box, "at": hit["hit"]["point"]})["result"]["ref"]
        face = GR.require_face(p, rid)
        frame = C.Frame.from_face(face)
        x, y = frame.to_sketch(hit["hit"]["point"], tolerance=1e-6)
        self.assertTrue(close(frame.to_world((x, y)), hit["hit"]["point"], 1e-9))


if __name__ == "__main__":
    unittest.main()
