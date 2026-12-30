"""Planar topology and old-to-new face mapping (geotopo.py), on real meshes with known answers. No project, no mocks: the module under test is pure geometry."""
from __future__ import annotations

import unittest

from applications.SPADRA import geotopo as GT
from applications.SPADRA.geotopo import FaceSnap, Tol


def _orient(tri, outward):
    a, b, c = tri
    n = GT._cross(GT._sub(b, a), GT._sub(c, a))
    return tri if GT._dot(n, outward) > 0 else (a, c, b)


def mesh_of(tris_with_outward):
    verts, faces, index = [], [], {}
    for tri, outward in tris_with_outward:
        row = []
        for p in _orient(tri, outward):
            key = tuple(round(c, 9) for c in p)
            if key not in index:
                index[key] = len(verts)
                verts.append(list(p))
            row.append(index[key])
        faces.append(row)
    return verts, faces


def box(x0=0.0, x1=2.0, y0=0.0, y1=1.0, z0=0.0, z1=1.0, subdivide_front=False):
    """An axis-aligned box. ``subdivide_front`` triangulates the front face as two coplanar rectangles: geometrically that is still ONE face (coplanar neighbours merge)."""
    A, B, C, D = (x0, y0, z0), (x1, y0, z0), (x1, y1, z0), (x0, y1, z0)
    E, F, G, H = (x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1)
    t = []

    def quad(p, q, r, s_, out):
        t.append(((p, q, r), out))
        t.append(((p, r, s_), out))

    quad(A, D, C, B, (0, 0, -1))
    quad(E, F, G, H, (0, 0, 1))
    quad(B, C, G, F, (1, 0, 0))
    quad(A, E, H, D, (-1, 0, 0))
    quad(D, H, G, C, (0, 1, 0))
    if not subdivide_front:
        quad(A, B, F, E, (0, -1, 0))
    else:
        xm = (x0 + x1) / 2
        Mb, Mt = (xm, y0, z0), (xm, y0, z1)
        quad(A, Mb, Mt, E, (0, -1, 0))
        quad(Mb, B, F, Mt, (0, -1, 0))
        t[:] = [x for x in t if x[1] not in ((0, 0, -1), (0, 0, 1))]
        for z, out in ((z0, (0, 0, -1)), (z1, (0, 0, 1))):
            a, b, c, d, m = (x0, y0, z), (x1, y0, z), (x1, y1, z), (x0, y1, z), (xm, y0, z)
            t += [((a, m, d), out), ((m, b, c), out), ((m, c, d), out)]
    return mesh_of(t)


def notched(slot=(0.8, 1.2), depth=0.5):
    """The 2 x 1 x 1 box with a slot cut through its full height in the front face: the front face becomes two separate patches."""
    a, b = slot
    t = []

    def quad(p, q, r, s_, out):
        t.append(((p, q, r), out))
        t.append(((p, r, s_), out))

    def rect(x0, x1, y0, y1, z, out):
        quad((x0, y0, z), (x1, y0, z), (x1, y1, z), (x0, y1, z), out)

    for z, out in ((0.0, (0, 0, -1)), (1.0, (0, 0, 1))):
        rect(0, a, 0, depth, z, out)
        rect(0, a, depth, 1, z, out)
        rect(a, b, depth, 1, z, out)
        rect(b, 2, depth, 1, z, out)
        rect(b, 2, 0, depth, z, out)

    def wall(p0, p1, out):
        quad((p0[0], p0[1], 0), (p1[0], p1[1], 0), (p1[0], p1[1], 1), (p0[0], p0[1], 1), out)

    wall((0, 0), (a, 0), (0, -1, 0))
    wall((a, 0), (a, depth), (1, 0, 0))
    wall((a, depth), (b, depth), (0, -1, 0))
    wall((b, depth), (b, 0), (-1, 0, 0))
    wall((b, 0), (2, 0), (0, -1, 0))
    wall((2, 0), (2, depth), (1, 0, 0))                                  # walls are split where the top rectangles meet, so no edge has a T-junction
    wall((2, depth), (2, 1), (1, 0, 0))
    wall((2, 1), (b, 1), (0, 1, 0))
    wall((b, 1), (a, 1), (0, 1, 0))
    wall((a, 1), (0, 1), (0, 1, 0))
    wall((0, 1), (0, depth), (-1, 0, 0))
    wall((0, depth), (0, 0), (-1, 0, 0))
    return mesh_of(t)


