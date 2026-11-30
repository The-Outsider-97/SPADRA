"""The Modeller core with independently computed expectations: closed-form volumes and areas, formulas and units, rollback, undo, persistence and the bounds
that keep a request from exhausting memory. Nothing here is compared with the code's own output."""
from __future__ import annotations

import math
import unittest

from . import profiler_env  # noqa: F401
from ..modeller import construct as C
from ..modeller import deform as D
from ..modeller import geom as G
from ..modeller import sgeo_io as IO
from ..modeller import surface as SF
from ..modeller import validate as V
from ..modeller.errors import ModellerConflict, ModellerError
from ..modeller.model import Model
from ..modeller.session import Session


class Primitives(unittest.TestCase):
    def test_closed_form_volumes_and_areas(self):
        box = G.box(2000, 3000, 4000)
        self.assertAlmostEqual(box.signed_volume(), 2000 * 3000 * 4000, delta=1)
        cyl = G.cone(500, 500, 1000, 256)
        self.assertAlmostEqual(cyl.signed_volume(), math.pi * 500**2 * 1000, delta=math.pi * 500**2 * 1000 * 1e-3)       # a 256-gon: under 0.01 % low
        sph = G.sphere(1000, 96, 48)
        self.assertAlmostEqual(sph.signed_volume(), 4 / 3 * math.pi * 1000**3, delta=4 / 3 * math.pi * 1000**3 * 5e-3)
        pl = G.plane(2000, 1000, 4, 2)
        self.assertEqual(len(pl.f), 8)
        self.assertAlmostEqual(sum(G.length(G.newell(pl.points(f))) / 2 for f in pl.f.values()), 2000 * 1000, delta=1e-6)

    def test_every_primitive_is_a_valid_closed_solid(self):
        for kind in ("box", "sphere", "cylinder", "cone", "torus", "tube", "capsule", "polyhedron"):
            args = {n: d for n, (t, d) in G.PRIMITIVES[kind]["args"].items()}
            rep = V.check(G.build_primitive(kind, args))
            self.assertTrue(rep["ok"], (kind, rep["issues"]))
            self.assertEqual(rep["class"], "closed_solid", kind)

    def test_bad_sizes_are_refused_with_a_reason(self):
        for kind, bad in (("box", {"width": 0}), ("box", {"width": -5}), ("sphere", {"radius": float("nan")}), ("cylinder", {"segments": 2}), ("box", {"nx": 10**6})):
            args = {n: d for n, (t, d) in G.PRIMITIVES[kind]["args"].items()}
            args.update(bad)
            with self.assertRaises(ModellerError, msg=str((kind, bad))):
                G.build_primitive(kind, args)


class Construction(unittest.TestCase):
    def test_extrude_revolve_and_sweep_volumes(self):
        prof = {"plane": "xy", "outer": [[0, 0], [100, 0], [100, 50], [0, 50]]}
        ex = C.extrude(C.profile_mesh(prof), None, 300)[0]
        self.assertAlmostEqual(ex.signed_volume(), 100 * 50 * 300, delta=1e-6)
        ring = {"plane": "xz", "outer": [[100, 0], [150, 0], [150, 40], [100, 40]]}
        rev = C.revolve(C.profile_mesh(ring), None, (0, 0, 0), (0, 0, 1), 360, 720)[0]
        self.assertAlmostEqual(rev.signed_volume(), math.pi * (150**2 - 100**2) * 40, delta=math.pi * (150**2 - 100**2) * 40 * 1e-3)
        sw = C.sweep({"plane": "xy", "outer": [[-10, -10], [10, -10], [10, 10], [-10, 10]]}, [(0, 0, 0), (0, 0, 500), (0, 0, 1000)])
        self.assertAlmostEqual(sw.signed_volume(), 20 * 20 * 1000, delta=1)

    def test_a_profile_with_a_hole_loses_the_hole_area(self):
        prof = {"plane": "xy", "outer": [[0, 0], [100, 0], [100, 100], [0, 100]], "holes": [[[40, 40], [60, 40], [60, 60], [40, 60]]]}
        self.assertAlmostEqual(C.extrude(C.profile_mesh(prof), None, 10)[0].signed_volume(), (100 * 100 - 20 * 20) * 10, delta=1e-6)

    def test_a_degenerate_or_self_crossing_profile_is_refused(self):
        for outer in ([[0, 0], [1, 1]], [[0, 0], [10, 0], [0, 10], [10, 10]], [[0, 0], [0, 0], [0, 0]]):
            with self.assertRaises(ModellerError):
                C.profile_mesh({"plane": "xy", "outer": outer})


