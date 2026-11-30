"""Sub-object mesh editing, selection, and object organisation (group, link, mirror, combine)."""
from __future__ import annotations

import unittest

from ..modeller.errors import ModellerError
from ..modeller.model import Model
from ..modeller.session import Session


def box(S, n=2, size=1000, **kw):
    r = S.run("create_primitive", {"kind": "box", "args": {"width": size, "depth": size, "height": size, "nx": n, "ny": n, "nz": n}, **kw})["result"]
    return r["object"], r["body"]


class MeshEdit(unittest.TestCase):
    def setUp(self):
        self.S = Session(Model("T", "mm"))
        self.o, self.b = box(self.S)
        self.S.run("convert_to_mesh", {"body": self.b})

    def mesh(self, b=None):
        return self.S.state.bodies[b or self.b].mesh

    def rep(self, b=None):
        return self.S.state.reports[b or self.b]

    def sel(self, **k):
        return self.S.run("select", {"body": self.b, **k})["result"]

    def test_parametric_body_is_not_editable_until_converted(self):
        o, b = box(self.S)
        with self.assertRaises(ModellerError) as cm:
            self.S.run("move_vertices", {"body": b, "vertices": ["x"], "delta": [1, 0, 0]})
        self.assertIn("convert", str(cm.exception).lower())
        with self.assertRaises(ModellerError):
            self.S.run("convert_to_mesh", {"body": self.b})        # already a mesh

    def test_convert_keeps_geometry_and_is_undoable(self):
        o, b = box(self.S, n=1)
        self.S.run("add_modifier", {"body": b, "kind": "twist", "args": {"angle": 45}})
        before = dict(self.mesh(b).v)
        self.S.run("convert_to_mesh", {"body": b})
        self.assertEqual(dict(self.mesh(b).v), before)
        self.assertEqual(self.S.model.d["bodies"][b]["stack"], [])
        self.S.undo_one()
        self.assertEqual(len(self.S.model.d["bodies"][b]["stack"]), 1)

    def test_soft_move_falls_off_with_distance(self):
        top = max(self.mesh().v, key=lambda v: (self.mesh().v[v][2], -abs(self.mesh().v[v][0]) - abs(self.mesh().v[v][1])))
        z0 = {v: p[2] for v, p in self.mesh().v.items()}
        self.S.run("move_vertices", {"body": self.b, "vertices": [top], "delta": [0, 0, 300], "falloff": 600})
        m = self.mesh()
        self.assertAlmostEqual(m.v[top][2], z0[top] + 300, 6)
        moved = [v for v in m.v if abs(m.v[v][2] - z0[v]) > 1e-9]
        self.assertGreater(len(moved), 1)
        self.assertTrue(all(abs(m.v[v][2] - z0[v]) < 300 for v in moved if v != top))
        self.assertEqual(self.rep()["class"], "closed_solid")

    def test_move_to_single_vertex_and_errors(self):
        v = next(iter(self.mesh().v))
        self.S.run("move_vertices", {"body": self.b, "vertices": [v], "to": [10, 20, 30]})
        self.assertEqual(tuple(self.mesh().v[v]), (10.0, 20.0, 30.0))
        with self.assertRaises(ModellerError):
            self.S.run("move_vertices", {"body": self.b, "vertices": ["nope"], "delta": [1, 0, 0]})
        with self.assertRaises(ModellerError):
            self.S.run("move_vertices", {"body": self.b, "vertices": [v]})

    def test_split_edge_adds_vertices_in_both_faces_and_stays_closed(self):
        e = sorted(self.mesh().edges())[0]
        n = len(self.mesh().v)
        r = self.S.run("split_edge", {"body": self.b, "edge": e, "count": 2})["result"]
        self.assertEqual(len(r["vertices"]), 2)
        self.assertEqual(len(self.mesh().v), n + 2)
        self.assertEqual(self.rep()["class"], "closed_solid")
        with self.assertRaises(ModellerError):
            self.S.run("split_edge", {"body": self.b, "edge": e, "t": 1.5})

    def test_face_operations_keep_a_valid_solid(self):
        up = self.sel(mode="normal", direction=[0, 0, 1], angle=5)["faces"]
        vol0 = self.rep()["volume"]
        self.S.run("inset_faces", {"body": self.b, "faces": [up[0]], "distance": 50})
        small = min(self.sel(mode="normal", direction=[0, 0, 1], angle=5)["faces"], key=lambda f: self.mesh().face_area(f))
        self.S.run("extrude_faces", {"body": self.b, "faces": [small], "distance": 200})
        self.assertEqual(self.rep()["class"], "closed_solid")
        self.assertGreater(self.rep()["volume"], vol0)

    def test_subdivide_faces_quad_and_fan_do_not_crack(self):
        f = list(self.mesh().f)[:2]
        self.S.run("subdivide_faces", {"body": self.b, "faces": f, "mode": "quad"})
        self.assertEqual(self.rep()["class"], "closed_solid")
        self.assertAlmostEqual(self.rep()["volume"], 1e9, delta=1e-3 * 1e9)
        self.S.run("subdivide_faces", {"body": self.b, "faces": [list(self.mesh().f)[0]], "mode": "fan"})
        self.assertEqual(self.rep()["class"], "closed_solid")

    def test_delete_then_cap_closes_the_solid(self):
        down = self.sel(mode="normal", direction=[0, 0, -1], angle=5)["faces"]
        self.S.run("delete_faces", {"body": self.b, "faces": [down[0]]})
        self.assertEqual(self.rep()["class"], "open_surface")
        loops = self.sel(mode="boundary")["loops"]
        self.assertEqual(len(loops), 1)
        self.S.run("cap_loop", {"body": self.b, "loop": loops[0]})
        self.assertEqual(self.rep()["class"], "closed_solid")
        self.assertAlmostEqual(self.rep()["volume"], 1e9, delta=1e3)

    def test_detach_opens_the_surface(self):
        up = self.sel(mode="normal", direction=[0, 0, 1], angle=5)["faces"]
        r = self.S.run("detach_faces", {"body": self.b, "faces": [up[0]], "allow_invalid": True})["result"]
        self.assertTrue(r["duplicated"])
        self.assertEqual(self.rep()["class"], "open_surface")

    def test_flip_reverses_volume_sign_and_is_reported_invalid(self):
        with self.assertRaises(ModellerError):
            self.S.run("flip_faces", {"body": self.b})             # turns it inside out: a new error, refused
        self.S.run("flip_faces", {"body": self.b, "allow_invalid": True})
        self.assertEqual(self.rep()["class"], "invalid")

    def test_merge_and_split_vertices(self):
        m = self.mesh()
        vs = [v for v in m.v if m.v[v][2] == 1000 and m.v[v][0] == 500][:2]
        self.S.run("merge_vertices", {"body": self.b, "vertices": vs, "allow_invalid": True})
        self.assertEqual(len(self.mesh().v), len(m.v) - 1)
        v = next(iter(self.mesh().v))
        r = self.S.run("split_vertices", {"body": self.b, "vertices": [v], "allow_invalid": True})["result"]
        self.assertTrue(r["created"][v])

    def test_extrude_open_edge_only(self):
        p = self.S.run("create_primitive", {"kind": "plane", "args": {"width": 1000, "depth": 1000, "nx": 1, "ny": 1}})["result"]["body"]
        self.S.run("convert_to_mesh", {"body": p})
        e = sorted(self.mesh(p).edges())[0]
        r = self.S.run("extrude_edges", {"body": p, "edges": [e], "distance": 300, "direction": [0, 0, 1]})["result"]
        self.assertEqual(len(r["faces"]), 1)
        self.assertEqual(len(self.mesh(p).f), 2)
        with self.assertRaises(ModellerError) as cm:
            self.S.run("extrude_edges", {"body": self.b, "edges": [sorted(self.mesh().edges())[0]], "distance": 10, "direction": [0, 0, 1]})
        self.assertIn("open edges", str(cm.exception))

    def test_slide_edge_moves_endpoints_along_the_face(self):
        p = self.S.run("create_primitive", {"kind": "plane", "args": {"width": 1000, "depth": 1000, "nx": 1, "ny": 1}})["result"]["body"]
        self.S.run("convert_to_mesh", {"body": p})
        m = self.mesh(p)
        fid = next(iter(m.f))
        e = next(k for k, u in m.edges().items() if fid in u)
        before = {v: m.v[v] for v in e.split("|")}
        self.S.run("slide_edge", {"body": p, "edge": e, "face": fid, "amount": 0.25})
        after = self.mesh(p).v
        self.assertTrue(all(before[v] != after[v] for v in before))
        with self.assertRaises(ModellerError):
            self.S.run("slide_edge", {"body": p, "edge": e, "face": fid, "amount": 1.5})

    def test_edge_loop_and_ring_on_a_subdivided_box(self):
        o, b = box(self.S, n=3)
        mesh = self.mesh(b)
        e = sorted(mesh.edges())[5]
        loop = self.S.run("select", {"body": b, "mode": "loop", "edge": e})["result"]["edges"]
        ring = self.S.run("select", {"body": b, "mode": "ring", "edge": e})["result"]["edges"]
        for r in (loop, ring):
            self.assertIn(e, r)
            self.assertEqual(len(r), len(set(r)))
        self.assertEqual(len(loop), 12)

    def test_selection_modes(self):
        s = self.sel(mode="box", min=[-1, -1, 999], max=[1, 1, 1001])
        self.assertTrue(s["vertices"])
        up = self.sel(mode="normal", direction=[0, 0, 1], angle=5)["faces"]
        grown = self.sel(mode="grow", faces=up)["faces"]
        self.assertTrue(set(grown).isdisjoint(up) and grown)
        w = self.sel(mode="soft", vertices=[next(iter(self.mesh().v))], radius=800)["weights"]
        self.assertEqual(max(w.values()), 1.0)
        with self.assertRaises(ModellerError):
            self.sel(mode="nonsense")


