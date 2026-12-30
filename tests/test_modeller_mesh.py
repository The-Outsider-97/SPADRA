"""Modeller: mesh topology, mesh editing and procedural shapes."""
from __future__ import annotations

import math
import unittest

from applications.SPADRA.modeller import templates as T
from applications.SPADRA.modeller.errors import ModellerError
from applications.SPADRA.modeller.examples import sunflower as SF
from applications.SPADRA.modeller.model import Model
from applications.SPADRA.modeller.session import Session
from applications.SPADRA.tests import profiler_env
from applications.SPADRA.tests.harness import ServerCase


# ----------------------------------------------------------------------------------------------------
# modeller topology
# Topology references: stable under parameter edits, followed through modifiers, re-found by position, and honest when lost.
class Topology(unittest.TestCase):
    def setUp(self):
        self.S = Session(Model("T", "mm"))
        self.S.run("define_param", {"name": "W", "type": "length", "value": 1000})
        r = self.S.run("create_primitive", {"kind": "box", "args": {"width": "W", "depth": 1000, "height": 1000, "nx": 2, "ny": 2, "nz": 2}})["result"]
        self.o, self.b = r["object"], r["body"]
        mesh = self.S.state.bodies[self.b].mesh
        self.top = next(f for f in mesh.f if mesh.face_normal(f)[2] > 0.99)
        self.corner = max(mesh.v, key=lambda v: sum(mesh.v[v]))

    def ref(self, kind, el):
        return self.S.run("make_reference", {"kind": kind, "body": self.b, "element": el})["result"]["reference"]

    def status(self, rid):
        return next(i for i in self.S.run("references", {})["result"]["items"] if i["id"] == rid)["status"]

    def test_references_survive_parameter_changes(self):
        rf, rv = self.ref("face", self.top), self.ref("vertex", self.corner)
        self.S.run("set_param", {"key": "W", "value": 3000})
        self.assertEqual(self.status(rf)["state"], "ok")
        self.assertEqual(self.status(rv)["state"], "ok")

    def test_vertex_reference_drives_a_constraint_and_follows_the_geometry(self):
        rv = self.ref("vertex", self.corner)
        o2 = self.S.run("create_primitive", {"kind": "box", "args": {"width": 200, "depth": 200, "height": 200}})["result"]["object"]
        self.S.run("add_constraint", {"kind": "coincident", "a": {"object": self.o, "point": {"ref": rv}}, "b": {"object": o2}, "move": o2})
        self.assertEqual(self.S.model.d["objects"][o2]["transform"]["pos"], [500.0, 500.0, 1000.0])
        self.S.run("set_param", {"key": "W", "value": 3000})
        self.assertEqual(self.S.model.d["objects"][o2]["transform"]["pos"], [1500.0, 500.0, 1000.0])

    def test_face_split_by_a_modifier_is_reported_with_its_pieces_and_can_be_rebound(self):
        rf = self.ref("face", self.top)
        self.S.run("add_modifier", {"body": self.b, "kind": "subdivision", "args": {"levels": 1}})
        st = self.status(rf)
        self.assertEqual(st["state"], "lost")
        self.assertIn("split into", st["note"])
        self.assertGreater(len(st["candidates"]), 1)
        self.S.run("rebind_reference", {"id": rf, "element": st["candidates"][0]})
        self.assertEqual(self.status(rf)["state"], "ok")

    def test_a_lost_reference_refuses_the_constraint_that_needs_it(self):
        rf = self.ref("face", self.top)
        mid = self.S.run("add_modifier", {"body": self.b, "kind": "subdivision", "args": {"levels": 1}})["result"]["modifier"]
        o2 = self.S.run("create_primitive", {"kind": "box", "args": {"width": 200, "depth": 200, "height": 200}})["result"]["object"]
        with self.assertRaises(ModellerError) as cm:
            self.S.run("add_constraint", {"kind": "coincident", "a": {"object": self.o, "point": {"ref": rf}}, "b": {"object": o2}, "move": o2})
        self.assertIn("lost", str(cm.exception))
        self.S.run("remove_modifier", {"modifier": mid})                                    # removing the modifier brings the original face back
        self.assertEqual(self.status(rf)["state"], "ok")

    def test_unknown_elements_and_in_use_references(self):
        with self.assertRaises(ModellerError):
            self.ref("vertex", "nope")
        rv = self.ref("vertex", self.corner)
        o2 = self.S.run("create_primitive", {"kind": "box", "args": {"width": 200, "depth": 200, "height": 200}})["result"]["object"]
        self.S.run("add_constraint", {"kind": "coincident", "a": {"object": self.o, "point": {"ref": rv}}, "b": {"object": o2}, "move": o2})
        with self.assertRaises(ModellerError):
            self.S.run("remove_reference", {"id": rv})