def snaps(topology):
    return [f.snap() for f in topology.faces]


class Topology(unittest.TestCase):
    def test_topology(self):
        with self.subTest("box has six faces twelve edges eight corners"):
            top = GT.build_topology(*box())
            self.assertEqual((len(top.faces), len(top.edges), len(top.corners)), (6, 12, 8))
            self.assertEqual((top.open_edges, top.nonmanifold_edges, top.degenerate_triangles), (0, 0, 0))
            self.assertAlmostEqual(sum(f.area for f in top.faces), 2 * (2 * 1 + 2 * 1 + 1 * 1))
        with self.subTest("coplanar subdivision is one geometric face but a slot makes two"):
            # geometry alone cannot tell a subdivided coplanar face from one face: that identity has to come from SGEO's lineage (see georef.py)
            self.assertEqual(len(GT.build_topology(*box(subdivide_front=True)).faces), 6)
            top = GT.build_topology(*notched())
            fronts = sorted(round(f.area, 6) for f in top.faces if f.normal[1] < -0.5 and abs(f.offset) < 1e-9)
            self.assertEqual(fronts, [0.8, 0.8])
            self.assertEqual((top.open_edges, top.nonmanifold_edges), (0, 0))
        with self.subTest("degenerate triangles are counted not hidden"):
            v, f = box()
            v.append([0.5, 0.0, 0.0])
            v.append([1.0, 0.0, 0.0])
            v.append([1.5, 0.0, 0.0])                                         # three collinear points: a zero-area triangle
            f.append([len(v) - 3, len(v) - 2, len(v) - 1])
            top = GT.build_topology(v, f)
            self.assertEqual(top.degenerate_triangles, 1)
            self.assertEqual(len(top.faces), 6)
        with self.subTest("open mesh reports open edges"):
            v, f = box()
            top = GT.build_topology(v, f[:-1])
            self.assertGreater(top.open_edges, 0)
        with self.subTest("non finite and bad indices are refused"):
            v, f = box()
            with self.assertRaises(GT.TopologyError):
                GT.build_topology([[float("nan"), 0, 0]] + v[1:], f)
            with self.assertRaises(GT.TopologyError):
                GT.build_topology(v, [[0, 1, 99]])
            with self.assertRaises(GT.TopologyError):
                GT.build_topology(v, [])
        with self.subTest("inclined prism is handled"):
            # a box sheared in x as z grows: every side is still planar, two of them inclined
            v, f = box()
            v = [[x + 0.5 * z, y, z] for x, y, z in v]
            top = GT.build_topology(v, f)
            self.assertEqual(len(top.faces), 6)
            inclined = [fc for fc in top.faces if abs(fc.normal[0]) > 0.1 and abs(fc.normal[2]) > 0.1]
            self.assertEqual(len(inclined), 2)

    def test_two_coplanar_patches_that_only_touch_at_a_corner_are_two_faces(self):
        a = [((0, 0, 0), (1, 0, 0), (1, 1, 0)), ((0, 0, 0), (1, 1, 0), (0, 1, 0))]
        b = [((1, 1, 0), (2, 1, 0), (2, 2, 0)), ((1, 1, 0), (2, 2, 0), (1, 2, 0))]
        v, f = mesh_of([(t, (0, 0, 1)) for t in a + b])
        self.assertEqual(len(GT.build_topology(v, f).faces), 2)

    def test_deterministic_regardless_of_triangle_order(self):
        v, f = notched()
        a = GT.build_topology(v, f)
        b = GT.build_topology(v, list(reversed(f)))
        key = lambda top: sorted((tuple(round(c, 6) for c in x.normal), round(x.offset, 6), round(x.area, 6)) for x in top.faces)
        self.assertEqual(key(a), key(b))
        self.assertEqual(len(a.edges), len(b.edges))


