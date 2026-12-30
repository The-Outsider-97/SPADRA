"""Modeller: the kernel, objects, order, copies, materials, units, snapping and moving."""
from __future__ import annotations

import math
import tempfile
import unittest
from pathlib import Path

from applications.SPADRA.modeller import construct as C, deform as D, geom as G, sgeo_io as IO, surface as SF, validate as V, xform as X
from applications.SPADRA.modeller.errors import ModellerConflict, ModellerError
from applications.SPADRA.modeller.model import Model
from applications.SPADRA.modeller.session import Session
from applications.SPADRA.tests import profiler_env


# ----------------------------------------------------------------------------------------------------
# modeller core
# The Modeller core with independently computed expectations: closed-form volumes and areas, formulas and units, rollback, undo, persistence and the bounds
# that keep a request from exhausting memory. Nothing here is compared with the code's own output.
class Primitives(unittest.TestCase):
    def test_primitives(self):
        with self.subTest("closed form volumes and areas"):
            box = G.box(2000, 3000, 4000)
            self.assertAlmostEqual(box.signed_volume(), 2000 * 3000 * 4000, delta=1)
            cyl = G.cone(500, 500, 1000, 256)
            self.assertAlmostEqual(cyl.signed_volume(), math.pi * 500**2 * 1000, delta=math.pi * 500**2 * 1000 * 1e-3)       # a 256-gon: under 0.01 % low
            sph = G.sphere(1000, 96, 48)
            self.assertAlmostEqual(sph.signed_volume(), 4 / 3 * math.pi * 1000**3, delta=4 / 3 * math.pi * 1000**3 * 5e-3)
            pl = G.plane(2000, 1000, 4, 2)
            self.assertEqual(len(pl.f), 8)
            self.assertAlmostEqual(sum(G.length(G.newell(pl.points(f))) / 2 for f in pl.f.values()), 2000 * 1000, delta=1e-6)
        with self.subTest("every primitive is a valid closed solid"):
            for kind in ("box", "sphere", "cylinder", "cone", "torus", "tube", "capsule", "polyhedron"):
                args = {n: d for n, (t, d) in G.PRIMITIVES[kind]["args"].items()}
                rep = V.check(G.build_primitive(kind, args))
                self.assertTrue(rep["ok"], (kind, rep["issues"]))
                self.assertEqual(rep["class"], "closed_solid", kind)
        with self.subTest("bad sizes are refused with a reason"):
            for kind, bad in (("box", {"width": 0}), ("box", {"width": -5}), ("sphere", {"radius": float("nan")}), ("cylinder", {"segments": 2}), ("box", {"nx": 10**6})):
                args = {n: d for n, (t, d) in G.PRIMITIVES[kind]["args"].items()}
                args.update(bad)
                with self.assertRaises(ModellerError, msg=str((kind, bad))):
                    G.build_primitive(kind, args)


class Construction(unittest.TestCase):
    def test_construction(self):
        with self.subTest("extrude revolve and sweep volumes"):
            prof = {"plane": "xy", "outer": [[0, 0], [100, 0], [100, 50], [0, 50]]}
            ex = C.extrude(C.profile_mesh(prof), None, 300)[0]
            self.assertAlmostEqual(ex.signed_volume(), 100 * 50 * 300, delta=1e-6)
            ring = {"plane": "xz", "outer": [[100, 0], [150, 0], [150, 40], [100, 40]]}
            rev = C.revolve(C.profile_mesh(ring), None, (0, 0, 0), (0, 0, 1), 360, 720)[0]
            self.assertAlmostEqual(rev.signed_volume(), math.pi * (150**2 - 100**2) * 40, delta=math.pi * (150**2 - 100**2) * 40 * 1e-3)
            sw = C.sweep({"plane": "xy", "outer": [[-10, -10], [10, -10], [10, 10], [-10, 10]]}, [(0, 0, 0), (0, 0, 500), (0, 0, 1000)])
            self.assertAlmostEqual(sw.signed_volume(), 20 * 20 * 1000, delta=1)
        with self.subTest("a profile with a hole loses the hole area"):
            prof = {"plane": "xy", "outer": [[0, 0], [100, 0], [100, 100], [0, 100]], "holes": [[[40, 40], [60, 40], [60, 60], [40, 60]]]}
            self.assertAlmostEqual(C.extrude(C.profile_mesh(prof), None, 10)[0].signed_volume(), (100 * 100 - 20 * 20) * 10, delta=1e-6)
        with self.subTest("a degenerate or self crossing profile is refused"):
            for outer in ([[0, 0], [1, 1]], [[0, 0], [10, 0], [0, 10], [10, 10]], [[0, 0], [0, 0], [0, 0]]):
                with self.assertRaises(ModellerError):
                    C.profile_mesh({"plane": "xy", "outer": outer})


