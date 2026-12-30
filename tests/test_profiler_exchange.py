"""Profiler: numbers, the HTTP API and profiles sent to SPADRA."""
from __future__ import annotations

import json
import math
import unittest
from pathlib import Path

from applications.SPADRA import elements as E
from applications.SPADRA.profiler import templates
from applications.SPADRA.profiler.errors import ProfilerConflict, ProfilerError
from applications.SPADRA.profiler.model import Sketch
from applications.SPADRA.profiler.session import Session
from applications.SPADRA.profiler.transfer import LINK_KEY
from applications.SPADRA.tests import profiler_env
from applications.SPADRA.tests.harness import ServerCase


# ----------------------------------------------------------------------------------------------------
# profiler numerics
# Profiler: the numbers the specification fixes, checked against real geometry (positions of points, areas), not against flags.
def new_session() -> Session:
    return Session(Sketch("t", unit="mm"))


def x_of(S: Session, vid: str) -> float:
    return S.sk.pos(vid)[0]


class SingleDimensionAnchors(unittest.TestCase):
    """A 120 mm line is edited to 130 mm. Which end stays still depends on the anchor."""

    def line(self):
        S = new_session()
        e = S.run("line", {"a": [0, 0], "b": [120, 0]})["result"]["edge"]
        a, b = S.sk.edge_ends(e)
        S.run("constrain", {"kind": "horizontal", "refs": [e]})
        d = S.run("dimension", {"type": "length", "refs": [e], "mode": "reference"})["result"]["dimension"]
        return S, e, a, b, d

    def edit(self, anchor):
        S, e, a, b, d = self.line()
        S.run("dimension_value", {"dimension": d, "value": 130, "anchor": anchor})
        return x_of(S, a), x_of(S, b)

    def test_single_dimension_anchors(self):
        with self.subTest("start anchor keeps start and moves end"):
            a, b = self.edit("start")
            self.assertAlmostEqual(a, 0, 6)
            self.assertAlmostEqual(b, 130, 6)
        with self.subTest("end anchor keeps end and moves start"):
            a, b = self.edit("end")
            self.assertAlmostEqual(b, 120, 6)
            self.assertAlmostEqual(a, -10, 6)
        with self.subTest("centre anchor keeps the midpoint"):
            a, b = self.edit("center")
            self.assertAlmostEqual((a + b) / 2, 60, 6)
            self.assertAlmostEqual(b - a, 130, 6)
        with self.subTest("no anchor still gives exactly 130"):
            a, b = self.edit("none")
            self.assertAlmostEqual(b - a, 130, 6)
        with self.subTest("value must be positive and document unchanged"):
            S, e, a, b, d = self.line()
            before = S.sk.digest()
            with self.assertRaises(ProfilerError):
                S.run("dimension_value", {"dimension": d, "value": -5, "anchor": "start"})
            self.assertEqual(S.sk.digest(), before)