class Mapping(unittest.TestCase):
    def setUp(self):
        self.top = GT.build_topology(*box())
        self.old = snaps(self.top)

    def front(self, snap_list):
        return next(i for i, s in enumerate(snap_list) if s.normal[1] < -0.5)

    def test_unchanged_geometry_resolves_every_face_one_to_one(self):
        res = GT.map_faces(self.old, self.old)
        self.assertTrue(all(r["state"] == "resolved" and r["coplanar"] and not r["moved"] for r in res))
        self.assertEqual(sorted(r["targets"][0] for r in res), list(range(6)))

    def test_a_face_that_is_divided_is_reported_as_split_with_its_pieces(self):
        new = snaps(GT.build_topology(*notched()))
        res = GT.map_faces(self.old, new)
        r = res[self.front(self.old)]
        self.assertEqual(r["state"], "split")
        self.assertEqual(len(r["targets"]), 2)
        self.assertAlmostEqual(sum(r["overlap"]), 0.8, places=6)         # the slot removed 20 % of the face: the pieces say how much of it is left
        # the other five faces are still one face each (top and bottom now have a notch: resized, not split)
        others = [x for i, x in enumerate(res) if i != self.front(self.old)]
        self.assertTrue(all(x["state"] == "resolved" for x in others))
        self.assertTrue(all(x["resized"] for i, x in enumerate(res) if abs(self.old[i].normal[2]) > 0.5))

    def test_faces_that_become_one_are_reported_as_merged(self):
        old = snaps(GT.build_topology(*notched()))
        new = snaps(GT.build_topology(*box()))
        res = GT.map_faces(old, new)
        pieces = [r for o, r in zip(old, res) if o.normal[1] < -0.5 and abs(o.offset) < 1e-9]
        self.assertEqual([r["state"] for r in pieces], ["merged", "merged"])
        self.assertEqual(pieces[0]["targets"], pieces[1]["targets"])
        # the slot's floor (a face at y = 0.5) has no counterpart once the slot is filled: it is deleted, it is not 'merged' into the front face
        slot_floor = next(r for o, r in zip(old, res) if o.normal[1] < -0.5 and abs(o.offset + 0.5) < 1e-9)
        self.assertEqual(slot_floor["state"], "deleted")

    def test_a_compatible_parameter_change_keeps_the_reference_and_says_the_face_moved(self):
        new = snaps(GT.build_topology(*box(y1=1.4)))                      # thicker box: the back face moves, the front stays
        res = GT.map_faces(self.old, new)
        back = next(i for i, s in enumerate(self.old) if s.normal[1] > 0.5)
        self.assertEqual(res[back]["state"], "resolved")
        self.assertTrue(res[back]["moved"])
        self.assertTrue(res[self.front(self.old)]["coplanar"])
        self.assertTrue(all(r["state"] == "resolved" for r in res))

    def test_a_face_that_is_removed_is_deleted_not_rebound_to_something_else(self):
        # replace the box by a wedge that has no face looking along +x
        wedge = [((0, 0, 0), (2, 0, 0), (0, 0, 1)), ((0, 1, 0), (0, 1, 1), (2, 1, 0)),
                 ((0, 0, 0), (0, 0, 1), (0, 1, 1)), ((0, 0, 0), (0, 1, 1), (0, 1, 0)),
                 ((0, 0, 0), (0, 1, 0), (2, 1, 0)), ((0, 0, 0), (2, 1, 0), (2, 0, 0)),
                 ((2, 0, 0), (2, 1, 0), (0, 1, 1)), ((2, 0, 0), (0, 1, 1), (0, 0, 1))]
        outs = [(0, -1, 0), (0, 1, 0), (-1, 0, 0), (-1, 0, 0), (0, 0, -1), (0, 0, -1), (1, 0, 1), (1, 0, 1)]
        new = snaps(GT.build_topology(*mesh_of(list(zip(wedge, outs)))))
        res = GT.map_faces(self.old, new)
        plus_x = next(i for i, s in enumerate(self.old) if s.normal[0] > 0.5)
        self.assertEqual(res[plus_x]["state"], "deleted")
        self.assertEqual(res[plus_x]["targets"], [])

    def test_two_equally_good_parallel_candidates_are_ambiguous_never_picked(self):
        # the old front face is gone from its plane; two parallel faces of equal size lie behind it, both overlapping it
        slab_a = box(y0=0.3, y1=0.5)
        slab_b = box(y0=0.6, y1=0.8)
        va, fa = slab_a
        vb, fb = slab_b
        v = va + vb
        f = fa + [[i + len(va) for i in t] for t in fb]
        new = snaps(GT.build_topology(v, f))
        res = GT.map_faces(self.old, new)
        r = res[self.front(self.old)]
        self.assertEqual(r["state"], "ambiguous")
        self.assertEqual(len(r["targets"]), 2)
        self.assertFalse(r["coplanar"])

    def test_opposite_faces_are_never_confused(self):
        res = GT.map_faces(self.old, self.old[::-1])
        for i, r in enumerate(res):
            self.assertEqual(r["state"], "resolved")
            self.assertEqual(r["targets"], [5 - i])
            self.assertLess(GT._dot(self.old[i].normal, self.old[5 - i].normal) + 1e-12, 2.0)

    def test_rotation_about_z_keeps_references_on_inclined_geometry(self):
        import math
        c, s = math.cos(0.4), math.sin(0.4)
        v, f = box()
        rot = [[c * x - s * y, s * x + c * y, z] for x, y, z in v]
        new = snaps(GT.build_topology(rot, f))
        res = GT.map_faces(self.old, new)
        # rotated about z: the +z and -z faces overlap the old ones (same orientation); the four sides no longer match
        z_faces = [i for i, s_ in enumerate(self.old) if abs(s_.normal[2]) > 0.5]
        for i in z_faces:
            self.assertEqual(res[i]["state"], "resolved")
        sides = [i for i in range(6) if i not in z_faces]
        self.assertTrue(all(res[i]["state"] == "deleted" for i in sides))

    def test_snapshots_survive_serialisation(self):
        for s in self.old:
            back = FaceSnap.from_dict(s.to_dict())
            self.assertAlmostEqual(GT.overlap_area(s, back), s.area, places=6)
        with self.assertRaises(GT.TopologyError):
            FaceSnap.from_dict({"normal": [0, 0, 1]})

    def test_overlap_work_is_bounded(self):
        s = self.old[0]
        with self.assertRaises(GT.TopologyError):
            GT.overlap_area(s, s, Tol(max_pairs=1))

    def test_overlap_area_of_partial_overlap(self):
        a = FaceSnap((0, 0, 1), 0.0, 1.0, (0.5, 0.5, 0), (((0, 0, 0), (1, 0, 0), (1, 1, 0)), ((0, 0, 0), (1, 1, 0), (0, 1, 0))))
        b = FaceSnap((0, 0, 1), 0.0, 1.0, (1.0, 0.5, 0), (((0.5, 0, 0), (1.5, 0, 0), (1.5, 1, 0)), ((0.5, 0, 0), (1.5, 1, 0), (0.5, 1, 0))))
        self.assertAlmostEqual(GT.overlap_area(a, b), 0.5, places=9)