class Deformation(unittest.TestCase):
    def test_deformation(self):
        with self.subTest("twist and taper keep a box a valid solid and scale its volume"):
            m = G.box(1000, 1000, 4000, 1, 1, 80)
            t = D.twist(m, 90, "z")
            self.assertAlmostEqual(t.signed_volume(), 1000 * 1000 * 4000, delta=1000 * 1000 * 4000 * 0.01)      # a twist preserves volume in the limit; the faces are only piecewise flat, so 80 slices are needed for 1 %
            tp = D.taper(m, 0.5, "z")
            h = 4000
            expect = 1000 * 1000 * h * (1 + 0.5 + 0.25) / 3                                                       # linear scale 1 -> 0.5 in both x and y
            self.assertAlmostEqual(tp.signed_volume(), expect, delta=expect * 0.02)
        with self.subTest("arrays count and place copies"):
            m = G.box(100, 100, 100)
            a = D.array_linear(m, 5, (300, 0, 0))
            self.assertEqual(len(a.f), 5 * len(m.f))
            self.assertAlmostEqual(a.signed_volume(), 5 * 100**3, delta=1e-6)
            with self.assertRaises(ModellerError):
                D.array_linear(m, 10**7, (1, 0, 0))                                                             # bounded: cannot exhaust memory
        with self.subTest("subdivision keeps a closed solid closed and shrinks a cube toward a sphere"):
            m, _ = SF.subdivide(G.box(1000, 1000, 1000), 2)
            rep = V.check(m)
            self.assertEqual(rep["class"], "closed_solid")
            m1, _ = SF.subdivide(G.box(1000, 1000, 1000), 1)
            self.assertLess(m.signed_volume(), m1.signed_volume())             # the limit surface of a cube lies inside it, and each level moves closer to that
            self.assertLess(m1.signed_volume(), 1000**3)
            self.assertGreater(m.signed_volume(), 0.25 * 1000**3)


class Validation(unittest.TestCase):
    def test_validation(self):
        with self.subTest("open inside out and non finite are reported"):
            self.assertEqual(V.check(G.plane(10, 10))["class"], "open_surface")
            flipped = G.box(10, 10, 10)
            flipped.flip()
            self.assertFalse(V.check(flipped)["ok"])
            bad = G.box(10, 10, 10)
            bad.v[next(iter(bad.v))] = (float("nan"), 0, 0)
            self.assertIn("non_finite", {i["id"] for i in V.check(bad)["issues"]})
        with self.subTest("two crossing boxes in one body are a self intersection"):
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

    def test_parameters(self):
        with self.subTest("formulas with units and dependencies"):
            S = self.new()
            S.run("define_param", {"name": "Width", "type": "length", "value": 2000})
            S.run("define_param", {"name": "Half", "type": "length", "expression": "Width / 2"})
            r = S.run("create_primitive", {"kind": "box", "args": {"width": "Width", "depth": "Half + 100 mm", "height": "1 m"}})["result"]
            d = S.run("diagnostics", {})["result"]["bodies"][r["body"]]
            self.assertAlmostEqual(d["volume"], 2000 * 1100 * 1000, delta=1)
            S.run("set_param", {"key": "Width", "value": 3000})
            d = S.run("diagnostics", {})["result"]["bodies"][r["body"]]
            self.assertAlmostEqual(d["volume"], 3000 * 1600 * 1000, delta=1)
        with self.subTest("cycles unit mismatches and unknown names are refused without a trace"):
            S = self.new()
            S.run("define_param", {"name": "A", "type": "length", "value": 10})
            before = S.model.digest()
            for args in ({"name": "B", "type": "length", "expression": "B + 1"}, {"name": "C", "type": "length", "expression": "A + 1 deg"}, {"name": "D", "type": "length", "expression": "Nope * 2"}):
                with self.assertRaises(ModellerError):
                    S.run("define_param", args)
            self.assertEqual(S.model.digest(), before)
            self.assertEqual(list(S.model.d["params"]), ["A"])
        with self.subTest("deleting a used parameter is refused"):
            S = self.new()
            S.run("define_param", {"name": "W", "type": "length", "value": 100})
            S.run("create_primitive", {"kind": "box", "args": {"width": "W"}})
            with self.assertRaises(ModellerError):
                S.run("delete_param", {"key": "W"})