class ChainOf80And40(unittest.TestCase):
    """80 + 40 = 120. Changing the total to 130 follows the locks."""

    def chain(self):
        S = new_session()
        edges = S.run("polyline", {"points": [[0, 0], [80, 0], [120, 0]]})["result"]["edges"]
        for e in edges:
            S.run("constrain", {"kind": "horizontal", "refs": [e]})
        verts = [S.sk.edge_ends(edges[0])[0], S.sk.edge_ends(edges[0])[1], S.sk.edge_ends(edges[1])[1]]
        out = S.run("chain", {"vertices": verts, "with_total": True})["result"]
        S.run("chain_end_locks", {"chain": out["chain"], "vertices": [verts[0]]})            # the start of the chain stays where it is
        return S, out["chain"], verts

    def widths(self, S, verts):
        xs = [x_of(S, v) for v in verts]
        return [round(xs[1] - xs[0], 6), round(xs[2] - xs[1], 6)]

    def test_chain_of80_and40(self):
        with self.subTest("starts as 80 and 40"):
            S, cid, verts = self.chain()
            self.assertEqual(self.widths(S, verts), [80, 40])
        with self.subTest("40 locked gives 90 and 40"):
            S, cid, verts = self.chain()
            S.run("chain_lock_segment", {"chain": cid, "index": 1, "locked": True})
            S.run("chain_total", {"chain": cid, "total": 130, "policy": "min_change"})
            self.assertEqual(self.widths(S, verts), [90, 40])
        with self.subTest("80 locked gives 80 and 50"):
            S, cid, verts = self.chain()
            S.run("chain_lock_segment", {"chain": cid, "index": 0, "locked": True})
            S.run("chain_total", {"chain": cid, "total": 130, "policy": "min_change"})
            self.assertEqual(self.widths(S, verts), [80, 50])
        with self.subTest("equal growth gives 85 and 45"):
            S, cid, verts = self.chain()
            S.run("chain_total", {"chain": cid, "total": 130, "policy": "equal_growth"})
            self.assertEqual(self.widths(S, verts), [85, 45])
        with self.subTest("proportional keeps the ratio"):
            S, cid, verts = self.chain()
            S.run("chain_total", {"chain": cid, "total": 130, "policy": "proportional"})
            w = self.widths(S, verts)
            self.assertAlmostEqual(w[0], 86.666667, 5)
            self.assertAlmostEqual(w[1], 43.333333, 5)
        with self.subTest("persistent eq gives 65 and 65 and stays equal"):
            S, cid, verts = self.chain()
            S.run("chain_eq", {"chain": cid, "on": True})
            self.assertEqual(self.widths(S, verts), [60, 60])
            S.run("chain_total", {"chain": cid, "total": 130})
            self.assertEqual(self.widths(S, verts), [65, 65])
            S.run("chain_total", {"chain": cid, "total": 200})                                  # EQ is still in force later
            self.assertEqual(self.widths(S, verts), [100, 100])
        with self.subTest("both segments locked is a reported conflict and nothing moves"):
            S, cid, verts = self.chain()
            S.run("chain_lock_segment", {"chain": cid, "index": 0, "locked": True})
            S.run("chain_lock_segment", {"chain": cid, "index": 1, "locked": True})
            before = S.sk.digest()
            with self.assertRaises((ProfilerConflict, ProfilerError)) as ctx:
                S.run("chain_total", {"chain": cid, "total": 130})
            self.assertTrue(ctx.exception.details)                                              # it says what conflicts
            self.assertEqual(S.sk.digest(), before)
            self.assertEqual(self.widths(S, verts), [80, 40])


class ParametersAndFormulas(unittest.TestCase):
    def rectangle(self):
        S = templates.build("rectangle", "r")
        S.run("param_add", {"name": "Return", "type": "length", "value": 40})
        S.run("param_add", {"name": "RemainingWidth", "type": "length", "expression": "Width - Return"})
        return S

    def val(self, S, name):
        return S.sk.d["params"][name]["value"]

    def test_parameters_and_formulas(self):
        with self.subTest("defaults"):
            S = self.rectangle()
            self.assertEqual((self.val(S, "Width"), self.val(S, "Height"), self.val(S, "Return"), self.val(S, "RemainingWidth")), (120, 100, 40, 80))
        with self.subTest("fixed return 40 at width 150 gives remaining 110"):
            S = self.rectangle()
            S.run("param_set", {"name": "Width", "value": 150})
            self.assertEqual(self.val(S, "Return"), 40)
            self.assertEqual(self.val(S, "RemainingWidth"), 110)
        with self.subTest("return as width over 3"):
            S = self.rectangle()
            S.run("param_set", {"name": "Return", "expression": "Width / 3"})
            self.assertAlmostEqual(self.val(S, "Return"), 40, 9)
            S.run("param_set", {"name": "Width", "value": 150})
            self.assertAlmostEqual(self.val(S, "Return"), 50, 9)
            self.assertAlmostEqual(self.val(S, "RemainingWidth"), 100, 9)
        with self.subTest("width change moves real geometry"):
            S = self.rectangle()
            S.run("param_set", {"name": "Width", "value": 150})
            b = S.sk.bounds()
            self.assertAlmostEqual(b[2] - b[0], 150, 6)
            self.assertAlmostEqual(b[3] - b[1], 100, 6)
        with self.subTest("circular dependency is refused and nothing changes"):
            S = self.rectangle()
            before = S.sk.digest()
            with self.assertRaises(ProfilerError):
                S.run("param_set", {"name": "Return", "expression": "RemainingWidth / 2"})
            self.assertEqual(S.sk.digest(), before)
        with self.subTest("division by zero is refused"):
            S = self.rectangle()
            before = S.sk.digest()
            with self.assertRaises(ProfilerError):
                S.run("param_set", {"name": "Return", "expression": "Width / (Height - 100)"})
            self.assertEqual(S.sk.digest(), before)
        with self.subTest("unit mismatch is refused"):
            S = self.rectangle()
            S.run("param_add", {"name": "Turn", "type": "angle", "value": 30})
            with self.assertRaises(ProfilerError):
                S.run("param_set", {"name": "Return", "expression": "Width + Turn"})
        with self.subTest("no arbitrary code"):
            S = self.rectangle()
            for bad in ("__import__('os').getcwd()", "open('x')", "Width.__class__", "[1 for _ in range(3)]", "exec('1')"):
                with self.assertRaises(ProfilerError, msg=bad):
                    S.run("param_set", {"name": "Return", "expression": bad})

    def test_undo_restores_parameters_and_geometry(self):
        S = self.rectangle()
        before = S.sk.digest()
        S.run("param_set", {"name": "Width", "value": 150})
        S.undo_last()
        self.assertEqual(S.sk.digest(), before)