class Organisation(unittest.TestCase):
    def setUp(self):
        self.S = Session(Model("T", "mm"))

    def test_linked_copy_follows_source_and_can_be_made_unique(self):
        self.S.run("define_param", {"name": "W", "type": "length", "value": 1000})
        o, b = box(self.S, size="W")
        r = self.S.run("link_object", {"object": o, "offset": [3000, 0, 0]})["result"]
        lb = r["bodies"][b]
        self.assertAlmostEqual(self.S.state.bodies[lb].mesh.bounds()[1][0], 500, 6)
        self.S.run("set_param", {"key": "W", "value": 2000})
        self.assertAlmostEqual(self.S.state.bodies[lb].mesh.bounds()[1][0], 1000, 6)
        # the link places the source with its own transform and can have its own modifiers
        self.S.run("add_modifier", {"body": lb, "kind": "stretch", "args": {"factor": 2.0, "axis": "z"}})
        lz = self.S.state.bodies[lb].mesh.bounds()
        self.assertAlmostEqual(lz[1][2] - lz[0][2], 2 * 2000, 3)
        o3, b3 = box(self.S)
        with self.assertRaises(ModellerError):
            self.S.run("combine_bodies", {"bodies": [b, b3]})        # the source has a linked copy
        with self.assertRaises(ModellerError) as cm:
            self.S.run("delete_object", {"object": o})
        self.assertIn("linked copies", str(cm.exception))
        self.S.run("unlink_object", {"object": r["object"]})
        self.S.run("set_param", {"key": "W", "value": 500})
        self.assertAlmostEqual(self.S.state.bodies[lb].mesh.bounds()[1][0], 1000, 6)     # no longer follows

    def test_link_cycle_is_refused(self):
        o, b = box(self.S)
        r = self.S.run("link_object", {"object": o})["result"]
        lb = r["bodies"][b]
        with self.assertRaises(ModellerError) as cm:
            self._cycle(b, lb)
        self.assertIn("circle", str(cm.exception))

    def _cycle(self, b, lb):
        self.S.model.d["bodies"][b]["base"] = {"kind": "link", "source": lb}
        self.S._evaluate(self.S.model, None)

    def test_mirror_object_is_exact_and_closed(self):
        o, b = box(self.S)
        self.S.run("set_transform", {"object": o, "position": [2000, 0, 0]})
        r = self.S.run("mirror_object", {"object": o, "axis": "x", "offset": 0})["result"]
        mb = next(v for k, v in r["map"].items() if k == b)
        mesh = self.S.state.bodies[mb].mesh
        self.assertEqual(self.S.state.reports[mb]["class"], "closed_solid")
        self.assertAlmostEqual(self.S.state.reports[mb]["volume"], 1e9, delta=1)
        self.assertAlmostEqual(self.S.model.d["objects"][r["object"]]["transform"]["pos"][0], -2000, 6)

    def test_mirror_refuses_a_rotated_object(self):
        o, b = box(self.S)
        self.S.run("set_transform", {"object": o, "rotation": [0, 0, 30]})
        with self.assertRaises(ModellerError) as cm:
            self.S.run("mirror_object", {"object": o})
        self.assertIn("rotated", str(cm.exception))

    def test_group_keeps_world_position_and_ungroup_restores(self):
        o1, _ = box(self.S)
        o2, _ = box(self.S)
        self.S.run("set_transform", {"object": o1, "position": [100, 200, 0]})
        self.S.run("set_transform", {"object": o2, "position": [-300, 0, 50]})
        before = self.S.run("scene", {})["result"]["objects"]
        g = self.S.run("group_objects", {"objects": [o1, o2], "name": "Pair"})["result"]["group"]
        self.S.run("set_transform", {"object": g, "position": [1000, 0, 0]})
        self.S.run("ungroup_object", {"object": g})
        after = {o["id"]: o for o in self.S.run("scene", {})["result"]["objects"]}
        self.assertAlmostEqual(after[o1]["matrix"][3], 1100, 6)
        self.assertAlmostEqual(after[o2]["matrix"][3], 700, 6)

    def test_combine_bodies_merges_geometry(self):
        o1, b1 = box(self.S)
        o2, b2 = box(self.S)
        self.S.run("set_transform", {"object": o2, "position": [5000, 0, 0]})
        r = self.S.run("combine_bodies", {"bodies": [b1, b2]})["result"]
        self.assertEqual(r["removed"], [b2])
        rep = self.S.state.reports[b1]
        self.assertEqual(rep["components"], 2)
        self.assertAlmostEqual(rep["volume"], 2e9, delta=1)


if __name__ == "__main__":
    unittest.main()