class Deformation(unittest.TestCase):
    def test_twist_and_taper_keep_a_box_a_valid_solid_and_scale_its_volume(self):
        m = G.box(1000, 1000, 4000, 1, 1, 80)
        t = D.twist(m, 90, "z")
        self.assertAlmostEqual(t.signed_volume(), 1000 * 1000 * 4000, delta=1000 * 1000 * 4000 * 0.01)      # a twist preserves volume in the limit; the faces are only piecewise flat, so 80 slices are needed for 1 %
        tp = D.taper(m, 0.5, "z")
        h = 4000
        expect = 1000 * 1000 * h * (1 + 0.5 + 0.25) / 3                                                       # linear scale 1 -> 0.5 in both x and y
        self.assertAlmostEqual(tp.signed_volume(), expect, delta=expect * 0.02)

    def test_arrays_count_and_place_copies(self):
        m = G.box(100, 100, 100)
        a = D.array_linear(m, 5, (300, 0, 0))
        self.assertEqual(len(a.f), 5 * len(m.f))
        self.assertAlmostEqual(a.signed_volume(), 5 * 100**3, delta=1e-6)
        with self.assertRaises(ModellerError):
            D.array_linear(m, 10**7, (1, 0, 0))                                                             # bounded: cannot exhaust memory

    def test_subdivision_keeps_a_closed_solid_closed_and_shrinks_a_cube_toward_a_sphere(self):
        m, _ = SF.subdivide(G.box(1000, 1000, 1000), 2)
        rep = V.check(m)
        self.assertEqual(rep["class"], "closed_solid")
        m1, _ = SF.subdivide(G.box(1000, 1000, 1000), 1)
        self.assertLess(m.signed_volume(), m1.signed_volume())             # the limit surface of a cube lies inside it, and each level moves closer to that
        self.assertLess(m1.signed_volume(), 1000**3)
        self.assertGreater(m.signed_volume(), 0.25 * 1000**3)


class Validation(unittest.TestCase):
    def test_open_inside_out_and_non_finite_are_reported(self):
        self.assertEqual(V.check(G.plane(10, 10))["class"], "open_surface")
        flipped = G.box(10, 10, 10)
        flipped.flip()
        self.assertFalse(V.check(flipped)["ok"])
        bad = G.box(10, 10, 10)
        bad.v[next(iter(bad.v))] = (float("nan"), 0, 0)
        self.assertIn("non_finite", {i["id"] for i in V.check(bad)["issues"]})

    def test_two_crossing_boxes_in_one_body_are_a_self_intersection(self):
        a, b = G.box(10, 10, 10), G.box(10, 10, 10)
        m = G.PolyMesh()
        for suffix, src, dx in (("a", a, 0), ("b", b, 5)):
            for vid, p in src.v.items():
                m.vertex(vid + suffix, (p[0] + dx, p[1], p[2]))
            for fid, loop in src.f.items():
                m.face(fid + suffix, [v + suffix for v in loop])
        self.assertIn("self_intersection", {i["id"] for i in V.check(m)["issues"]})