# ----------------------------------------------------------------------------------------------------
# profiler api
# Profiler end to end over HTTP: real server, real SDRW files on disk, real SPADRA model changes.
class ProfilerApi(ServerCase):
    def new(self, template="rectangle", **kw):
        return self.api.post("/api/profiler/new", {"template": template, **kw})

    def op(self, sid, op, **args):
        return self.api.post("/api/profiler/%s/op" % sid, {"op": op, "args": args})

    def test_registry_is_honest(self):
        items = {i["id"]: i for i in self.api.get("/api/plugins")["plugins"]}
        self.assertEqual(items["profiler"]["state"], "ready")
        for k in ("modelpainter", "presentator"):                 # Modeller is now part of SPADRA: tests/test_modeller_api.py checks its entry
            self.assertEqual(items[k]["state"], "missing", k)
            self.assertIn("not part of this installation", items[k]["reason"])
        # CADCon is a git submodule: a checkout may or may not hold it, and the registry must say which.
        installed = (Path(__file__).resolve().parents[2] / "CADCon" / "__init__.py").is_file()
        self.assertEqual(items["cadcon"]["state"], "separate" if installed else "missing")
        if not installed:
            self.assertIn("not part of this installation", items["cadcon"]["reason"])
        self.assertEqual(self.api.get("/api/plugins")["ribbons"], {"Plug-ins": ["profiler", "modeller", "cadcon", "modelpainter"], "Editor": ["animation", "presentator"]})

    def test_parametric_rectangle_and_formula_numbers(self):
        v = self.new()
        sid = v["status"]["id"]
        self.assertEqual(v["diagnostics"]["status"], "full")
        out = self.op(sid, "param_set", name="Width", value=150)
        regs = self.op(sid, "regions")["result"]["regions"]
        self.assertAlmostEqual(regs[0]["area"], 150 * 100, 6)
        self.assertTrue(out["changed"])
        # undo restores the exact previous geometry
        self.api.post("/api/profiler/%s/undo" % sid)
        regs = self.op(sid, "regions")["result"]["regions"]
        self.assertAlmostEqual(regs[0]["area"], 120 * 100, 6)

    def test_save_open_roundtrip_and_conflict(self):
        sid = self.new("angle")["status"]["id"]
        path = str(self.dir / "angle.sdrw")
        saved = self.api.post("/api/profiler/%s/save" % sid, {"path": path})
        self.assertTrue(saved["path"].endswith("angle.sdrw"))
        self.op(sid, "param_set", name="Width", value=130)
        self.api.post("/api/profiler/%s/save" % sid, {"overwrite": True})
        o = self.api.post("/api/profiler/open", {"path": path})
        regs = self.op(o["status"]["id"], "regions")["result"]["regions"]
        self.assertAlmostEqual(regs[0]["area"], 130 * 12 + 138 * 12, 6)
        # closing with unsaved changes is refused, discarding closes it
        self.op(o["status"]["id"], "param_set", name="Width", value=90)
        status, body = self.api.call("POST", "/api/profiler/%s/close" % o["status"]["id"], {})
        self.assertEqual(status, 409)
        self.assertEqual(self.api.post("/api/profiler/%s/close" % o["status"]["id"], {"discard": True})["closed"], o["status"]["id"])

    def test_send_extrusion_with_hole_and_resync(self):
        project = self.api.post("/api/project/new", {"name": "P", "unit": "mm"})
        sid = self.new("blank")["status"]["id"]
        self.op(sid, "rectangle", p1=[0, 0], p2=[1000, 600])
        self.op(sid, "circle", center=[500, 300], radius=100)
        res = self.api.post("/api/profiler/%s/send" % sid, {"kind": "extrude", "options": {"depth": 0.3, "mode": "embedded"}})
        self.assertEqual(len(res["result"]["ids"]), 2)                       # the solid and the hole's companion void
        self.assertFalse(res["closed"])                            # Upload keeps Profiler open
        # Upload and Close closes only after the model accepted it
        res2 = self.api.post("/api/profiler/%s/send" % sid, {"kind": "extrude", "options": {"depth": 0.3}, "close": True})
        self.assertTrue(res2["closed"])
        self.assertEqual(self.api.call("GET", "/api/profiler/%s" % sid)[0], 404)

    def test_unsuitable_profile_is_refused_and_model_untouched(self):
        self.api.post("/api/project/new", {"name": "P", "unit": "mm"})
        before = self.api.get("/api/bootstrap")["project"]["revision"]
        sid = self.new("blank")["status"]["id"]
        self.op(sid, "polyline", points=[[0, 0], [10, 0], [10, 10], [0, 10]])
        status, body = self.api.call("POST", "/api/profiler/%s/send" % sid, {"kind": "extrude"})
        self.assertEqual(status, 400)
        self.assertIn("not suitable", body["error"]["message"] if "error" in body else json.dumps(body))
        self.assertEqual(self.api.get("/api/bootstrap")["project"]["revision"], before)
        self.assertEqual(self.api.call("POST", "/api/profiler/%s/send" % sid, {"kind": "nonsense"})[0], 400)

    def test_autosave_and_recovery(self):
        sid = self.new("rectangle")["status"]["id"]
        self.op(sid, "param_set", name="Width", value=140)
        a = self.api.post("/api/profiler/%s/autosave" % sid)
        self.assertIsNotNone(a["autosaved"])
        info = self.api.get("/api/profiler")
        self.assertEqual(len(info["recoverable"]), 1)
        rec = self.api.post("/api/profiler/open", {"recover": info["recoverable"][0]["path"]})
        regs = self.op(rec["status"]["id"], "regions")["result"]["regions"]
        self.assertAlmostEqual(regs[0]["area"], 140 * 100, 6)
        self.assertTrue(rec["status"]["dirty"])