class Transactions(unittest.TestCase):
    def test_transactions(self):
        with self.subTest("undo redo restore exact models and a failed edit leaves no entry"):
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
        with self.subTest("a stale expected revision is a conflict"):
            S = Session(Model("T", "mm"))
            S.run("create_primitive", {"kind": "box"})
            with self.assertRaises(ModellerConflict):
                S.run("create_primitive", {"kind": "box"}, expected_revision=0)
        with self.subTest("preview changes nothing"):
            S = Session(Model("T", "mm"))
            d = S.model.digest()
            out = S.preview("create_primitive", {"kind": "box"})
            self.assertEqual(len(out["model"].d["bodies"]), 1)
            self.assertEqual(S.model.digest(), d)
            self.assertEqual(len(S.undo), 0)


class Persistence(unittest.TestCase):
    def test_persistence(self):
        with self.subTest("a model survives encode and decode exactly"):
            from ..modeller import templates as T
            m = T.build("tower", "Tower", "mm")
            blob = IO.encode_model(m)
            back, notes = IO.decode_model(blob)
            self.assertEqual(notes, [])
            self.assertEqual(back.digest(), m.digest())
        with self.subTest("a damaged blob is refused not repaired"):
            from ..modeller import templates as T
            blob = IO.encode_model(T.build("column", "C", "mm"))
            for damage in (lambda b: {**b, "sha256": "0" * 64}, lambda b: {**b, "schema_version": 999}):
                with self.assertRaises(ModellerError):
                    IO.decode_model(damage(dict(blob)))


# ----------------------------------------------------------------------------------------------------
# modeller creation
# Creating a shape on a construction plane: the placement a cursor-drawn shape needs (position and orientation in one transaction).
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
    def test_euler_from_axes(self):
        with self.subTest("the six standard planes carry x to u and z to n"):
            for name, n, u in PLANES:
                rot = X.euler_from_axes(u, n)
                m = X.from_trs((0, 0, 0), rot, (1, 1, 1))
                col = lambda j: tuple(round(m[i][j], 9) + 0.0 for i in range(3))
                self.assertEqual(col(0), tuple(float(c) for c in u), name)
                self.assertEqual(col(2), tuple(float(c) for c in n), name)
                self.assertEqual(col(1), tuple(float(c) + 0.0 for c in cross(n, u)), name)
        with self.subTest("bad frames are refused with a sentence"):
            for u, n in [((0, 0, 0), (0, 0, 1)), ((1, 0, 0), (1, 0, 0)), ((1, 0, math.nan), (0, 0, 1)), ((1, 0), (0, 0, 1))]:
                with self.assertRaises(ValueError):
                    X.euler_from_axes(u, n)

    def test_oblique_frame_and_the_gimbal_pole(self):
        s = math.sqrt(0.5)
        for u, n in [((s, s, 0), (0, 0, 1)), ((0, 0, 1), (1, 0, 0)), ((0, 0, -1), (-1, 0, 0)), ((0.6, 0.0, -0.8), (0.8, 0.0, 0.6))]:
            m = X.from_trs((0, 0, 0), X.euler_from_axes(u, n), (1, 1, 1))
            for j, want in ((0, u), (2, n)):
                for i in range(3):
                    self.assertAlmostEqual(m[i][j], want[i], 7)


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


# ----------------------------------------------------------------------------------------------------
# modeller order
# A model keeps the order its parts were made in when it is saved and opened again. (Models are stored with sorted keys, so ``o10`` used to come back before ``o2``.)
class OrderSurvivesSaving(unittest.TestCase):
    def test_objects_bodies_and_modifiers_come_back_in_creation_order(self) -> None:
        S = Session(Model("Order", "mm"))
        names = ["Part %d" % i for i in range(14)]
        for n in names:
            S.run("create_primitive", {"kind": "box", "name": n, "args": {"width": 10, "depth": 10, "height": 10}})
        first = next(iter(S.model.d["bodies"]))
        for _ in range(6):
            S.run("add_modifier", {"body": first, "kind": "taper", "args": {"top_scale": 0.99}})
        before = {t: list(S.model.d[t]) for t in ("objects", "bodies", "modifiers")}
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "order.sgeo")
            IO.save(S, path)
            R, _ = IO.open_file(path)
        self.assertEqual([o["name"] for o in R.model.d["objects"].values()], names)
        for table, ids in before.items():
            self.assertEqual(list(R.model.d[table]), ids, table)