class PlaneAlgebra(unittest.TestCase):
    def test_plane_algebra_point(self):
        with self.subTest("edge line and corner point of box faces"):
            top = GT.build_topology(*box())
            by = {tuple(round(c) for c in f.normal): f for f in top.faces}
            front, plus_x, plus_z = by[(0, -1, 0)], by[(1, 0, 0)], by[(0, 0, 1)]
            p, d = GT.plane_intersection_line(front.normal, front.offset, plus_x.normal, plus_x.offset)
            self.assertAlmostEqual(abs(d[2]), 1.0, places=9)
            self.assertAlmostEqual(p[0], 2.0, places=9)
            self.assertAlmostEqual(p[1], 0.0, places=9)
            corner = GT.three_plane_point([(front.normal, front.offset), (plus_x.normal, plus_x.offset), (plus_z.normal, plus_z.offset)])
            for a, b in zip(corner, (2.0, 0.0, 1.0)):
                self.assertAlmostEqual(a, b, places=9)
        with self.subTest("parallel planes have no line and dependent planes no point"):
            with self.assertRaises(GT.TopologyError):
                GT.plane_intersection_line((0, 0, 1), 0.0, (0, 0, 1), 1.0)
            with self.assertRaises(GT.TopologyError):
                GT.three_plane_point([((1, 0, 0), 0.0), ((0, 1, 0), 0.0), ((1, 1, 0), 0.0)])
        with self.subTest("ray triangle and point distance"):
            tri = ((0, 0, 0), (1, 0, 0), (0, 1, 0))
            self.assertAlmostEqual(GT.ray_triangle((0.2, 0.2, 2.0), (0, 0, -1), tri), 2.0)
            self.assertIsNone(GT.ray_triangle((2.0, 2.0, 2.0), (0, 0, -1), tri))
            self.assertAlmostEqual(GT.point_segment_distance((0.5, 1.0, 0.0), (0, 0, 0), (1, 0, 0)), 1.0)
            self.assertAlmostEqual(GT.point_segment_distance((3.0, 0.0, 0.0), (0, 0, 0), (1, 0, 0)), 2.0)


if __name__ == "__main__":
    unittest.main()