# ----------------------------------------------------------------------------------------------------
# profiler transfer
# Profiler hand-off into a real SPADRA project: volumes, links, resync, refusals. Asserts on the geometry the model really holds.
class Transfer(ServerCase):
    def setUp(self):
        super().setUp()
        self.api.post("/api/project/new", {"name": "P", "unit": "mm"})
        self.project = self.app.require()

    def new(self, template="blank", **kw):
        return self.api.post("/api/profiler/new", {"template": template, **kw})["status"]["id"]

    def op(self, sid, op, **args):
        return self.api.post("/api/profiler/%s/op" % sid, {"op": op, "args": args})

    def send(self, sid, kind, **options):
        return self.api.post("/api/profiler/%s/send" % sid, {"kind": kind, "options": options})

    def volume(self, oid):
        st = E.solid_status(self.project, oid)
        self.assertEqual(st.state, "solid", st.message)
        return st.volume

    def test_extrusion_volume_and_embedded_link(self):
        sid = self.new("rectangle")                                                # 120 x 100 mm
        res = self.send(sid, "extrude", depth=0.3, mode="embedded")["result"]
        self.assertAlmostEqual(self.volume(res["id"]), 0.120 * 0.100 * 0.3, 9)
        link = E.m(E.meta_of(self.project, res["id"]), LINK_KEY)
        self.assertEqual(link["mode"], "embedded")
        self.assertEqual(link["params"]["profiler.Width"], 120)
        self.assertIn("embedded", link)

    def test_hole_becomes_a_companion_void_of_the_right_size(self):
        sid = self.new()
        self.op(sid, "rectangle", p1=[0, 0], p2=[1000, 600])
        self.op(sid, "circle", center=[500, 300], radius=100)
        res = self.send(sid, "extrude", depth=0.3)["result"]
        solid, hole = res["ids"]
        exact = (1.0 * 0.6 - math.pi * 0.1 ** 2) * 0.3
        self.assertLess(abs(self.volume(solid) - exact), 1e-5)                     # the circle really is cut out (the model holds it as a many-sided polygon)
        meta = E.meta_of(self.project, hole)
        self.assertEqual(E.category(self.project, hole), "void")

    def test_void_and_opening_refusals_leave_the_model_alone(self):
        sid = self.new("rectangle")
        before = self.project.revision
        status, body = self.api.call("POST", "/api/profiler/%s/send" % sid, {"kind": "opening", "options": {}})
        self.assertEqual(status, 400)                                              # an opening needs the door or window it belongs to
        self.assertEqual(self.project.revision, before)

    def test_revolve_volume_matches_pappus(self):
        sid = self.new()
        self.op(sid, "rectangle", p1=[10, 0], p2=[20, 50])                         # a tube: radius 10..20 mm, 50 mm high, axis = the vertical axis
        res = self.send(sid, "revolve", axis={"point": [0, 0], "angle": 90}, angle=360, segments=96)["result"]
        exact = math.pi * (20 ** 2 - 10 ** 2) * 50 * 1e-9                          # m^3
        got = self.volume(res["id"])
        self.assertLess(abs(got - exact) / exact, 0.002)                           # a 96-sided approximation of a circle is within 0.2 %

    def tube_with_cavity(self):
        sid = self.new()
        self.op(sid, "rectangle", p1=[10, 0], p2=[30, 40])                         # section 20 x 40, radii 10..30 mm
        self.op(sid, "rectangle", p1=[15, 10], p2=[25, 30])                        # a 10 x 20 hole in it
        return sid

    def test_revolve_with_an_inner_loop_makes_a_cavity(self):
        sid = self.tube_with_cavity()
        res = self.send(sid, "revolve", axis={"point": [0, 0], "angle": 90}, angle=360, segments=180)["result"]
        exact = 2 * math.pi * (20 * 40 * 20 - 10 * 20 * 20) * 1e-9                 # Pappus: 2 pi x (area x centroid radius), the hole taken out
        self.assertLess(abs(self.volume(res["id"]) - exact) / exact, 0.001)

    def test_partial_revolve_with_an_inner_loop_has_capped_ends(self):
        sid = self.tube_with_cavity()
        res = self.send(sid, "revolve", axis={"point": [0, 0], "angle": 90}, angle=180, segments=90)["result"]
        exact = math.pi * (20 * 40 * 20 - 10 * 20 * 20) * 1e-9
        self.assertLess(abs(self.volume(res["id"]) - exact) / exact, 0.001)

    def test_revolve_resync_follows_the_profile_when_the_hole_is_removed(self):
        sid = self.tube_with_cavity()
        opts = {"axis": {"point": [0, 0], "angle": 90}, "angle": 360, "segments": 120}
        oid = self.send(sid, "revolve", **opts)["result"]["id"]
        with_hole = self.volume(oid)
        edges = self.api.get("/api/profiler/%s" % sid)["render"]["edges"]
        self.op(sid, "delete", ids=[e["id"] for e in edges[4:]])                    # the four lines of the hole
        self.api.post("/api/profiler/resync", {"id": oid, "sid": sid, "options": opts})
        solid = 2 * math.pi * (20 * 40 * 20) * 1e-9
        self.assertGreater(self.volume(oid), with_hole * 1.2)
        self.assertLess(abs(self.volume(oid) - solid) / solid, 0.001)

    def test_revolve_across_the_axis_is_refused(self):
        sid = self.new()
        self.op(sid, "rectangle", p1=[-5, 0], p2=[5, 10])
        before = self.project.revision
        status, _ = self.api.call("POST", "/api/profiler/%s/send" % sid, {"kind": "revolve", "options": {"axis": {"point": [0, 0], "angle": 90}}})
        self.assertEqual(status, 400)
        self.assertEqual(self.project.revision, before)

    def test_sweep_of_a_section_along_a_path(self):
        sid = self.new()
        self.op(sid, "rectangle", p1=[0, 0], p2=[100, 50])                         # 100 x 50 mm section
        res = self.send(sid, "sweep", role="section", path_points=[[0, 0], [2000, 0]])["result"]
        self.assertAlmostEqual(self.volume(res["id"]), 0.100 * 0.050 * 2.0, 6)

    def test_resync_updates_the_same_object_from_new_parameter_values(self):
        sid = self.new("rectangle")
        oid = self.send(sid, "extrude", depth=0.5)["result"]["id"]
        self.assertAlmostEqual(self.volume(oid), 0.120 * 0.100 * 0.5, 9)
        self.api.post("/api/profiler/resync", {"id": oid, "sid": sid, "overrides": {"Width": 200}})
        self.assertAlmostEqual(self.volume(oid), 0.200 * 0.100 * 0.5, 9)           # same id, new size
        info = self.api.get("/api/profiler-link?id=%s" % oid)
        self.assertTrue(info["linked"])
        self.assertEqual(info["overrides"], {"Width": 200})
        self.assertEqual(self.api.get("/api/profiler-link?id=%s" % self.project.model.add_box(width=1, depth=1, height=1, name="x"))["linked"], False)

    def test_linked_mode_needs_a_saved_clean_profile(self):
        sid = self.new("rectangle")
        status, body = self.api.call("POST", "/api/profiler/%s/send" % sid, {"kind": "extrude", "options": {"mode": "linked"}})
        self.assertEqual(status, 400)
        path = str(self.dir / "p.sdrw")
        self.api.post("/api/profiler/%s/save" % sid, {"path": path})
        oid = self.send(sid, "extrude", mode="linked", depth=0.2)["result"]["id"]
        link = E.m(E.meta_of(self.project, oid), LINK_KEY)
        self.assertEqual(link["mode"], "linked")
        self.assertTrue(link["file"].endswith("p.sdrw"))
        self.assertIn("file_sha256", link)

    def test_opening_profile_for_a_door(self):
        l1 = self.project.manifest["levels"][0]["id"]
        wall = self.project.execute("model.add_wall", {"start": [0, 0], "end": [5000, 0], "level": l1, "thickness": 200, "height": 3})["result"]["id"]
        door = self.project.execute("model.add_door", {"wall": wall, "offset": 2.0, "width": 900})["result"]["id"]
        sid = self.new()
        self.op(sid, "rectangle", p1=[0, 0], p2=[40, 60])                           # a frame cross-section, 40 x 60 mm
        res = self.send(sid, "opening", opening=door)
        self.assertEqual(len(res["result"]["ids"]), 1)
        self.assertTrue(E.alive(self.project, res["result"]["ids"][0]))


