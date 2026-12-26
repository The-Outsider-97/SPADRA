"""Gutter runs, downpipe assemblies and ground drainage."""
from __future__ import annotations

import math
import tempfile
import unittest
from pathlib import Path

from applications.SPADRA import elements as E, forms as FX, geometry as G, gutters as GU
from applications.SPADRA.project import NS, Project
from applications.SPADRA.stairs import _world_triangles
from applications.tools.errors import BadRequest


# ----------------------------------------------------------------------------------------------------
# gutter runs
# Connected gutters against the real SGEO engine: pieces on consecutive eaves are one run with mitred corners that meet exactly, free ends are capped or
# open and can be extended, the run falls continuously to chosen low points, rain is traced to the downpipe it leaves by, and every change that would break a
# run is refused whole and undone as one step.
RECT = [[0, 0], [10000, 0], [10000, 6000], [0, 6000]]
L_SHAPE = [[0, 0], [10000, 0], [10000, 4000], [5000, 4000], [5000, 8000], [0, 8000]]          # counter-clockwise, with one reflex corner at (5, 4)


def area(poly):
    return abs(G.signed_area([tuple(q) for q in poly]))


class Case(unittest.TestCase):
    def setUp(self) -> None:
        self.p = Project.create("Runs")
        self.l1, self.l2, self.roof_level = (l["id"] for l in self.p.manifest["levels"])

    def run_(self, op, **params):
        return self.p.execute(op, params)["result"]

    def roof(self, kind="hip", points=RECT):
        return self.run_("model.add_roof", points=points, level=self.roof_level, roof=kind, pitch=30, thickness=200)["id"]

    def meta(self, oid):
        return self.p.model.get(oid)["metadata"]

    def gutters(self, roof, **extra):
        return self.run_("model.add_gutters", roof=roof, **extra)

    def ring(self, **extra):
        roof = self.roof("hip")
        return roof, self.gutters(roof, **extra)["gutters"]

    def mesh(self, g):
        f = GU.frame(self.p, g)
        return GU.segment_mesh(f, self.meta(g)[f"{NS}:gutter"])

    def vol(self, oid):
        return self.p.model.volume(oid, unit="m")


class Assembly(Case):
    def test_every_eave_of_a_hip_roof_is_one_closed_run_of_four_named_pieces(self):
        roof, gs = self.ring()
        self.assertEqual(len(gs), 4)
        self.assertEqual(len({self.meta(g)[f"{NS}:run"] for g in gs}), 1)
        self.assertEqual([self.p.model.get(g)["name"] for g in gs], [f"Half-round gutter · eave {i}" for i in (1, 2, 3, 4)])
        f = GU.frame(self.p, gs[2])
        self.assertEqual((f["ids"], f["chain"]["closed"], f["chain"]["fall_to"], f["chain"]["lows"]), (gs, True, "corners", [0.0, 10.0, 16.0, 26.0]))
        self.assertAlmostEqual(f["chain"]["total"], 32.0, places=9)

    def test_neighbouring_pieces_are_cut_on_the_bisector_and_their_outlines_tile_the_ring_exactly(self):
        roof, gs = self.ring()
        tiles = [GU.plan_outline(GU.frame(self.p, g)["chain"], GU.frame(self.p, g)["seg"]) for g in gs]
        self.assertAlmostEqual(sum(area(t) for t in tiles), (10.25 * 6.25) - 60.0, places=9)           # 125 mm of gutter all round, mitres leave no gap or overlap
        self.assertIn((10.125, -0.125), [tuple(round(c, 9) for c in p) for p in tiles[0]])               # the outer corner is shared by two pieces
        self.assertIn((10.125, -0.125), [tuple(round(c, 9) for c in p) for p in tiles[1]])

    def test_the_channel_is_continuous_across_every_corner_in_plan_and_in_height(self):
        roof, gs = self.ring()
        for i, g in enumerate(gs):
            nxt = gs[(i + 1) % 4]
            f = GU.frame(self.p, g)
            corner = f["b"]
            normal = (f["u"][0] + GU.frame(self.p, nxt)["u"][0], f["u"][1] + GU.frame(self.p, nxt)["u"][1])      # the mitre plane's normal bisects the two directions
            on_plane = lambda gid: {tuple(round(c, 9) for c in v) for v in self.mesh(gid)[0]                      # noqa: E731
                                    if abs((v[0] - corner[0]) * normal[0] + (v[1] - corner[1]) * normal[1]) < 1e-9}
            ours, theirs = on_plane(g), on_plane(nxt)
            self.assertGreaterEqual(len(ours), 8)                                                           # the whole section stands on the plane
            self.assertEqual(ours, theirs)                                                                  # the same points at the same heights: no step, no gap

    def test_the_run_falls_continuously_to_a_downpipe_at_every_corner(self):
        roof, gs = self.ring()
        pipes = [i for i in E.element_ids(self.p) if E.category(self.p, i) == "downpipe"]
        self.assertEqual(len(pipes), 4)                                                                  # one at each low point
        f = GU.frame(self.p, gs[0])
        self.assertAlmostEqual(f["high"] - 0.003 * f["chain"]["farthest"], GU.rim(f["chain"], 0.0, f["high"], f["fall"]), places=9)      # the corner is the low point
        self.assertAlmostEqual(GU.rim(f["chain"], 5.0, f["high"], f["fall"]), f["high"], places=9)                                      # mid-piece is the high point
        (_, _, z0), (_, _, z1) = self.p.model.world_bounds(gs[0])
        self.assertAlmostEqual(z1, f["high"], places=9)                                                  # the peak is a real vertex, not lost between the ends
        self.assertAlmostEqual(z1 - z0, 0.0625 + 0.003 * 5.0, places=9)
        self.assertEqual(E.check(self.p), [])

    def test_a_reflex_corner_is_mitred_the_other_way_and_the_pieces_still_tile(self):
        roof = self.roof("flat", L_SHAPE)
        gs = self.gutters(roof)["gutters"]
        self.assertEqual(len(gs), 6)
        tiles = [GU.plan_outline(GU.frame(self.p, g)["chain"], GU.frame(self.p, g)["seg"]) for g in gs]
        # a mitred band is perimeter x width plus w^2 for each right-angle convex corner and minus w^2 for each reflex one; the pieces overlap nowhere
        self.assertAlmostEqual(sum(area(t) for t in tiles), 0.125 * 36.0 + 0.125 ** 2 * (5 - 1), places=9)
        outlines = [GU.plan_outline(GU.frame(self.p, g)["chain"], GU.frame(self.p, g)["seg"]) for g in gs]
        reflex = [o for o in outlines if any(abs(c[0] - 5.0) < 1e-9 and abs(c[1] - 4.0) < 1e-9 for c in o)]
        self.assertEqual(len(reflex), 2)                                                                 # the two pieces that meet at (5, 4)
        for o in reflex:
            pts = [tuple(round(c, 9) for c in p) for p in o]
            self.assertIn((5.0, 4.0), pts)
            self.assertIn((5.125, 4.125), pts)                                                           # both are cut back to the inside of the bend

    def test_edges_that_do_not_touch_are_separate_runs_and_connect_false_keeps_even_neighbours_apart(self):
        roof = self.roof("gable")                                                                        # the two long eaves, 0 and 2
        a = self.gutters(roof)["gutters"]
        self.assertEqual(len({self.meta(g)[f"{NS}:run"] for g in a}), 2)
        roof2 = self.roof("hip")
        b = self.gutters(roof2, connect=False)["gutters"]
        self.assertEqual(len({self.meta(g)[f"{NS}:run"] for g in b}), 4)
        for g in b:
            f = GU.frame(self.p, g)
            self.assertEqual((f["seg"]["k0"], f["seg"]["k1"]), (None, None))                             # square ends, each capped
            self.assertEqual(f["ids"], [g])

    def test_a_partial_chain_has_two_free_ends_and_falls_to_its_end(self):
        roof = self.roof("hip")
        gs = self.gutters(roof, edges=[0, 1, 2])["gutters"]
        f = GU.frame(self.p, gs[1])
        self.assertEqual((f["chain"]["closed"], f["chain"]["fall_to"], f["chain"]["lows"], f["seg"]["k0"] is not None, f["seg"]["k1"] is not None), (False, "end", [26.0], True, True))
        first, last = GU.frame(self.p, gs[0])["seg"], GU.frame(self.p, gs[2])["seg"]
        self.assertEqual((first["k0"], last["k1"]), (None, None))                                       # the two free ends of the chain