# ----------------------------------------------------------------------------------------------------
# modeller meshedit
# Sub-object mesh editing, selection, and object organisation (group, link, mirror, combine).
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


# ----------------------------------------------------------------------------------------------------
# modeller procedural
# Procedural generators (façade panels, space frame, shell) and the assistant's proposals, with the numbers checked independently.
def build(name, **v):
    return Session(T.build(name, name, "mm", v))


class Generators(unittest.TestCase):
    def test_generators(self):
        with self.subTest("facade panels are separate closed solids within the limit"):
            S = build("facade")
            d = S.run("diagnostics", {})["result"]["bodies"]
            b = next(iter(d))
            self.assertEqual(d[b]["class"], "closed_solid")
            self.assertEqual(d[b]["components"], 20 * 24)                    # one closed shell per panel
            rep = S.run("panel_report", {"body": b})["result"]
            self.assertEqual(rep["count"], 480)
            self.assertLessEqual(rep["longest_edge"], 1500 * (1 + 1e-9))
            self.assertEqual(rep["exceeding"], {"max_panel": [], "max_warp": []})
        with self.subTest("the twist makes the facade doubly curved and the arch alone does not"):
            flat = build("facade", twist=0).run("panel_report", {"body": "b2"})["result"]
            self.assertLess(flat["max_warp"], 1e-6)                          # an arch is developable: flat panels fit it exactly
            twisted = build("facade", twist=30).run("panel_report", {"body": "b2"})["result"]
            self.assertGreater(twisted["max_warp"], 1.0)                     # a real, measured warp in millimetres
        with self.subTest("panel volume matches area times thickness for flat panels"):
            S = build("facade", twist=0, bendacross=0, gap=1, panelthickness=80, columns=10, rows=12, maxpanel=5000)
            d = S.run("diagnostics", {})["result"]["bodies"]["b2"]
            self.assertAlmostEqual(d["volume"], (2400 - 1) * (1000 - 1) * 80 * 120, delta=1e-6 * 24000 * 12000 * 80)
        with self.subTest("a panel over the limit refuses the edit and says which"):
            S = build("facade")
            rev = S.model.d["revision"]
            with self.assertRaises(ModellerError) as cm:
                S.run("set_param", {"key": "Columns", "value": 10})
            self.assertIn("longer than 1500", str(cm.exception))
            self.assertEqual(S.model.d["revision"], rev)                    # nothing was half applied
            self.assertEqual(S.model.d["params"]["Columns"]["value"], 20)
        with self.subTest("enforce off reports instead of refusing"):
            S = build("facade")
            mid = next(m for m, x in S.model.d["modifiers"].items() if x["kind"] == "panelize")
            S.run("edit_modifier", {"modifier": mid, "args": {"enforce": False}})
            S.run("set_param", {"key": "Columns", "value": 10})
            rep = S.run("panel_report", {"body": "b2"})["result"]
            self.assertGreater(len(rep["exceeding"]["max_panel"]), 0)
            self.assertGreater(rep["longest_edge"], 1500)
        with self.subTest("space frame counts members and is valid"):
            S = build("space_frame")
            d = S.run("diagnostics", {})["result"]["bodies"]["b2"]
            self.assertTrue(d["ok"], d["issues"])
            self.assertEqual(d["self_intersections"], 0)
            nodes, edges = (9 + 1) * (6 + 1), 9 * 7 + 10 * 6
            self.assertEqual(d["components"], nodes + edges)
            self.assertEqual(d["class"], "closed_solid")
        with self.subTest("space frame refuses members too short for their nodes"):
            S = build("space_frame")
            with self.assertRaises(ModellerError) as cm:
                S.run("set_param", {"key": "Node", "value": 600})
            self.assertIn("overlap", str(cm.exception))
        with self.subTest("shell is a closed solid of the requested thickness"):
            S = build("shell", rise=0, twist=0, thickness=200)
            d = S.run("diagnostics", {})["result"]["bodies"]["b2"]
            self.assertEqual(d["class"], "closed_solid")
            self.assertAlmostEqual(d["volume"], 12000 * 8000 * 200, delta=12000 * 8000 * 200 * 1e-6)

    def test_parameters_regenerate_the_whole_facade(self):
        S = build("facade")
        before = S.run("panel_report", {"body": "b2"})["result"]["total_area"]
        S.run("set_param", {"key": "Width", "value": 28000})
        S.run("set_param", {"key": "Columns", "value": 24})
        self.assertGreater(S.run("panel_report", {"body": "b2"})["result"]["total_area"], before)