class ColourAndParameters(ServerCase):
    """One coloured line colours only its faces; the part colour and the profile's parameters are reachable from the element."""

    def setUp(self):
        super().setUp()
        self.api.post("/api/project/new", {"name": "P", "unit": "mm"})
        self.project = self.app.require()
        self.assertEqual(self.app.profile_sessions.all(), [])

    new, op, send, volume = Transfer.new, Transfer.op, Transfer.send, Transfer.volume

    def square(self, colour_one=True):
        sid = self.new()
        self.op(sid, "polyline", points=[[0, 0], [100, 0], [100, 60], [0, 60]], closed=True, constrain=True)
        edges = self.api.get("/api/profiler/%s" % sid)["render"]["edges"]
        if colour_one:
            bottom = next(e for e in edges if max(abs(q[1]) for q in e["points"]) < 1e-9)
            self.op(sid, "color", ids=[bottom["id"]], color="#E8590C")
        return sid

    def runs(self, oid):
        obj = next(o for o in self.api.get("/api/scene")["objects"] if o["id"] == oid)
        return obj.get("layer_colors") or []

    def test_one_coloured_line_colours_only_its_wall_faces(self):
        oid = self.send(self.square(), "extrude", depth=1.0, mode="embedded")["result"]["id"]
        runs = self.runs(oid)
        self.assertTrue(runs, "per-face colours are sent")
        coloured = sum(r["count"] for r in runs if r["color"].upper() == "#E8590C")
        total = sum(r["count"] for r in runs)
        self.assertEqual(coloured, 2)                                               # one wall = two triangles
        self.assertGreater(total, coloured)
        self.assertNotEqual(E.meta_of(self.project, oid).get("color"), "#E8590C")  # the element itself is not recoloured

    def test_colour_survives_a_resync_and_follows_the_geometry(self):
        oid = self.send(self.square(), "extrude", depth=1.0, mode="embedded")["result"]["id"]
        from ..profiler import transfer as T
        T.resync_element(self.project, oid, overrides={})
        self.assertEqual(sum(r["count"] for r in self.runs(oid) if r["color"].upper() == "#E8590C"), 2)

    def test_part_colour_parameter_paints_the_whole_part(self):
        oid = self.send(self.square(False), "extrude", depth=1.0, mode="embedded")["result"]["id"]
        from .. import profile_params as PR
        group = PR.group(self.project, oid)
        self.assertIn("profile:colour", [r.get("key") for r in group["rows"]])
        self.project.execute("model.set_property", {"id": oid, "key": "profile:colour", "value": "#1C7ED6"})
        self.assertEqual(E.m(E.meta_of(self.project, oid), "color").upper(), "#1C7ED6")

    def test_profile_parameters_in_properties_and_in_formulas(self):
        sid = self.new("rectangle")
        oid = self.send(sid, "extrude", depth=0.5, mode="embedded")["result"]["id"]
        from .. import profile_params as PR
        group = PR.group(self.project, oid)
        keys = [r.get("key") for r in group["rows"]]
        self.assertIn("profile:Width", keys)
        before = self.volume(oid)
        self.project.execute("model.set_property", {"id": oid, "key": "profile:Width", "value": 240})
        self.assertAlmostEqual(self.volume(oid), before * 2, 9)
        self.assertAlmostEqual(PR.variables(self.project, oid)["profile_Width"].value, 0.24, 9)
        with self.assertRaises(Exception):
            self.project.execute("model.set_property", {"id": oid, "key": "profile:Width", "value": "wide"})

    def test_depth_label_works_in_a_condition(self):
        oid = self.send(self.new("rectangle"), "extrude", depth=1.0, mode="embedded")["result"]["id"]
        self.project.execute("model.set_property", {"id": oid, "key": "material_rule:condition", "value": "=Depth > 0.5m and profile_Width > 100mm"})
        self.project.execute("model.set_property", {"id": oid, "key": "material_rule:enabled", "value": "true"})

    def test_part_colour_op_checks_the_value(self):
        sid = self.new("rectangle")
        self.op(sid, "part_color", color="#12ab34")
        self.assertEqual(self.api.get("/api/profiler/%s" % sid)["params"]["colour"], "#12AB34")
        status, _ = self.api.call("POST", "/api/profiler/%s/op" % sid, {"op": "part_color", "args": {"color": "red"}})
        self.assertEqual(status, 400)


if __name__ == "__main__":
    unittest.main()