class Ends(Case):
    def test_free_ends_are_closed_with_a_stop_end_plate_and_can_be_left_open(self):
        roof = self.roof("gable")
        capped = self.gutters(roof, edges=[0], downpipe=False)["gutters"][0]
        opened = self.gutters(roof, edges=[2], downpipe=False, end_start="open", end_end="open")["gutters"][0]
        for g, plates in ((capped, 2), (opened, 0)):
            f = GU.frame(self.p, g)
            th = f["thickness"]
            sec = abs(G.signed_area(GU.section("half_round", f["width"], f["depth"], th)))
            solid = abs(G.signed_area(GU._outside("half_round", f["width"], f["depth"])))
            self.assertAlmostEqual(self.vol(g), sec * (10.0 - plates * th) + plates * solid * th, places=9)
        self.assertGreater(self.vol(capped), self.vol(opened))

    def test_an_end_can_be_extended_or_shortened_but_not_a_mitred_one(self):
        roof = self.roof("hip")
        gs = self.gutters(roof, edges=[0, 1], downpipe=False)["gutters"]
        self.run_("model.set_property", id=gs[0], key="ext_start", value=300)
        (x0, _, _), (x1, _, _) = self.p.model.world_bounds(gs[0])
        self.assertAlmostEqual(x0, -0.3 - 0.0, places=9)
        self.run_("model.set_property", id=gs[0], key="ext_start", value=-200)
        self.assertAlmostEqual(self.p.model.world_bounds(gs[0])[0][0], 0.2, places=9)
        with self.assertRaises(BadRequest) as ctx:
            self.run_("model.set_property", id=gs[0], key="ext_end", value=100)                         # that end is mitred to eave 2
        self.assertIn("mitred", ctx.exception.message)
        with self.assertRaises(BadRequest):
            self.run_("model.set_property", id=gs[0], key="ext_start", value=-6000)
        self.assertAlmostEqual(self.meta(gs[0])[f"{NS}:ext_start"], -0.2, places=9)
        self.run_("model.set_property", id=gs[1], key="end_end", value="open")
        self.assertEqual(self.meta(gs[1])[f"{NS}:end_end"], "open")

    def test_offsets_move_the_whole_run_out_and_down(self):
        roof, gs = self.ring()
        before = self.p.model.world_bounds(gs[0])
        self.run_("model.set_property", id=gs[0], key="gap", value=50)
        self.run_("model.set_property", id=gs[0], key="drop", value=60)
        self.assertEqual({self.meta(g)[f"{NS}:gap"] for g in gs}, {0.05})                               # the run's, so every piece took it
        after = self.p.model.world_bounds(gs[0])
        self.assertAlmostEqual(after[0][1], before[0][1] - 0.05, places=9)
        self.assertAlmostEqual(after[1][2], before[1][2] - 0.04, places=9)
        areas = [area(GU.plan_outline(GU.frame(self.p, g)["chain"], GU.frame(self.p, g)["seg"])) for g in gs]
        self.assertAlmostEqual(sum(areas), (10 + 2 * 0.175) * (6 + 2 * 0.175) - (10 + 2 * 0.05) * (6 + 2 * 0.05), places=9)
        self.assertEqual(E.check(self.p), [])
        with self.assertRaises(BadRequest):
            self.run_("model.set_property", id=gs[0], key="gap", value=900)