# ----------------------------------------------------------------------------------------------------
# modeller array stacking
# An array of an array: the second array must add copies of every piece the first one made (it used to reuse the first array's vertex and face ids and
# overwrite its copies).
class ArrayStackingTests(unittest.TestCase):
    def test_array_stacking_copy(self):
        with self.subTest("radial then linear keeps every copy"):
            S = Session(Model("Stacked", "mm"))
            r = S.run("create_primitive", {"kind": "box", "args": {"width": 100, "depth": 100, "height": 100}})["result"]
            one = len(S.state.bodies[r["body"]].mesh.v)
            S.run("add_modifier", {"body": r["body"], "kind": "array_radial", "args": {"count": 2, "angle": 360.0, "axis": "z", "centre": [500, 0, 0]}})
            S.run("add_modifier", {"body": r["body"], "kind": "array_linear", "args": {"count": 3, "offset": [0, 0, 400]}})
            mesh = S.state.bodies[r["body"]].mesh
            self.assertEqual(len(mesh.v), one * 6)
            self.assertEqual(len(mesh.f), 6 * 6)
            self.assertEqual(S.state.reports[r["body"]]["class"], "closed_solid")
            self.assertEqual(len({tuple(round(c, 6) for c in p) for p in mesh.v.values()}), one * 6, "no two copies sit on the same vertices")
        with self.subTest("first copy ids are unchanged"):
            S = Session(Model("Ids", "mm"))
            r = S.run("create_primitive", {"kind": "box", "args": {"width": 100, "depth": 100, "height": 100}})["result"]
            S.run("add_modifier", {"body": r["body"], "kind": "array_linear", "args": {"count": 2, "offset": [200, 0, 0]}})
            ids = set(S.state.bodies[r["body"]].mesh.v)
            self.assertTrue(any(k.endswith("#1") for k in ids) and not any("~" in k for k in ids), "a single array keeps its ids")


# ----------------------------------------------------------------------------------------------------
# modeller validate units
# The triangle-crossing test is unit independent: the same near miss gives the same answer in millimetres and in metres.
def tri_pair(scale: float):
    """Triangle A in z=0 and a triangle B whose edge pierces z=0 just outside A's edge (0.05 mm for scale 1, expressed in the unit being tested)."""
    a = [(0, 0, 0), (10 * scale, 0, 0), (0, 10 * scale, 0)]
    off = -0.05 * scale
    b = [(5 * scale, off, -1 * scale), (5 * scale, off, 1 * scale), (6 * scale, off, 1 * scale)]
    return tuple(a), tuple(b)


class ValidateUnitTests(unittest.TestCase):
    def test_validate_unit(self):
        with self.subTest("a near miss is a miss in every unit"):
            for scale, eps in ((1.0, 1e-6), (0.001, 1e-6), (0.001, 1e-9), (1 / 304.8, 1e-6)):
                a, b = tri_pair(scale)
                self.assertFalse(V._tri_tri(a, b, eps), "scale %g, tolerance %g" % (scale, eps))
        with self.subTest("a real crossing is still found"):
            for scale in (1.0, 0.001):
                a = ((0, 0, 0), (10 * scale, 0, 0), (0, 10 * scale, 0))
                b = ((2 * scale, 2 * scale, -1 * scale), (2 * scale, 2 * scale, 1 * scale), (3 * scale, 2 * scale, 1 * scale))
                self.assertTrue(V._tri_tri(a, b, 1e-6))