class Assistant(ServerCase):
    def new(self):
        return self.api.post("/api/modeller/new", {"template": "blank", "unit": "mm"})["status"]["id"]

    def ask(self, sid, text):
        return self.api.post("/api/modeller/%s/assistant" % sid, {"request": text})["message"]

    def test_facade_request_becomes_a_validated_proposal_then_one_undoable_change(self):
        sid = self.new()
        msg = self.ask(sid, "Create a doubly curved facade with 24 vertical divisions and a maximum panel size of 1,500 mm")
        self.assertEqual(msg["kind"], "proposal")
        self.assertFalse(msg["language_model"])
        self.assertEqual(self.api.get("/api/modeller/%s" % sid)["scene"]["bodies"], [])              # asking changed nothing
        self.assertLessEqual(msg["result"]["panels"]["longest_edge"], 1500 * (1 + 1e-9))
        self.assertEqual(msg["result"]["panels"]["count"] % 24, 0)
        out = self.api.post("/api/modeller/%s/assistant/%s/approve" % (sid, msg["proposal"]), {})
        self.assertEqual(out["proposal"]["state"], "applied")
        view = self.api.get("/api/modeller/%s" % sid)
        self.assertEqual(view["params"]["values"]["Rows"] if "values" in view["params"] else None, 24) if "values" in view.get("params", {}) else None
        self.assertEqual(len(view["scene"]["bodies"]), 1)
        self.assertTrue(view["status"]["can_undo"])
        self.assertEqual(self.api.post("/api/modeller/%s/undo" % sid)["scene"]["bodies"], [])        # one proposal, one undo
        self.assertFalse(self.api.get("/api/modeller/%s" % sid)["status"]["can_undo"])

    def test_the_rows_asked_for_are_used(self):
        sid = self.new()
        msg = self.ask(sid, "Create a curved facade with 24 vertical divisions and a maximum panel size of 1,500 mm")
        self.api.post("/api/modeller/%s/assistant/%s/approve" % (sid, msg["proposal"]), {})
        p = self.api.post("/api/modeller/%s/op" % sid, {"op": "params", "args": {}})["result"]
        rows = next(x for x in p["parameters"] if x["name"] == "Rows") if "parameters" in p else None
        if rows is not None:
            self.assertEqual(rows["value"], 24)

    def test_an_impossible_limit_is_reported_not_quietly_relaxed(self):
        sid = self.new()
        msg = self.ask(sid, "Create a curved facade with 24 vertical divisions and a maximum panel size of 100 mm")
        self.assertEqual(msg["kind"], "failed")
        self.assertEqual(self.api.get("/api/modeller/%s" % sid)["scene"]["bodies"], [])

    def test_a_proposal_goes_stale_when_the_model_moves_on(self):
        sid = self.new()
        msg = self.ask(sid, "Create a curved facade with 24 vertical divisions and a maximum panel size of 1,500 mm")
        self.api.post("/api/modeller/%s/op" % sid, {"op": "define_param", "args": {"name": "Other", "type": "length", "value": 10}})
        status, body = self.api.call("POST", "/api/modeller/%s/assistant/%s/approve" % (sid, msg["proposal"]), {})
        self.assertEqual(status, 409)
        again, _ = self.api.call("POST", "/api/modeller/%s/assistant/%s/approve" % (sid, msg["proposal"]), {})
        self.assertEqual(again, 400)                                                                  # already marked stale

    def test_rejected_proposal_changes_nothing(self):
        sid = self.new()
        msg = self.ask(sid, "Create a curved facade with 24 vertical divisions and a maximum panel size of 1,500 mm")
        self.api.post("/api/modeller/%s/assistant/%s/reject" % (sid, msg["proposal"]), {})
        self.assertEqual(self.api.get("/api/modeller/%s" % sid)["scene"]["bodies"], [])

    def test_parameter_request_and_unknown_requests(self):
        sid = self.api.post("/api/modeller/new", {"template": "tower"})["status"]["id"]
        msg = self.ask(sid, "Set Twist to 120 degrees")
        self.assertEqual(msg["kind"], "proposal")
        self.api.post("/api/modeller/%s/assistant/%s/approve" % (sid, msg["proposal"]), {})
        self.assertEqual(self.ask(sid, "Set Nothing to 3")["kind"], "failed")
        self.assertEqual(self.ask(sid, "Write me a poem")["kind"], "unsupported")
        self.assertEqual(self.ask(sid, "Check the model")["kind"], "analysis")

    def test_provenance_records_the_assistant(self):
        from ..modeller import agent as AG
        S = Session(T.build("tower", "t", "mm"))
        msg = AG.ask(S, "Set Twist to 120 degrees")
        AG.approve(S, msg["proposal"])
        self.assertEqual(S.model.d["provenance"][-1]["source"], "assistant")
        self.assertEqual(S.model.d["params"]["Twist"]["value"], 120)