class Editing(Case):
    def test_a_setting_of_the_run_is_the_whole_runs_and_one_undo_takes_it_all_back(self):
        roof, gs = self.ring()
        vols = [self.vol(g) for g in gs]
        self.run_("model.set_property", id=gs[1], key="gutter", value="box")
        self.assertEqual({self.meta(g)[f"{NS}:gutter"] for g in gs}, {"box"})
        self.assertEqual({self.meta(g)[f"{NS}:type"] for g in gs}, {"Box gutter"})
        self.assertNotEqual(vols[0], self.vol(gs[0]))
        self.p.undo()
        self.assertEqual({self.meta(g)[f"{NS}:gutter"] for g in gs}, {"half_round"})
        self.assertEqual([self.vol(g) for g in gs], vols)

    def test_a_closed_loop_cannot_fall_to_its_start_or_end_and_is_refused_whole(self):
        roof, gs = self.ring()
        with self.assertRaises(BadRequest) as ctx:
            self.run_("model.set_property", id=gs[0], key="fall_to", value="end")
        self.assertIn("closed loop", ctx.exception.message)
        self.assertEqual({self.meta(g)[f"{NS}:fall_to"] for g in gs}, {"corners"})
        self.run_("model.set_property", id=gs[0], key="fall_to", value="middle")
        self.assertEqual({self.meta(g)[f"{NS}:fall_to"] for g in gs}, {"middle"})
        self.assertEqual(GU.frame(self.p, gs[0])["chain"]["lows"], [16.0])

    def test_deleting_a_piece_caps_its_neighbours_and_resets_a_fall_that_no_longer_fits(self):
        roof, gs = self.ring()
        self.run_("model.delete", id=gs[1])
        a = GU.frame(self.p, gs[0])
        self.assertEqual(a["ids"], [gs[2], gs[3], gs[0]])                                               # the chain now runs 3, 4, 1
        self.assertEqual((a["chain"]["closed"], a["seg"]["k1"]), (False, None))
        self.assertEqual(self.meta(gs[0])[f"{NS}:end_end"], "cap")
        self.run_("model.delete", id=gs[3])
        self.run_("model.delete", id=gs[2])
        self.assertEqual(self.meta(gs[0])[f"{NS}:fall_to"], "end")                                      # one lone piece cannot fall to corners
        self.assertEqual(E.check(self.p), [])                                                            # it still has a downpipe at the end it now falls to
        self.p.undo()
        self.p.undo()
        self.p.undo()
        self.assertEqual(GU.frame(self.p, gs[0])["chain"]["closed"], True)
        self.assertEqual({self.meta(g)[f"{NS}:fall_to"] for g in gs}, {"corners"})

    def test_a_piece_can_be_added_to_a_run_and_takes_the_runs_settings(self):
        roof = self.roof("hip")
        first = self.gutters(roof, edges=[0, 1], gutter="box", fall=5)["gutters"]
        added = self.gutters(roof, edges=[2], run=first[0])["gutters"]
        f = GU.frame(self.p, added[0])
        self.assertEqual(f["ids"], [first[0], first[1], added[0]])
        self.assertEqual((self.meta(added[0])[f"{NS}:gutter"], self.meta(added[0])[f"{NS}:fall"], f["seg"]["k0"] is not None), ("box", 0.005, True))
        self.assertEqual(GU.frame(self.p, first[0])["seg"]["k1"] is not None, True)
        with self.assertRaises(BadRequest):
            self.gutters(roof, edges=[3], run=first[0], width=200)                                      # the run's settings are not given again
        far = self.roof("gable")
        self.gutters(far, edges=[0])
        with self.assertRaises(BadRequest):
            self.gutters(roof, edges=[3], run=first[0], connect=False)

    def test_a_roof_change_that_breaks_a_run_is_refused_whole(self):
        roof, gs = self.ring()
        before = [self.vol(g) for g in gs]
        with self.assertRaises(BadRequest) as ctx:
            self.run_("model.set_property", id=roof, key="roof", value="gable")                          # the gable ends lose their eaves
        self.assertIn("gutter", ctx.exception.message.lower())
        self.assertEqual(self.meta(roof)[f"{NS}:roof"], "hip")
        self.assertEqual([self.vol(g) for g in gs], before)
        self.assertEqual(len([i for i in E.element_ids(self.p) if E.category(self.p, i) == "downpipe"]), 4)

    def test_a_failed_add_makes_nothing(self):
        roof = self.roof("hip")
        count = len(E.element_ids(self.p))
        for bad in ({"diameter": 400}, {"width": 60, "diameter": 80}, {"gap": 900}, {"fall_to": "end"}, {"ext_start": 50}, {"gutter": "dome"}):
            with self.assertRaises(BadRequest):
                self.gutters(roof, **bad)
            self.assertEqual(len(E.element_ids(self.p)), count, bad)

    def test_a_corner_too_sharp_to_mitre_is_refused(self):
        roof = self.roof("flat", [[0, 0], [10000, 0], [200, 100], [0, 6000]])
        with self.assertRaises(BadRequest) as ctx:
            self.gutters(roof, edges=[0, 1])
        self.assertIn("too sharp", ctx.exception.message)


class Preview(Case):
    def test_the_preview_is_what_is_built(self):
        roof = self.roof("hip")
        params = {"edges": [0, 1, 2], "gutter": "box", "gap": 20, "ext_start": 150}
        pv = self.p.preview_gutters({"roof": roof, **params})
        self.assertEqual((pv["problems"], len(pv["runs"]), pv["runs"][0]["edges"], pv["runs"][0]["closed"]), ([], 1, [0, 1, 2], False))
        self.assertEqual(len(E.element_ids(self.p)), 1)                                                 # nothing was made
        made = self.gutters(roof, **params)["gutters"]
        plan = {i["id"]: i["polygon"] for i in E.plan_items(self.p, self.roof_level, 1000.0) if i["category"] == "gutter"}
        for g, seg in zip(made, pv["runs"][0]["segments"]):
            for a, b in zip(plan[g], seg["polygon"]):
                self.assertAlmostEqual(a[0], b[0], places=6)
                self.assertAlmostEqual(a[1], b[1], places=6)
        self.assertEqual([s["start"] for s in pv["runs"][0]["segments"]], ["cap", "mitre", "mitre"])

    def test_a_request_that_cannot_be_made_is_reported_as_a_problem_not_an_error(self):
        roof = self.roof("gable")
        pv = self.p.preview_gutters({"roof": roof, "edges": [1]})
        self.assertEqual(pv["runs"], [])
        self.assertIn("not an eave", pv["problems"][0])