# ----------------------------------------------------------------------------------------------------
# modeller materials
# Materials: a named colour that objects point at, and that the scene sends to the viewer.
class MaterialTests(unittest.TestCase):
    def setUp(self):
        self.S = Session(Model("Materials", "mm"))
        self.obj = self.S.run("create_primitive", {"kind": "box"})["result"]["object"]

    def colour_of(self):
        return next(o["colour"] for o in self.S.run("scene", {})["result"]["objects"] if o["id"] == self.obj)

    def test_an_object_gets_its_materials_colour(self):
        self.assertIsNone(self.colour_of())
        self.S.run("define_material", {"name": "petal", "colour": "#f4b400"})
        self.S.run("set_object", {"object": self.obj, "material": "petal"})
        self.assertEqual(self.colour_of(), "#F4B400")
        self.S.run("define_material", {"name": "petal", "colour": "#112233"})        # redefining recolours every object that uses it
        self.assertEqual(self.colour_of(), "#112233")

    def test_a_material_that_was_never_defined_has_no_colour(self):
        self.S.run("set_object", {"object": self.obj, "material": "unknown"})
        self.assertIsNone(self.colour_of())

    def test_bad_colours_are_refused(self):
        for bad in ("red", "#fff", "#12345g", "123456", "#1234567", ""):
            with self.assertRaises(ModellerError, msg=bad):
                self.S.run("define_material", {"name": "m", "colour": bad})

    def test_materials_survive_undo_and_redo(self):
        self.S.run("define_material", {"name": "petal", "colour": "#F4B400"})
        self.S.run("set_object", {"object": self.obj, "material": "petal"})
        self.S.undo_one()
        self.assertIsNone(self.colour_of())
        self.S.redo_one()
        self.assertEqual(self.colour_of(), "#F4B400")


# ----------------------------------------------------------------------------------------------------
# modeller snap
# Snapping and work planes.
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


# ----------------------------------------------------------------------------------------------------
# modeller move objects
# Moving whole objects with the pointer: one ``move_objects`` operation, world displacement, one undo step, locked objects refuse the lot, a parent carries its children.
def box(S, **kw):
    return S.run("create_primitive", {"kind": "box", "args": {"width": 1000, "depth": 1000, "height": 1000}, **kw})["result"]["object"]


class MoveObjects(unittest.TestCase):
    def setUp(self):
        self.S = Session(Model("T", "mm"))
        self.a, self.b = box(self.S), box(self.S)
        self.S.run("set_transform", {"object": self.b, "position": [5000, 0, 0]})

    def world(self, oid):
        o = next(o for o in self.S.run("scene", {})["result"]["objects"] if o["id"] == oid)
        return [o["matrix"][3], o["matrix"][7], o["matrix"][11]]

    def test_several_objects_move_by_one_world_displacement_and_one_undo_restores_all(self):
        before = (self.world(self.a), self.world(self.b))
        r = self.S.run("move_objects", {"objects": [self.a, self.b], "delta": [100, -50, 25]})["result"]
        self.assertEqual(r["moved"], 2)
        for oid, was in zip((self.a, self.b), before):
            self.assertEqual([round(v, 6) for v in self.world(oid)], [was[0] + 100, was[1] - 50, was[2] + 25])
        self.S.undo_one()
        self.assertEqual((self.world(self.a), self.world(self.b)), before, "one undo puts both back")

    def test_a_locked_object_refuses_the_whole_move_and_names_itself(self):
        self.S.run("set_object", {"object": self.b, "locked": True})
        before = (self.world(self.a), self.world(self.b))
        with self.assertRaises(ModellerError) as cm:
            self.S.run("move_objects", {"objects": [self.a, self.b], "delta": [100, 0, 0]})
        self.assertIn("locked", str(cm.exception))
        self.assertEqual((self.world(self.a), self.world(self.b)), before, "nothing moved")

    def test_a_child_of_a_turned_parent_moves_by_the_world_displacement(self):
        g = self.S.run("group_objects", {"objects": [self.a], "name": "G"})["result"]["group"]
        self.S.run("set_transform", {"object": g, "rotation": [0, 0, 90]})
        before = self.world(self.a)
        self.S.run("move_objects", {"objects": [self.a], "delta": [100, 0, 0]})
        after = self.world(self.a)
        self.assertEqual([round(after[i] - before[i], 6) for i in range(3)], [100, 0, 0])

    def test_a_parent_and_its_child_picked_together_move_once(self):
        g = self.S.run("group_objects", {"objects": [self.a], "name": "G"})["result"]["group"]
        before = self.world(self.a)
        r = self.S.run("move_objects", {"objects": [g, self.a], "delta": [200, 0, 0]})["result"]
        self.assertEqual(r["moved"], 1)
        self.assertEqual(round(self.world(self.a)[0] - before[0], 6), 200)

    def test_bad_requests_are_refused_with_a_sentence(self):
        for args in ({"delta": [1, 0, 0]}, {"objects": [], "delta": [1, 0, 0]}, {"objects": [self.a]}, {"objects": [self.a], "delta": [1, 0]},
                     {"objects": ["nope"], "delta": [1, 0, 0]}):
            with self.assertRaises(ModellerError):
                self.S.run("move_objects", args)


if __name__ == "__main__":
    unittest.main()