class Parameters(unittest.TestCase):
    def new(self):
        return Session(Model("T", "mm"))

    def test_formulas_with_units_and_dependencies(self):
        S = self.new()
        S.run("define_param", {"name": "Width", "type": "length", "value": 2000})
        S.run("define_param", {"name": "Half", "type": "length", "expression": "Width / 2"})
        r = S.run("create_primitive", {"kind": "box", "args": {"width": "Width", "depth": "Half + 100 mm", "height": "1 m"}})["result"]
        d = S.run("diagnostics", {})["result"]["bodies"][r["body"]]
        self.assertAlmostEqual(d["volume"], 2000 * 1100 * 1000, delta=1)
        S.run("set_param", {"key": "Width", "value": 3000})
        d = S.run("diagnostics", {})["result"]["bodies"][r["body"]]
        self.assertAlmostEqual(d["volume"], 3000 * 1600 * 1000, delta=1)

    def test_cycles_unit_mismatches_and_unknown_names_are_refused_without_a_trace(self):
        S = self.new()
        S.run("define_param", {"name": "A", "type": "length", "value": 10})
        before = S.model.digest()
        for args in ({"name": "B", "type": "length", "expression": "B + 1"}, {"name": "C", "type": "length", "expression": "A + 1 deg"}, {"name": "D", "type": "length", "expression": "Nope * 2"}):
            with self.assertRaises(ModellerError):
                S.run("define_param", args)
        self.assertEqual(S.model.digest(), before)
        self.assertEqual(list(S.model.d["params"]), ["A"])

    def test_deleting_a_used_parameter_is_refused(self):
        S = self.new()
        S.run("define_param", {"name": "W", "type": "length", "value": 100})
        S.run("create_primitive", {"kind": "box", "args": {"width": "W"}})
        with self.assertRaises(ModellerError):
            S.run("delete_param", {"key": "W"})


class Transactions(unittest.TestCase):
    def test_undo_redo_restore_exact_models_and_a_failed_edit_leaves_no_entry(self):
        S = Session(Model("T", "mm"))
        d0 = S.model.digest()
        S.run("create_primitive", {"kind": "box"})
        d1 = S.model.digest()
        with self.assertRaises(ModellerError):
            S.run("create_primitive", {"kind": "box", "args": {"width": -1}})
        self.assertEqual(S.model.digest(), d1)
        self.assertEqual(len(S.undo), 1)
        S.undo_one()
        self.assertEqual(S.model.digest().split(":")[-1] if ":" in S.model.digest() else S.model.digest(), d0.split(":")[-1] if ":" in d0 else d0)
        S.redo_one()
        self.assertEqual(len(S.model.d["bodies"]), 1)

    def test_a_stale_expected_revision_is_a_conflict(self):
        S = Session(Model("T", "mm"))
        S.run("create_primitive", {"kind": "box"})
        with self.assertRaises(ModellerConflict):
            S.run("create_primitive", {"kind": "box"}, expected_revision=0)

    def test_preview_changes_nothing(self):
        S = Session(Model("T", "mm"))
        d = S.model.digest()
        out = S.preview("create_primitive", {"kind": "box"})
        self.assertEqual(len(out["model"].d["bodies"]), 1)
        self.assertEqual(S.model.digest(), d)
        self.assertEqual(len(S.undo), 0)


class Persistence(unittest.TestCase):
    def test_a_model_survives_encode_and_decode_exactly(self):
        from ..modeller import templates as T
        m = T.build("tower", "Tower", "mm")
        blob = IO.encode_model(m)
        back, notes = IO.decode_model(blob)
        self.assertEqual(notes, [])
        self.assertEqual(back.digest(), m.digest())

    def test_a_damaged_blob_is_refused_not_repaired(self):
        from ..modeller import templates as T
        blob = IO.encode_model(T.build("column", "C", "mm"))
        for damage in (lambda b: {**b, "sha256": "0" * 64}, lambda b: {**b, "schema_version": 999}):
            with self.assertRaises(ModellerError):
                IO.decode_model(damage(dict(blob)))


if __name__ == "__main__":
    unittest.main()