class Drainage(Case):
    def test_each_corner_drains_the_half_pieces_either_side_of_it_and_the_flows_add_up(self):
        roof, gs = self.ring()
        d = self.p.drainage(roof)["roofs"][0]
        run = d["runs"][0]
        self.assertEqual((run["closed"], len(run["lows"]), run["problems"], run["gutters"]), (True, 4, [], gs))
        self.assertAlmostEqual(sum(l["flow_l_s"] for l in run["lows"]), 60.0 * 0.03, places=9)
        self.assertAlmostEqual(sum(l["catchment_m2"] for l in run["lows"]), 60.0, places=9)
        self.assertTrue(all(l["served"] and len(l["downpipes"]) == 1 for l in run["lows"]))
        # the corner at the start of eave 1 takes half of eave 1 (its density: 21/10 m2/m) and half of eave 4 (9/6 m2/m)
        low0 = next(l for l in run["lows"] if l["at_m"] == 0.0)
        self.assertAlmostEqual(low0["catchment_m2"], 21 / 10 * 5 + 9 / 6 * 3, places=9)
        pipe = low0["downpipes"][0]
        self.assertAlmostEqual(GU.pipe_flow(self.p, pipe), low0["flow_l_s"], places=9)

    def test_rain_is_traced_down_the_run_to_the_nearest_low_point_and_out_of_its_downpipe(self):
        roof, gs = self.ring()
        t = self.p.trace_drainage(gs[0], 2.0)
        self.assertEqual((t["distance_m"], t["reaches_downpipe"], len(t["downpipes"])), (2.0, True, 1))
        self.assertEqual([(s["gutter"], s["from_m"], s["to_m"]) for s in t["path"]], [(gs[0], 2.0, 0.0)])
        t = self.p.trace_drainage(gs[0], 8.0)                                                           # nearer eave 1's far end (10 m): 2 m away
        self.assertEqual((t["distance_m"], t["path"][0]["to_m"]), (2.0, 10.0))
        t = self.p.trace_drainage(gs[1], 3.0)                                                           # 3 m along eave 2: the corner at its start is 3 m away
        self.assertEqual((t["distance_m"], t["low"]["gutter"]), (3.0, gs[0]))
        with self.assertRaises(BadRequest):
            self.p.trace_drainage(gs[0], 11.0)

    def test_a_chain_falling_to_its_end_carries_everything_through_one_downpipe(self):
        roof = self.roof("hip")
        gs = self.gutters(roof, edges=[0, 1, 2])["gutters"]
        t = self.p.trace_drainage(gs[0], 0.0)
        self.assertEqual(([s["gutter"] for s in t["path"]], t["distance_m"], t["low"]["gutter"]), (gs, 26.0, gs[2]))
        self.assertAlmostEqual(t["low"]["flow_l_s"], 51.0 * 0.03, places=9)
        self.assertAlmostEqual(t["downpipes"][0]["flow_l_s"], 51.0 * 0.03, places=9)

    def test_a_low_point_without_a_downpipe_is_reported_and_a_downpipe_away_from_one_takes_nothing(self):
        roof, gs = self.ring()
        pipes = [i for i in E.element_ids(self.p) if E.category(self.p, i) == "downpipe"]
        self.run_("model.delete", id=pipes[0])
        issues = E.check(self.p)
        self.assertEqual([i["severity"] for i in issues], ["warning"])
        self.assertIn("low point", issues[0]["message"])
        self.assertIn("m² of roof drains there", issues[0]["message"])
        stray = self.run_("model.add_downpipe", gutter=gs[0], offset=5.0)["id"]                            # mid-piece: the high point, no water reaches it
        self.assertEqual(GU.pipe_flow(self.p, stray), 0.0)
        self.assertEqual(len(E.check(self.p)), 1)

    def test_it_survives_save_and_reopen(self):
        roof, gs = self.ring()
        vols = [self.vol(g) for g in gs]
        with tempfile.TemporaryDirectory() as tmp:
            self.p.save(Path(tmp) / "r.spadra")
            q = Project.open(Path(tmp) / "r.spadra")
            self.assertEqual(q.check()["issues"], [])
            self.assertEqual([q.model.volume(g, unit="m") for g in gs], vols)
            self.assertEqual(GU.frame(q, gs[0])["ids"], gs)
            self.assertEqual(len(q.drainage(roof)["roofs"][0]["runs"][0]["lows"]), 4)


# ----------------------------------------------------------------------------------------------------
# downpipe assembly
# Downpipes as parametric assemblies (issue sheet 11-11-2026, item 1): centred on the gutter, a real outlet hole cut through the gutter's sheet,
# components (sections, offset bends, elbows, a shoe, a Y-branch, a hopper head) that can be added, removed, replaced, moved and edited one by one,
# connectors made wherever two sections meet, and classification inherited from the downpipe or the gutter.
RECT_downpipeassembly = [[0, 0], [10000, 0], [10000, 6000], [0, 6000]]