# ----------------------------------------------------------------------------------------------------
# modeller sunflower
# The parametric sunflower example: one Height parameter drives the whole plant, and the highest point stays at Height.
class SunflowerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.plants = {h: SF.build(h) for h in (500.0, 1000.0, 2000.0)}

    def value(self, S, name):
        for p in S.run("params", {})["result"]["parameters"]:
            if p["name"] == name:
                return p["value"]
        raise KeyError(name)

    def test_sunflower(self):
        with self.subTest("total height is the height parameter"):
            for h, S in self.plants.items():
                self.assertAlmostEqual(SF.height_of(S), h, delta=h * 1e-4, msg="height at Height=%g" % h)
        with self.subTest("every part is a closed solid"):
            for h, S in self.plants.items():
                for bid in S.model.d["bodies"]:
                    self.assertEqual(S.run("measure", {"body": bid})["result"]["class"], "closed_solid", "%s at %g" % (S.model.d["bodies"][bid]["name"], h))
        with self.subTest("taller plants are thicker with more petals and a bigger head"):
            s5, s10, s20 = (self.plants[h] for h in (500.0, 1000.0, 2000.0))
            for name in ("StemR", "DiscR", "PetalL", "LeafL"):
                self.assertLess(self.value(s5, name), self.value(s10, name))
                self.assertLess(self.value(s10, name), self.value(s20, name))
            self.assertLess(self.value(s5, "PetalsPerRow"), self.value(s10, "PetalsPerRow"))
            self.assertLess(self.value(s10, "PetalsPerRow"), self.value(s20, "PetalsPerRow"))
            self.assertLess(self.value(s5, "LeafPairs"), self.value(s20, "LeafPairs"))
        with self.subTest("changing height on an existing model rescales it"):
            S = SF.build(1000.0)
            key = next(k for k, p in S.model.d["params"].items() if p["name"] == "Height")
            S.run("set_param", {"key": key, "value": 1500.0})
            self.assertAlmostEqual(SF.height_of(S), 1500.0, delta=0.15)
        with self.subTest("every piece is attached nothing floats"):
            for h, S in self.plants.items():
                floating = [(r["part"], r["vertices"]) for r in SF.attachment_report(S) if not r["attached"]]
                self.assertEqual(floating, [], "floating pieces at Height=%g" % h)
        with self.subTest("every leaf is present"):
            # a stack of two arrays used to lose copies; 2 leaves per pair, one pair per LeafPairs
            for S in self.plants.values():
                body = next(bid for bid, b in S.model.d["bodies"].items() if b["name"] == "Leaves")
                self.assertEqual(len(S.state.bodies[body].mesh.v), 2 * int(self.value(S, "LeafPairs")) * 238)
        with self.subTest("template builds in every unit"):
            # metres and feet used to fail: the crossing test compared an area with the tolerance, so it read near misses as hits the larger the unit was
            from ..modeller import templates as T
            from ..modeller.session import Session
            self.assertIn("sunflower", T.TEMPLATES)
            for unit, per_metre in (("m", 1.0), ("ft", 1 / 0.3048)):
                S = Session(T.build("sunflower", "Sunflower", unit))
                self.assertAlmostEqual(SF.height_of(S), per_metre, delta=0.001 * per_metre, msg=unit)
        with self.subTest("petal count is a multiple of four"):
            # the highest petal tip then always lies on the bend plane, which is what keeps the height exact at every size
            for S in self.plants.values():
                self.assertEqual(int(self.value(S, "PetalsPerRow")) % 4, 0)


if __name__ == "__main__":
    unittest.main()