def ray_hits(tris, x, y):
    """How many triangles a vertical line through (x, y) passes through."""
    n = 0
    for a, b, c in tris:
        d = (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
        if abs(d) < 1e-15:
            continue
        l1 = ((b[0] - x) * (c[1] - y) - (b[1] - y) * (c[0] - x)) / d
        l2 = ((c[0] - x) * (a[1] - y) - (c[1] - y) * (a[0] - x)) / d
        if l1 >= 0 and l2 >= 0 and l1 + l2 <= 1:
            n += 1
    return n


class CaseDownpipeAssembly(unittest.TestCase):
    def setUp(self) -> None:
        self.p = Project.create("Downpipes")
        self.l1, self.l2, self.roof_level = (l["id"] for l in self.p.manifest["levels"])

    def run_(self, op, **params):
        return self.p.execute(op, params)["result"]

    def roof(self, kind="gable", points=RECT_downpipeassembly):
        return self.run_("model.add_roof", points=points, level=self.roof_level, roof=kind, pitch=30, thickness=200)["id"]

    def gutter(self, roof=None, **extra):
        roof = roof or self.roof()
        return self.run_("model.add_gutters", roof=roof, edges=[0], downpipe=False, **extra)["gutters"][0]

    def pipe(self, gutter, **extra):
        return self.run_("model.add_downpipe", gutter=gutter, **{"offset": 5.0, **extra})["id"]

    def meta(self, oid):
        return E.meta_of(self.p, oid)

    def vol(self, oid):
        return self.p.model.volume(oid, unit="m")

    def edit(self, pipe, action, **kw):
        return self.run_("model.edit_downpipe", id=pipe, action=action, **kw)

    def comps(self, pipe):
        return GU.components_of(self.meta(pipe))


class Outlet(CaseDownpipeAssembly):
    def test_the_downpipe_is_centred_on_the_gutter_for_every_type_and_turn(self):
        for kind in ("half_round", "ogee", "box", "fascia"):
            for turn in (0, 37):
                with self.subTest(kind=kind, turn=turn):
                    a = math.radians(turn)
                    pts = [[5000 + math.cos(a) * (x - 5000) - math.sin(a) * (y - 3000), 3000 + math.sin(a) * (x - 5000) + math.cos(a) * (y - 3000)] for x, y in RECT_downpipeassembly]
                    g = self.gutter(self.roof(points=pts), gutter=kind)
                    d = self.pipe(g, diameter=60)
                    f = GU.frame(self.p, g)
                    pf = GU.pipe_frame(self.p, d)
                    centre = (f["a"][0] + f["u"][0] * 5.0 + f["n"][0] * (f["gap"] + f["width"] / 2), f["a"][1] + f["u"][1] * 5.0 + f["n"][1] * (f["gap"] + f["width"] / 2))
                    self.assertAlmostEqual(pf["at"][0], centre[0], places=9)
                    self.assertAlmostEqual(pf["at"][1], centre[1], places=9)
                    vs = [v for t in _world_triangles(self.p, d) for v in t]
                    cx, cy = sum(v[0] for v in vs) / len(vs), sum(v[1] for v in vs) / len(vs)
                    self.assertAlmostEqual(cx, centre[0], places=6)                         # the tube itself is centred, not only its parameter
                    self.assertAlmostEqual(cy, centre[1], places=6)

    def test_the_outlet_is_a_real_hole_through_the_sheet_and_the_solid_stays_closed(self):
        g = self.gutter(gutter="box")
        before = self.vol(g)
        d = self.pipe(g, diameter=80)
        th = float(self.meta(g)[f"{NS}:thickness"])
        bore = 0.04 - 0.002
        polygon = 0.5 * GU.CIRCLE * math.sin(2 * math.pi / GU.CIRCLE) * bore ** 2
        self.assertAlmostEqual(before - self.vol(g), polygon * th, places=10)                 # a box gutter's bottom is a flat sheet: exactly area × thickness
        scene = {o["id"]: o for o in self.p.scene_data()["objects"]}
        self.assertTrue(G.is_closed((scene[g]["vertices"], scene[g]["faces"])))
        tris = _world_triangles(self.p, g)
        x, y = GU.pipe_frame(self.p, d)["at"]
        self.assertEqual(ray_hits(tris, x, y), 0)                                              # looking straight down the outlet, nothing of the gutter
        f = GU.frame(self.p, g)
        ox, oy = x + f["u"][0] * (bore + 0.003), y + f["u"][1] * (bore + 0.003)
        self.assertEqual(ray_hits(tris, ox, oy), 2)                                            # just past the rim: the sheet, top and bottom

    def test_the_hole_follows_the_downpipe_and_closes_when_it_is_deleted(self):
        g = self.gutter()
        whole = self.vol(g)
        d = self.pipe(g)
        cut = self.vol(g)
        self.assertLess(cut, whole)
        self.run_("model.move", id=d, dx=1.0, dy=0.0)
        tris = _world_triangles(self.p, g)
        x, y = GU.pipe_frame(self.p, d)["at"]
        self.assertEqual(ray_hits(tris, x, y), 0)
        self.assertEqual(ray_hits(tris, x - 1.0, y), 2)                                        # where it was, the sheet is whole again
        self.assertAlmostEqual(self.vol(g), cut, places=10)
        self.run_("model.delete", id=d)
        self.assertAlmostEqual(self.vol(g), whole, places=10)
        self.p.undo()
        self.assertAlmostEqual(self.vol(g), cut, places=10)

    def test_the_pipe_meets_the_gutter_underside_round_its_whole_rim(self):
        for kind in ("half_round", "ogee"):
            with self.subTest(kind=kind):
                g = self.gutter(gutter=kind)
                d = self.pipe(g, diameter=80)
                f = GU.frame(self.p, g)
                top = GU.pipe_frame(self.p, d)["top"]
                rim = [v for t in _world_triangles(self.p, d) for v in t if v[2] > top - 1e-9]
                self.assertTrue(rim)
                for x, y, z in rim:
                    self.assertAlmostEqual(z, GU.underside(f, x, y), places=7)

    def test_an_outlet_too_wide_for_the_bottom_is_refused(self):
        g = self.gutter(thickness=2)
        with self.assertRaises(BadRequest):
            self.pipe(g, diameter=125)                                                          # its 121 mm bore would reach the gutter's sides
        self.assertEqual(GU.downpipes_of(self.p, g), [])


class Components(CaseDownpipeAssembly):
    def setUp(self) -> None:
        super().setUp()
        self.g = self.gutter()
        self.d = self.pipe(self.g, diameter=80, bottom=0.3)

    def end(self):
        return GU.assembly(self.p, self.d)["end"]

    def test_a_new_downpipe_is_one_free_section_down_to_its_discharge(self):
        self.assertEqual([c["kind"] for c in self.comps(self.d)], ["pipe"])
        self.assertAlmostEqual(self.end()[2], 0.3, places=9)
        self.assertAlmostEqual(self.p.model.world_bounds(self.d)[0][2], 0.3, places=9)

    def test_an_offset_bend_moves_the_pipe_by_its_offset_and_the_free_section_still_reaches_the_discharge(self):
        pf = GU.pipe_frame(self.p, self.d)
        f = pf["g"]
        for angle in (72, 45, 40):
            with self.subTest(angle=angle):
                comps = self.comps(self.d)
                for c in comps:
                    if c["kind"] == "offset_bend":
                        self.edit(self.d, "remove", component=c["id"])
                made = self.edit(self.d, "add", kind="offset_bend", index=0)["created"]
                self.edit(self.d, "set", component=made, field="angle", value=angle)
                self.edit(self.d, "set", component=made, field="offset", value=300)
                x, y, z = self.end()
                self.assertAlmostEqual(z, 0.3, places=9)
                moved = ((x - pf["at"][0]) * -f["n"][0] + (y - pf["at"][1]) * -f["n"][1])
                self.assertAlmostEqual(moved, 0.3, places=9)                                   # 300 mm towards the building
                self.assertAlmostEqual((x - pf["at"][0]) * f["u"][0] + (y - pf["at"][1]) * f["u"][1], 0.0, places=9)

    def test_angles_outside_5_to_90_degrees_and_a_bend_that_cannot_make_its_offset_are_refused(self):
        made = self.edit(self.d, "add", kind="elbow", index=0)["created"]
        for bad in (95, 2):
            with self.assertRaises(BadRequest):
                self.edit(self.d, "set", component=made, field="angle", value=bad)
        self.edit(self.d, "replace", component=made, kind="offset_bend")
        with self.assertRaises(BadRequest):
            self.edit(self.d, "set", component=made, field="offset", value=5)                  # two 45° bends of 80 mm radius need more than 5 mm
        self.assertEqual(self.comps(self.d)[0]["kind"], "offset_bend")

    def test_sections_meet_with_one_connector_each_and_none_is_made_twice(self):
        first = self.comps(self.d)[0]["id"]
        self.edit(self.d, "split", component=first, value=1500)
        self.assertEqual(len(GU.assembly(self.p, self.d)["connectors"]), 1)
        second = self.comps(self.d)[1]["id"]
        self.edit(self.d, "split", component=second, value=1000)
        a = GU.assembly(self.p, self.d)
        self.assertEqual(len(a["connectors"]), 2)
        self.assertEqual(len({tuple(k["between"]) for k in a["connectors"]}), 2)
        self.assertAlmostEqual(a["end"][2], 0.3, places=9)
        lengths = [p["length"] for p in a["parts"]]
        self.assertAlmostEqual(lengths[0], 1.5, places=9)
        runs = self.meta(self.d)[f"{NS}:component_faces"]
        self.assertEqual([r["id"] for r in runs], [c["id"] for c in self.comps(self.d)] + ["k1", "k2"])
        self.assertEqual(sum(r["count"] for r in runs), len(self.p.model.get(self.d)["geometry"]["faces"]))

    def test_a_section_of_another_diameter_is_refused_not_joined(self):
        first = self.comps(self.d)[0]["id"]
        with self.assertRaises(BadRequest):
            self.edit(self.d, "set", component=first, field="diameter", value=100)
        self.assertNotIn("diameter", self.comps(self.d)[0])

    def test_a_shoe_closes_the_bottom_and_a_hopper_head_the_top(self):
        self.edit(self.d, "add", kind="shoe")
        self.assertEqual(self.comps(self.d)[-1]["kind"], "shoe")
        with self.assertRaises(BadRequest):
            self.edit(self.d, "add", kind="shoe")
        shoe = self.comps(self.d)[-1]["id"]
        with self.assertRaises(BadRequest):
            self.edit(self.d, "move", component=shoe, index=0)
        x, y, z = self.end()
        self.assertAlmostEqual(z, 0.3, places=9)                                               # the free section still brings the outlet to the discharge height
        self.edit(self.d, "add", kind="hopper")
        self.assertEqual(self.comps(self.d)[0]["kind"], "hopper")
        g_tris = _world_triangles(self.p, self.g)
        x0, y0 = GU.pipe_frame(self.p, self.d)["at"]
        self.assertEqual(ray_hits(g_tris, x0, y0), 0)                                          # the gutter is still open over the hopper's outlet
        self.assertGreater(self.vol(self.d), 0)

    def test_a_y_branch_takes_a_branch_no_wider_than_the_pipe(self):
        made = self.edit(self.d, "add", kind="y_branch", index=0)["created"]
        before = self.vol(self.d)
        self.edit(self.d, "set", component=made, field="branch_length", value=400)
        self.assertGreater(self.vol(self.d), before)
        with self.assertRaises(BadRequest):
            self.edit(self.d, "set", component=made, field="branch_diameter", value=120)
        scene = {o["id"]: o for o in self.p.scene_data()["objects"]}
        self.assertGreater(len(scene[self.d]["faces"]), 0)

    def test_every_component_edit_is_one_undo_step_and_survives_save_and_reopen(self):
        made = self.edit(self.d, "add", kind="offset_bend", index=0)["created"]
        self.edit(self.d, "set", component=made, field="offset", value=250)
        self.edit(self.d, "add", kind="shoe")
        vol = self.vol(self.d)
        comps = self.comps(self.d)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "pipes.spadra"
            self.p.save(path)
            again = Project.open(path)
            self.assertEqual(GU.components_of(E.meta_of(again, self.d)), comps)
            self.assertAlmostEqual(again.model.volume(self.d, unit="m"), vol, places=9)
            E.regenerate(again, self.d)                                                         # regenerated from its parameters: the same solid
            self.assertAlmostEqual(again.model.volume(self.d, unit="m"), vol, places=9)
        self.p.undo()
        self.assertEqual([c["kind"] for c in self.comps(self.d)], ["offset_bend", "pipe"])
        self.p.undo()
        self.assertAlmostEqual(self.comps(self.d)[0]["offset"], 0.3, places=9)

    def test_a_component_is_edited_from_its_own_properties_panel(self):
        made = self.edit(self.d, "add", kind="elbow", index=0)["created"]
        props = self.p.properties({"model": self.d, "part": f"comp:{made}"})
        keys = {r.get("key") for r in props["top"]}
        self.assertEqual(keys, {f"comp:{made}:angle", f"comp:{made}:direction"})
        self.assertIn("Elbow", props["title"])
        self.run_("model.set_property", id=self.d, key=f"comp:{made}:angle", value="72")
        self.assertEqual(self.comps(self.d)[0]["angle"], 72.0)
        whole = E.properties(self.p, self.d)
        links = [r for g in whole["groups"] if g["title"].startswith("Components") for r in g["rows"] if r["type"] == "link"]
        self.assertEqual([r["target"]["select"]["part"] for r in links], [f"comp:{c['id']}" for c in self.comps(self.d)])


class Classification(CaseDownpipeAssembly):
    def test_components_inherit_the_downpipes_or_the_gutters_code_and_keep_their_own_ifc_entity(self):
        g = self.gutter()
        d = self.pipe(g)
        bend = self.edit(d, "add", kind="offset_bend", index=0)["created"]
        c = next(x for x in GU.components_of(self.meta(d)) if x["id"] == bend)
        self.assertEqual(GU.component_classification(self.p, d, c)["sfb"], "")
        self.run_("model.set_property", id=g, key="sfb", value="(27.16)")
        cls = GU.component_classification(self.p, d, c)
        self.assertEqual((cls["sfb"], cls["sfb_from"]), ("(27.16)", "the gutter"))
        self.assertEqual((cls["ifc_entity"], cls["ifc_predefined_type"]), ("IfcPipeFitting", "BEND"))
        self.run_("model.set_property", id=d, key="sfb", value="(52.12)")
        self.assertEqual(GU.component_classification(self.p, d, c)["sfb_from"], "the downpipe")
        self.run_("model.set_property", id=d, key=f"comp:{bend}:sfb", value="(52.11)")
        c = next(x for x in GU.components_of(self.meta(d)) if x["id"] == bend)
        cls = GU.component_classification(self.p, d, c)
        self.assertEqual((cls["sfb"], cls["sfb_from"]), ("(52.11)", "this component"))
        with self.assertRaises(BadRequest):
            self.run_("model.set_property", id=d, key=f"comp:{bend}:sfb", value="(99.99)")      # not in NL-SfB table 1
        pipe_part = next(x for x in GU.components_of(self.meta(d)) if x["kind"] == "pipe")
        self.assertEqual(GU.component_classification(self.p, d, pipe_part)["ifc_predefined_type"], "RIGIDSEGMENT")
        self.assertEqual(GU.component_classification(self.p, d, pipe_part)["sfb"], "(52.12)")   # still inherited after the regenerations


# ----------------------------------------------------------------------------------------------------
# ground drainage
# Ground rainwater drainage (issue sheet 11-11-2026, item 1): three parametric drains - a point drain (yard gully), a linear channel drain and a
# downpipe ground inlet - each cutting its opening in the floor it stands in (and in no other floor), layer by layer in a multilayer floor, and
# following every edit of itself, its floor or its downpipe.
SLAB = [[0, 0], [8000, 0], [8000, 6000], [0, 6000]]


class CaseGroundDrainage(unittest.TestCase):
    def setUp(self) -> None:
        self.p = Project.create("Drains")
        self.l1, self.l2, self.roof_level = (l["id"] for l in self.p.manifest["levels"])
        self.floor = self.run_("model.add_floor", points=SLAB, level=self.l1, thickness=200)["id"]

    def run_(self, op, **params):
        return self.p.execute(op, params)["result"]

    def vol(self, oid):
        return self.p.model.volume(oid, unit="m")

    def holes(self, fid):
        return E.meta_of(self.p, fid).get(f"{NS}:cut") or []

    def drain(self, **kw):
        return self.run_("model.add_drain", **{"level": self.l1, **kw})["id"]


class ThreeTypes(CaseGroundDrainage):
    def test_each_type_stands_in_its_floor_cuts_its_footprint_and_is_a_closed_solid(self):
        whole = self.vol(self.floor)
        cases = {"gully": {"point": [2000, 2000]}, "channel": {"start": [3000, 1000], "end": [6000, 1000]}, "inlet": {"point": [6000, 4000]}}
        removed = 0.0
        for kind, where in cases.items():
            with self.subTest(kind=kind):
                d = self.drain(kind=kind, **where)
                f = GU.drain_frame(self.p, d)
                self.assertEqual(f["host"], self.floor)
                self.assertAlmostEqual(f["top"], 0.0, places=9)                                  # flush with the floor's top
                removed += abs(G.signed_area(f["footprint"])) * 0.2
                self.assertAlmostEqual(whole - self.vol(self.floor), removed, places=9)          # the opening is exactly the body's footprint
                scene = {o["id"]: o for o in self.p.scene_data()["objects"]}
                self.assertTrue(G.is_closed((scene[d]["vertices"], scene[d]["faces"])))
                self.assertGreater(self.vol(d), 0)
        self.assertEqual(len(self.holes(self.floor)), 3)

    def test_the_cut_follows_the_drain_and_goes_when_the_drain_goes(self):
        whole = self.vol(self.floor)
        d = self.drain(kind="gully", point=[2000, 2000])
        cut = self.vol(self.floor)
        self.run_("model.move", id=d, dx=1.0, dy=0.5)
        self.assertAlmostEqual(self.vol(self.floor), cut, places=9)
        hole = self.holes(self.floor)[0]
        self.assertAlmostEqual(sum(q[0] for q in hole) / len(hole), 3.0, places=6)
        self.run_("model.set_property", id=d, key="width", value=400)
        self.assertAlmostEqual(whole - self.vol(self.floor), 0.4 * 0.4 * 0.2, places=9)
        self.run_("model.delete", id=d)
        self.assertAlmostEqual(self.vol(self.floor), whole, places=9)
        self.p.undo()
        self.assertAlmostEqual(whole - self.vol(self.floor), 0.4 * 0.4 * 0.2, places=9)

    def test_an_unrelated_floor_is_never_cut(self):
        other = self.run_("model.add_floor", points=SLAB, level=self.l2, thickness=200)["id"]
        before = self.vol(other)
        self.drain(kind="gully", point=[2000, 2000])
        self.assertAlmostEqual(self.vol(other), before, places=9)
        outside = self.drain(kind="gully", point=[20000, 20000])                                # beside the floor: it stands on its level and cuts nothing
        self.assertIsNone(GU.drain_frame(self.p, outside)["host"])

    def test_a_drain_follows_its_floor_top_and_the_floor_keeps_its_layers(self):
        d = self.drain(kind="channel", start=[1000, 1000], end=[4000, 1000])
        self.run_("model.set_property", id=self.floor, key="offset", value=200)
        f = GU.drain_frame(self.p, d)
        self.assertAlmostEqual(f["top"], 0.2, places=9)
        self.assertAlmostEqual(self.p.model.world_bounds(d)[1][2], 0.2, places=9)
        self.assertEqual(len(self.holes(self.floor)), 1)

    def test_a_multilayer_floor_is_cut_through_the_layers_the_body_passes_and_a_shallow_body_is_flagged(self):
        self.run_("model.add_layer", id=self.floor, material="Concrete", thickness=300)
        d = self.drain(kind="gully", point=[2000, 2000], depth=300)                              # deeper than the top layer, shallower than the floor
        cuts = E.meta_of(self.p, self.floor).get(f"{NS}:cut_layers")
        self.assertEqual([bool(h) for h, _ in cuts], [True, False])                              # the top 200 mm cut, the 300 mm layer below not
        found = [i for i in E.check(self.p) if i["ref"] == d]
        self.assertTrue(any("shallower" in i["message"] for i in found))

    def test_a_ground_inlet_stands_under_its_downpipe_and_the_downpipe_ends_in_its_socket(self):
        roof = self.run_("model.add_roof", points=[[0, 1000], [8000, 1000], [8000, 6000], [0, 6000]], level=self.roof_level, roof="gable", pitch=30, thickness=200)["id"]
        g = self.run_("model.add_gutters", roof=roof, edges=[0], downpipe=False)["gutters"][0]
        pipe = self.run_("model.add_downpipe", gutter=g, offset=4.0)["id"]
        inlet = self.drain(kind="inlet", downpipe=pipe)
        f = GU.drain_frame(self.p, inlet)
        end = GU.assembly(self.p, pipe)["end"]
        self.assertAlmostEqual(math.dist(f["centre"], end[:2]), 0.0, places=9)
        self.assertAlmostEqual(end[2], f["top"] - f["p"]["socket"], places=9)
        self.run_("model.move", id=pipe, dx=1.0, dy=0.0)                                        # the downpipe slides: the inlet and the floor's cut follow
        f = GU.drain_frame(self.p, inlet)
        self.assertAlmostEqual(math.dist(f["centre"], GU.assembly(self.p, pipe)["end"][:2]), 0.0, places=9)
        hole = self.holes(self.floor)[0]
        self.assertAlmostEqual(sum(q[0] for q in hole) / len(hole), f["centre"][0], places=6)
        made = self.run_("model.edit_downpipe", id=pipe, action="add", kind="offset_bend", index=0)["created"]
        self.run_("model.set_property", id=pipe, key=f"comp:{made}:offset", value=200)
        self.assertAlmostEqual(math.dist(GU.drain_frame(self.p, inlet)["centre"], GU.assembly(self.p, pipe)["end"][:2]), 0.0, places=9)
        with self.assertRaises(BadRequest):
            self.run_("model.move", id=inlet, dx=1.0, dy=0.0)

    def test_drains_survive_save_and_reopen(self):
        d = self.drain(kind="channel", start=[1000, 1000], end=[4000, 1000], outlet_at="middle")
        vol, fvol = self.vol(d), self.vol(self.floor)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "drains.spadra"
            self.p.save(path)
            again = Project.open(path)
            self.assertAlmostEqual(again.model.volume(d, unit="m"), vol, places=9)
            self.assertAlmostEqual(again.model.volume(self.floor, unit="m"), fvol, places=9)
            self.assertEqual(E.meta_of(again, d)[f"{NS}:outlet_at"], "middle")

    def test_properties_and_plan(self):
        d = self.drain(kind="gully", point=[2000, 2000])
        props = E.properties(self.p, d)
        keys = {r.get("key") for r in props["top"]} | {r.get("key") for g in props["groups"] for r in g["rows"]}
        self.assertTrue({"width", "depth", "cover", "outlet_diameter", "outlet_direction", "offset"} <= keys)
        items = [i for i in E.plan_items(self.p, self.l1, 1000.0) if i["id"] == d]
        self.assertEqual(len(items), 1)
        self.assertEqual(len(items[0]["polygon"]), 4)
        with self.assertRaises(BadRequest):
            self.run_("model.set_property", id=d, key="width", value=50)


if __name__ == "__main__":
    unittest.main()
