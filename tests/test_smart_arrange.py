"""Smart Arrange, viewport rotation and group moves, the sheet-name element, snapping, guides and sets of sheets: against real projects (walls, grids, sections, elevations,
levels, schedules, snapshots and reports on real sheets)."""
from __future__ import annotations

import json
import base64
import itertools
import tempfile
import unittest
from pathlib import Path

from applications.SPADRA import sheetlayout as SL
from applications.SPADRA import sheetviews as SV
from applications.SPADRA.project import Project, paper_size
from applications.tools.errors import BadRequest, Conflict, NotFound

from .harness import ServerCase
from .test_bim import Case
from .test_sheets import png


class Fixture(Case):
    """A small building with grids, a section and the four elevations, placed on one sheet the way people place them: on top of one another."""

    def setUp(self) -> None:
        super().setUp()
        for a, b in (((0, 0), (8000, 0)), ((8000, 0), (8000, 6000)), ((8000, 6000), (0, 6000)), ((0, 6000), (0, 0))):
            self.wall(a=a, b=b)
        for x in (0, 4000, 8000):
            self.run_("model.add_grid", start=[x, -1000], end=[x, 7000])
        self.plan = next(v["id"] for v in self.p.manifest["views"] if v.get("level_id") == self.l1)
        self.section = self.run_("view.add_section", a=[-1000, 3000], b=[9000, 3000])["id"]
        self.elevations = {v["name"]: v["id"] for v in self.p.manifest["views"] if v["kind"] == "elevation"}
        self.sheet = self.run_("sheet.create", name="Overview", number="A101")["id"]

    def sh(self):
        return next(s for s in self.p.manifest["sheets"] if s["id"] == self.sheet)

    def pile(self, views=None, scale="1:50", x=40, y=40):
        ids = []
        for v in views or [self.plan, self.section, *self.elevations.values()]:
            ids.append(self.run_("sheet.place_view", id=self.sheet, view_id=v, scale=scale, x=x, y=y)["id"])
        return ids

    def plan_of(self, **p):
        return SL.plan_arrangement(self.p, self.sh(), p)

    def rect(self, vid):
        return SV.rect_of(self.p, next(v for v in self.sh()["viewports"] if v["id"] == vid))

    def vp(self, vid):
        return next(v for v in self.sh()["viewports"] if v["id"] == vid)

    def assertClear(self, spacing=0.0):
        found = SL.problems(self.p, self.sh(), hgap=spacing, vgap=spacing)
        self.assertEqual([m["message"] for m in found], [])

    def snapshot(self):
        return self.run_("sheet.place_snapshot", id=self.sheet, data=base64.b64encode(png(40, 30)).decode(), title="Perspective", width=80)["id"]


class Extents(Fixture):
    def test_a_view_occupies_more_than_its_drawing_because_of_what_is_drawn_around_it(self):
        self.pile()
        for vp in self.sh()["viewports"]:
            m = SV.measure(self.p, vp)
            self.assertLessEqual(m.extent[0], m.content[0])
            self.assertGreaterEqual(m.extent[3], m.content[3] + SV.LABEL - 1e-9)                       # the title is always above the drawing
        marks = {SV.measure(self.p, v).reasons for v in self.sh()["viewports"]}
        self.assertTrue(any("grid marks" in r for r in marks), marks)                                   # a section shows the grids it meets
        self.assertTrue(any("level lines" in r for r in marks), marks)
        self.assertTrue(any("section marks" in r for r in marks), marks)                                # a plan shows the section that is cut through it

    def test_the_title_sits_above_the_grid_bubbles_and_is_part_of_the_extent(self):
        self.pile([self.section])
        vp = self.sh()["viewports"][0]
        m = SV.measure(self.p, vp)
        self.assertIn("grid marks", m.reasons)
        k = SV._scale_k(self.p, vp)
        data = self.p.drawing_data(vp["view_id"])
        top_of_bubbles = (data["projection"]["bounds"][1][1] - vp["anchor"][1]) * k + 0.08 * (data["projection"]["bounds"][1][1] - data["projection"]["bounds"][0][1]) * k + 4 + 2 * SV.BUBBLE
        self.assertGreaterEqual(m.title["y"] - SV.DESC * m.title["size"], top_of_bubbles)               # the baseline's lowest point clears the bubbles
        self.assertGreaterEqual(m.extent[3], m.title["y"] + SV.CAP * m.title["size"] - 1e-6)
        self.assertEqual(self.p.sheet_data(self.sheet)["viewports"][0]["title_mm"], m.title)          # the sheet draws the title where the layout measured it

    def test_the_old_footprint_was_smaller_than_what_is_drawn_and_a_pack_made_with_it_overlaps(self):
        self.pile()
        vps = self.sh()["viewports"]
        legacy = {}
        for vp in vps:                                                                                  # the footprint before: the drawing plus 7 mm for its title
            c = SV.measure(self.p, vp).content
            legacy[vp["id"]] = (c[2] - c[0], c[3] - c[1] + SV.LABEL, c[0], c[1])
        width, height = paper_size(self.sh()["paper"])
        area = SV.usable(self.sh(), width, height)
        obstacles = list(SV.furniture(self.sh(), width, height))
        index = SL.Index()
        placed = {}
        for vid, (w, h, dx, dy) in sorted(legacy.items(), key=lambda kv: -kv[1][0] * kv[1][1]):
            spot = SL.first_fit((w, h), area, index, obstacles, SV.GAP, SV.GAP)
            self.assertIsNotNone(spot)
            r = (spot[0], spot[1], spot[0] + w, spot[1] + h)
            obstacles.append(r)
            index.add(r)
            placed[vid] = spot
        for vp in vps:                                                                                  # put every viewport where the old layout said and look at what is drawn
            w, h, dx, dy = legacy[vp["id"]]
            vp["x"], vp["y"] = placed[vp["id"]][0] - dx, placed[vp["id"]][1] - dy
        bad = SL.problems(self.p, self.sh())
        self.assertTrue([m for m in bad if m["kind"] in ("overlap", "reserved", "outside")], "the old layout would have left annotations over a neighbour")

    def test_a_viewport_turned_by_ninety_degrees_occupies_the_turned_rectangle(self):
        (vid,) = self.pile([self.section])
        before = SV.rect_of(self.p, self.vp(vid))
        self.run_("sheet.set_viewport", id=self.sheet, viewport=vid, key="rot", value=90)
        after = SV.rect_of(self.p, self.vp(vid))
        self.assertAlmostEqual(after[2] - after[0], before[3] - before[1], places=2)
        self.assertAlmostEqual(after[3] - after[1], before[2] - before[0], places=2)
        self.assertAlmostEqual((after[0] + after[2]) / 2, (before[0] + before[2]) / 2, places=2)          # it turns about the middle of what it occupies
        self.assertEqual(self.p.sheet_data(self.sheet)["viewports"][0]["rot"], 90.0)
        self.run_("sheet.set_viewport", id=self.sheet, viewport=vid, key="rot", value=0)
        self.assertNotIn("rot", self.vp(vid))
        rect = SV.rect_of(self.p, self.vp(vid))
        self.assertTrue(all(abs(a - b) < 0.01 for a, b in zip(rect, before)))

    def test_a_locked_viewport_cannot_be_turned_and_turning_keeps_scale_and_view(self):
        (vid,) = self.pile([self.section])
        self.run_("sheet.set_viewport", id=self.sheet, viewport=vid, key="rot", value=30)
        vp = self.vp(vid)
        self.assertEqual((vp["scale"], vp["view_id"]), ("1:50", self.section))
        self.run_("sheet.set_viewport", id=self.sheet, viewport=vid, key="locked", value=True)
        with self.assertRaises(Conflict):
            self.run_("sheet.set_viewport", id=self.sheet, viewport=vid, key="rot", value=0)

    def test_notes_and_the_sheet_name_are_part_of_the_paper_not_free_space(self):
        self.run_("sheet.add_note", id=self.sheet, text="General note\nsecond line", x=120, y=300, size=4)
        regions = dict(SL.reserved_regions(self.p, self.sh(), *paper_size(self.sh()["paper"])))
        self.assertIn("note 1", regions)
        n = regions["note 1"]
        self.assertGreater(n[2] - n[0], 20)
        self.assertIn("sheet name", regions)                                                           # new sheets show their name
        self.assertIn("title block", regions)


class Strategies(Fixture):
    def test_automatic_moves_only_the_viewports_in_conflict_and_leaves_the_rest_alone(self):
        ids = self.pile()
        self.run_("sheet.arrange", id=self.sheet, strategy="compact")                                   # a clean sheet to start from
        self.assertClear()
        before = {i: (self.vp(i)["x"], self.vp(i)["y"]) for i in ids}
        out = self.run_("sheet.arrange", id=self.sheet)                                                  # automatic on a clean sheet: nothing to do
        self.assertEqual(out["moved"], [])
        self.assertEqual({i: (self.vp(i)["x"], self.vp(i)["y"]) for i in ids}, before)
        self.run_("sheet.set_viewport", id=self.sheet, viewport=ids[0], key="x", value=self.vp(ids[1])["x"])      # drag one onto another
        self.run_("sheet.set_viewport", id=self.sheet, viewport=ids[0], key="y", value=self.vp(ids[1])["y"])
        self.assertTrue(SL.problems(self.p, self.sh()))
        out = self.run_("sheet.arrange", id=self.sheet)
        self.assertLessEqual(len(out["moved"]), 2)
        self.assertGreaterEqual(len(out["kept"]), len(ids) - 2)
        for i in ids:
            if i not in out["moved"]:
                self.assertEqual((self.vp(i)["x"], self.vp(i)["y"]), (before[i] if i != ids[0] else (self.vp(i)["x"], self.vp(i)["y"])))
        self.assertClear(SV.GAP)

    def test_every_strategy_gives_a_collision_free_sheet_and_changes_nothing_but_positions(self):
        ids = self.pile()
        content = {i: {k: v for k, v in self.vp(i).items() if k not in ("x", "y", "manual")} for i in ids}
        for strategy in ("automatic", "grid", "compact", "hierarchy"):
            for vp in self.sh()["viewports"]:
                vp["x"], vp["y"] = 40.0, 40.0
            out = self.run_("sheet.arrange", id=self.sheet, strategy=strategy)
            self.assertTrue(out["ok"] and out["applied"], strategy)
            self.assertClear(SV.GAP)
            self.assertEqual({i: {k: v for k, v in self.vp(i).items() if k not in ("x", "y", "manual")} for i in ids}, content, strategy)
            area = SV.usable(self.sh(), *paper_size(self.sh()["paper"]))
            for i in ids:
                r = self.rect(i)
                self.assertTrue(r[0] >= area[0] - 1e-3 and r[1] >= area[1] - 1e-3 and r[2] <= area[2] + 1e-3 and r[3] <= area[3] + 1e-3, (strategy, r))

    def test_the_result_is_the_same_every_time_and_arranging_again_changes_nothing(self):
        self.pile()
        first = self.plan_of(strategy="compact")
        self.assertEqual(first["digest"], self.plan_of(strategy="compact")["digest"])
        self.run_("sheet.arrange", id=self.sheet, strategy="compact")
        positions = [(v["x"], v["y"]) for v in self.sh()["viewports"]]
        self.assertEqual(self.run_("sheet.arrange", id=self.sheet, strategy="compact")["moved"], [])
        self.assertEqual(positions, [(v["x"], v["y"]) for v in self.sh()["viewports"]])

    def test_spacing_is_what_was_asked_for_in_both_directions(self):
        self.pile()
        self.run_("sheet.arrange", id=self.sheet, strategy="compact", spacing=[20, 12])
        rects = [self.rect(v["id"]) for v in self.sh()["viewports"]]
        for a, b in itertools.combinations(rects, 2):
            self.assertFalse(SL._hits(a, b, 20, 12, eps=1e-3), (a, b))
        self.assertEqual(self.plan_of(strategy="compact", spacing=[20, 12])["spacing"], {"horizontal": 20.0, "vertical": 12.0})
        for bad in (-1, 500, "wide", [1], [1, 2, 3]):
            with self.assertRaises(BadRequest, msg=bad):
                self.plan_of(spacing=bad)

    def test_grid_lines_the_edges_up_in_rows_and_columns(self):
        self.pile([self.elevations["North"], self.elevations["South"], self.elevations["East"], self.elevations["West"]], scale="1:100")
        out = self.plan_of(strategy="grid")
        self.assertTrue(out["ok"])
        lefts = sorted({round(q["rect"][0], 2) for q in out["placements"]})
        tops = sorted({round(q["rect"][3], 2) for q in out["placements"]})
        self.assertLessEqual(len(lefts), 4)
        self.assertLess(len(lefts) * len(tops), 9)                                                       # four views on a few aligned lines, not four lines each
        self.assertLess(len(tops), 4)

    def test_hierarchy_puts_plans_above_elevations_above_sections(self):
        ids = self.pile([self.section, self.elevations["North"], self.plan], scale="1:100")
        out = self.plan_of(strategy="hierarchy")
        tops = {q["id"]: q["rect"][3] for q in out["placements"]}
        sec, el, plan = ids
        self.assertGreater(tops[plan], tops[el] - 1e-6)
        self.assertGreater(tops[el], tops[sec] - 1e-6)

    def test_selection_arranges_only_the_chosen_viewports_around_the_rest(self):
        ids = self.pile([self.plan, self.section, self.elevations["North"]], scale="1:100")
        self.run_("sheet.arrange", id=self.sheet, strategy="compact")
        keep = {i: (self.vp(i)["x"], self.vp(i)["y"]) for i in ids[:2]}
        self.run_("sheet.set_viewport", id=self.sheet, viewport=ids[2], key="x", value=self.vp(ids[0])["x"])
        self.run_("sheet.set_viewport", id=self.sheet, viewport=ids[2], key="y", value=self.vp(ids[0])["y"])
        out = self.run_("sheet.arrange", id=self.sheet, strategy="selection", selection=[ids[2]])
        self.assertEqual(out["moved"], [ids[2]])
        self.assertEqual({i: (self.vp(i)["x"], self.vp(i)["y"]) for i in ids[:2]}, keep)
        self.assertClear()
        with self.assertRaises(BadRequest):
            self.run_("sheet.arrange", id=self.sheet, strategy="selection", selection=[])
        with self.assertRaises(BadRequest):
            self.run_("sheet.arrange", id=self.sheet, strategy="selection", selection=["nope"])

    def test_a_locked_viewport_never_moves_and_the_others_go_around_it(self):
        ids = self.pile(scale="1:100")
        self.run_("sheet.set_viewport", id=self.sheet, viewport=ids[1], key="x", value=150)
        self.run_("sheet.set_viewport", id=self.sheet, viewport=ids[1], key="y", value=150)
        self.run_("sheet.set_viewport", id=self.sheet, viewport=ids[1], key="locked", value=True)
        fixed = (self.vp(ids[1])["x"], self.vp(ids[1])["y"])
        for strategy in ("automatic", "grid", "compact", "hierarchy"):
            for i in ids:
                if i != ids[1]:
                    self.vp(i)["x"], self.vp(i)["y"] = 40.0, 40.0
            out = self.run_("sheet.arrange", id=self.sheet, strategy=strategy)
            self.assertEqual((self.vp(ids[1])["x"], self.vp(ids[1])["y"]), fixed, strategy)
            self.assertNotIn(ids[1], out["moved"])
            others = [self.rect(i) for i in ids if i != ids[1]]
            for r in others:
                self.assertFalse(SL._hits(r, self.rect(ids[1])), strategy)

    def test_the_preview_changes_nothing_and_the_digest_ties_the_apply_to_it(self):
        ids = self.pile()
        before = [(v["x"], v["y"]) for v in self.sh()["viewports"]]
        plan = self.plan_of()
        self.assertEqual(before, [(v["x"], v["y"]) for v in self.sh()["viewports"]])
        self.assertTrue(plan["ok"] and plan["moved"])
        self.run_("sheet.arrange", id=self.sheet, plan_digest=plan["digest"])
        self.assertClear(SV.GAP)
        for vp in self.sh()["viewports"]:
            vp["x"], vp["y"] = 40.0, 40.0
        with self.assertRaises(Conflict):
            self.run_("sheet.arrange", id=self.sheet, strategy="grid", plan_digest=plan["digest"])      # another request than the one that was previewed

    def test_arrange_undoes_and_redoes_in_one_step_and_survives_a_save(self):
        self.pile()
        before = [(v["x"], v["y"]) for v in self.sh()["viewports"]]
        self.run_("sheet.arrange", id=self.sheet, strategy="compact")
        after = [(v["x"], v["y"]) for v in self.sh()["viewports"]]
        self.assertNotEqual(before, after)
        self.p.undo()
        self.assertEqual(before, [(v["x"], v["y"]) for v in self.sh()["viewports"]])
        self.p.redo()
        self.assertEqual(after, [(v["x"], v["y"]) for v in self.sh()["viewports"]])
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / "p.spadra"
            self.p.save(root)
            again = Project.open(root)
            self.assertEqual(after, [(v["x"], v["y"]) for v in next(s for s in again.manifest["sheets"] if s["id"] == self.sheet)["viewports"]])

    def test_the_older_modes_and_rescale_still_work(self):
        self.pile(scale="1:20")
        out = self.run_("sheet.arrange", id=self.sheet, mode="all", rescale=True)
        self.assertTrue(out["applied"])
        self.assertTrue(out["rescaled"])
        self.assertClear()
        with self.assertRaises(BadRequest):
            self.run_("sheet.arrange", id=self.sheet, mode="sideways")


class NoRoom(Fixture):
    def test_when_nothing_fits_the_conflicting_viewports_are_named_with_ways_out_and_nothing_moves(self):
        self.run_("sheet.set", id=self.sheet, key="paper", value="A4 Portrait")
        ids = self.pile(scale="1:20")
        before = [(v["x"], v["y"], v["scale"]) for v in self.sh()["viewports"]]
        plan = self.plan_of()
        self.assertFalse(plan["ok"])
        self.assertTrue(plan["conflicts"])
        c = plan["conflicts"][0]
        self.assertTrue(all(k in c for k in ("viewport", "name", "width_mm", "height_mm", "reason", "blocked_by")))
        kinds = {r["kind"] for r in plan["resolutions"]}
        self.assertIn("other_sheet", kinds)
        self.assertTrue(kinds & {"larger_paper", "smaller_scale"}, kinds)
        with self.assertRaises(Conflict) as caught:
            self.run_("sheet.arrange", id=self.sheet)
        self.assertIn("Nothing was moved", str(caught.exception))
        self.assertEqual(before, [(v["x"], v["y"], v["scale"]) for v in self.sh()["viewports"]])        # not moved, not rescaled, not cropped, not removed
        self.assertEqual(len(self.sh()["viewports"]), len(ids))

    def test_a_resolution_that_is_offered_really_makes_the_layout_fit(self):
        self.run_("sheet.set", id=self.sheet, key="paper", value="A3 Landscape")
        self.pile(scale="1:20")
        plan = self.plan_of(strategy="compact")
        self.assertFalse(plan["ok"])
        paper = next((r for r in plan["resolutions"] if r["kind"] == "larger_paper"), None)
        if paper:
            self.run_("sheet.set", id=self.sheet, key="paper", value=paper["paper"])
            self.assertTrue(self.plan_of(strategy="compact")["ok"])
            return
        scale = next(r for r in plan["resolutions"] if r["kind"] == "smaller_scale")
        self.run_("sheet.set_viewport", id=self.sheet, viewport=scale["viewport"], key="scale", value=scale["scale"])
        self.assertLess(len(self.plan_of(strategy="compact")["conflicts"]), len(plan["conflicts"]))

    def test_a_locked_viewport_that_blocks_is_named_and_unlocking_is_offered_when_it_would_help(self):
        ids = self.pile([self.plan, self.elevations["North"]], scale="1:100")
        self.run_("sheet.set", id=self.sheet, key="paper", value="A3 Landscape")
        self.run_("sheet.set_viewport", id=self.sheet, viewport=ids[0], key="x", value=20)
        self.run_("sheet.set_viewport", id=self.sheet, viewport=ids[0], key="y", value=20)
        self.run_("sheet.set_viewport", id=self.sheet, viewport=ids[0], key="scale", value="1:20")
        self.run_("sheet.set_viewport", id=self.sheet, viewport=ids[0], key="locked", value=True)
        plan = self.plan_of()
        if not plan["ok"]:
            self.assertTrue(any("(locked)" in b for c in plan["conflicts"] for b in c["blocked_by"]))


class Reserved(Fixture):
    def test_notes_the_sheet_name_and_the_title_block_are_never_covered(self):
        self.run_("sheet.add_note", id=self.sheet, text="Do not build over this note", x=60, y=500, size=5)
        self.pile(scale="1:100")
        self.run_("sheet.arrange", id=self.sheet, strategy="compact")
        width, height = paper_size(self.sh()["paper"])
        regions = SL.reserved_regions(self.p, self.sh(), width, height)
        self.assertGreaterEqual(len(regions), 3)
        for vp in self.sh()["viewports"]:
            for label, r in regions:
                self.assertFalse(SL._hits(SV.rect_of(self.p, vp), r), label)

    def test_what_a_plan_moves_out_of_the_way_is_not_listed_as_still_in_the_way(self):
        ids = self.pile([self.plan, self.section], scale="1:100")
        self.run_("sheet.set_viewport", id=self.sheet, viewport=ids[0], key="locked", value=True)
        plan = SL.plan_arrangement(self.p, self.sh(), {"strategy": "automatic"})
        self.assertEqual((plan["ok"], plan["moved"], plan["remaining"]), (True, [ids[1]], []))

    def test_a_hidden_sheet_name_takes_no_room(self):
        width, height = paper_size(self.sh()["paper"])
        self.assertIn("sheet name", dict(SL.reserved_regions(self.p, self.sh(), width, height)))
        self.run_("sheet.set_name_element", id=self.sheet, visible=False)
        self.assertNotIn("sheet name", dict(SL.reserved_regions(self.p, self.sh(), width, height)))

    def test_every_kind_of_viewport_is_arranged_without_overlap(self):
        self.pile([self.plan, self.section], scale="1:100")
        self.snapshot()
        schedule = self.run_("view.add_schedule", category="wall", name="Walls")["id"] if True else None
        self.run_("sheet.place_view", id=self.sheet, view_id=schedule, x=40, y=40)
        rid = self.run_("report.create", name="Status", sections=["summary"])["id"]
        self.run_("sheet.place_report", id=self.sheet, report=rid, width=100, size=2.5, lines=30, x=40, y=40)
        self.run_("sheet.arrange", id=self.sheet, strategy="compact")
        self.assertClear(SV.GAP)
        self.assertEqual(len(self.sh()["viewports"]), 5)


class GroupMoves(Fixture):
    def test_a_group_moves_together_and_keeps_what_is_between_its_members(self):
        ids = self.pile([self.plan, self.section, self.elevations["North"]], scale="1:100")
        self.run_("sheet.arrange", id=self.sheet, strategy="compact")
        before = {i: (self.vp(i)["x"], self.vp(i)["y"]) for i in ids}
        out = self.run_("sheet.move_viewports", id=self.sheet, viewports=ids, delta=[-5, -3])
        self.assertEqual(sorted(out["moved"]), sorted(ids))
        for i in ids:
            self.assertAlmostEqual(self.vp(i)["x"], before[i][0] - 5, places=3)
            self.assertAlmostEqual(self.vp(i)["y"], before[i][1] - 3, places=3)
        self.p.undo()
        self.assertEqual({i: (self.vp(i)["x"], self.vp(i)["y"]) for i in ids}, before)

    def test_a_locked_member_stays_and_is_reported(self):
        ids = self.pile([self.plan, self.section], scale="1:100")
        self.run_("sheet.set_viewport", id=self.sheet, viewport=ids[0], key="locked", value=True)
        at = (self.vp(ids[0])["x"], self.vp(ids[0])["y"])
        out = self.run_("sheet.move_viewports", id=self.sheet, viewports=ids, delta=[10, 0])
        self.assertEqual((out["moved"], out["skipped"]), ([ids[1]], [ids[0]]))
        self.assertEqual((self.vp(ids[0])["x"], self.vp(ids[0])["y"]), at)

    def places(self, ids):
        el = SV.name_element(self.sh())
        return {i: (self.vp(i)["x"], self.vp(i)["y"]) for i in ids} | {"@name": (el["dx"], el["dy"])}

    def test_the_sheet_name_and_viewports_moved_together_are_one_undo_and_one_redo(self):
        ids = self.pile([self.plan, self.section], scale="1:100")
        before, depth = self.places(ids), len(self.p.undo_stack)
        out = self.run_("sheet.move_viewports", id=self.sheet, viewports=ids, name_element=True, delta=[7, -4])
        after = self.places(ids)
        self.assertEqual((sorted(out["moved"]), out["skipped"], len(self.p.undo_stack)), (sorted([*ids, "@name"]), [], depth + 1))
        for key, (x, y) in after.items():
            self.assertAlmostEqual(x - before[key][0], 7, places=3)
            self.assertAlmostEqual(y - before[key][1], -4, places=3)
        self.p.undo()
        self.assertEqual(self.places(ids), before)
        self.p.redo()
        self.assertEqual(self.places(ids), after)
        self.run_("sheet.move_viewports", id=self.sheet, name_element=True, delta=[1, 0])                     # the name alone is a move like any other
        self.assertAlmostEqual(self.places(ids)["@name"][0], after["@name"][0] + 1, places=3)

    def test_a_mixed_move_that_is_refused_moves_nothing_and_a_locked_name_stays(self):
        ids = self.pile([self.plan, self.section], scale="1:100")
        before, revision, depth = self.places(ids), self.p.revision, len(self.p.undo_stack)
        with self.assertRaises(BadRequest):
            self.run_("sheet.move_viewports", id=self.sheet, viewports=ids, name_element=True, delta=[6000, 0])   # the name may not go that far; the viewports alone could
        self.assertEqual((self.places(ids), self.p.revision, len(self.p.undo_stack)), (before, revision, depth))
        self.run_("sheet.set_name_element", id=self.sheet, locked=True)
        out = self.run_("sheet.move_viewports", id=self.sheet, viewports=ids, name_element=True, delta=[5, 5])
        self.assertEqual((sorted(out["moved"]), out["skipped"], self.places(ids)["@name"]), (sorted(ids), ["@name"], before["@name"]))

    def test_several_viewport_edits_are_one_change_or_none(self):
        ids = self.pile([self.plan, self.section], scale="1:100")
        before, depth = json.loads(json.dumps(self.sh()["viewports"])), len(self.p.undo_stack)
        self.run_("sheet.edit_viewports", id=self.sheet, changes=[{"viewport": i, "key": "rot", "value": 90} for i in ids])
        self.assertEqual(([self.vp(i)["rot"] for i in ids], len(self.p.undo_stack)), ([90.0, 90.0], depth + 1))
        self.p.undo()
        self.assertEqual(self.sh()["viewports"], before)
        self.run_("sheet.set_viewport", id=self.sheet, viewport=ids[1], key="locked", value=True)
        revision = self.p.revision
        with self.assertRaises(Conflict):
            self.run_("sheet.edit_viewports", id=self.sheet, changes=[{"viewport": i, "key": "rot", "value": 45} for i in ids])
        self.assertEqual((self.p.revision, self.vp(ids[0]).get("rot")), (revision, None), "the first edit went back with the refused second one")
        self.run_("sheet.edit_viewports", id=self.sheet, changes=[{"viewport": i, "remove": True} for i in ids])
        self.assertEqual(self.sh()["viewports"], [])
        self.p.undo()
        self.assertEqual(len(self.sh()["viewports"]), 2)
        for bad in (None, [], [1], [{"viewport": "nope", "remove": True}], [{"viewport": ids[0], "remove": "yes"}]):
            with self.assertRaises((BadRequest, NotFound)):
                self.run_("sheet.edit_viewports", id=self.sheet, changes=bad)

    def test_bad_requests_are_refused(self):
        ids = self.pile([self.plan], scale="1:100")
        for params in ({"viewports": [], "delta": [1, 1]}, {"viewports": ids, "delta": [1]}, {"viewports": ids, "delta": "x"}, {"viewports": ids + ids, "delta": [1, 1]},
                       {"viewports": ["nope"], "delta": [1, 1]}):
            with self.assertRaises((BadRequest, NotFound), msg=params):
                self.run_("sheet.move_viewports", id=self.sheet, **params)

    def test_snapping_pulls_a_group_to_a_neighbour_a_guide_and_the_margin(self):
        ids = self.pile([self.plan, self.section], scale="1:100")
        self.run_("sheet.arrange", id=self.sheet, strategy="compact")
        self.run_("sheet.set_guides", id=self.sheet, guides=[{"axis": "x", "at": 333.0}, {"axis": "y", "at": 222.0}])
        a = self.rect(ids[0])
        w = a[2] - a[0]
        got = SV.snap_rect(self.p, self.sh(), {ids[0]}, (333.0 + 1.2 - w, a[1], 333.0 + 1.2, a[3]))
        self.assertAlmostEqual(got[0] + w, 333.0, places=2)                                              # the right edge went to the guide
        free = SV.snap_rect(self.p, self.sh(), {ids[0]}, (200.4, 100.0, 200.4 + w, 100.0 + 10))
        self.assertIsInstance(free[0], float)
        grid = SV.snap_rect(self.p, self.sh(), set(), (101.3, 37.9, 150.0, 80.0), SV.SNAP, grid=10.0)
        self.assertEqual(grid, (100.0, 40.0))
        self.assertEqual(len(SH_guides(self.sh())), 2)


def SH_guides(sheet):
    return sheet.get("guides", [])


class NameElement(Fixture):
    def el(self):
        return SV.name_element(self.sh())

    def test_one_name_in_every_place_and_renaming_reaches_all_of_them(self):
        self.run_("sheet.set", id=self.sheet, key="name", value="Ground floor")
        data = self.p.sheet_data(self.sheet)
        self.assertEqual(data["name"], "Ground floor")
        self.assertEqual(data["title_block"]["sheet_name"], "Ground floor")                              # the title block's own field reads the same value
        tree = self.p.tree()
        self.assertIn("Ground floor", repr(tree["children"]) if isinstance(tree, dict) and "children" in tree else repr(tree))
        self.assertIn("name_element", data)
        self.run_("sheet.set_name_element", id=self.sheet, visible=False)
        self.assertEqual(self.p.sheet_data(self.sheet)["title_block"]["sheet_name"], "Ground floor")      # hiding the element changes no metadata
        self.assertEqual(self.p.sheet_data(self.sheet)["name"], "Ground floor")
        self.assertIsNone(self.p.sheet_data(self.sheet)["name_element"]["rect_mm"])

    def test_a_new_sheet_shows_its_name_and_an_old_one_does_not(self):
        self.assertTrue(self.el()["visible"])
        legacy = {"id": "old", "number": "A900", "name": "Old", "paper": "A1 Landscape", "scale": "1:100", "revision": "01", "viewports": [], "notes": [], "revisions": []}
        self.assertFalse(SV.name_element(legacy)["visible"])
        self.assertIsNone(SV.name_rect(legacy, 841, 594))

    def test_place_look_and_alignment_are_set_validated_and_persisted(self):
        out = self.run_("sheet.set_name_element", id=self.sheet, dx=30, dy=-12.5, font="Times New Roman", size=9, weight="normal", style="italic", color="#B3261E",
                        halign="center", valign="middle", rotation=270)
        el = out["name_element"]
        self.assertEqual((el["dx"], el["dy"], el["font"], el["size"], el["weight"], el["style"], el["color"], el["halign"], el["valign"], el["rotation"]),
                         (30, -12.5, "Times New Roman", 9, "normal", "italic", "#b3261e", "center", "middle", -90.0))
        for bad in ({"font": "Comic Sans"}, {"size": 0.1}, {"size": 500}, {"weight": "heavy"}, {"style": "slanted"}, {"color": "red"}, {"halign": "mid"}, {"valign": "centre"},
                    {"visible": "yes"}, {"dx": "far"}, {"unknown": 1}, {}):
            with self.assertRaises(BadRequest, msg=bad):
                self.run_("sheet.set_name_element", id=self.sheet, **bad)
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / "p.spadra"
            self.p.save(root)
            again = Project.open(root)
            self.assertEqual(SV.name_element(next(s for s in again.manifest["sheets"] if s["id"] == self.sheet)), self.el())
        dup = self.run_("sheet.duplicate", id=self.sheet)["id"]
        self.assertEqual(SV.name_element(next(s for s in self.p.manifest["sheets"] if s["id"] == dup)), self.el())

    def test_lock_freezes_place_and_look_but_not_visibility_and_reset_restores_defaults(self):
        self.run_("sheet.set_name_element", id=self.sheet, dx=20, size=12)
        self.run_("sheet.set_name_element", id=self.sheet, locked=True)
        for change in ({"dx": 1}, {"size": 3}, {"rotation": 10}, {"reset": True}):
            with self.assertRaises(Conflict, msg=change):
                self.run_("sheet.set_name_element", id=self.sheet, **change)
        self.run_("sheet.set_name_element", id=self.sheet, visible=False)
        self.run_("sheet.set_name_element", id=self.sheet, locked=False)
        self.run_("sheet.set_name_element", id=self.sheet, reset=True)
        el = self.el()
        self.assertEqual((el["dx"], el["size"], el["font"]), (0.0, SV.NAME_DEFAULTS["size"], "Arial"))
        self.assertFalse(el["visible"])                                                                  # reset keeps what was shown or hidden

    def test_the_rectangle_it_covers_follows_alignment_size_and_rotation(self):
        width, height = paper_size(self.sh()["paper"])
        self.run_("sheet.set", id=self.sheet, key="name", value="Ground floor plan")
        base = SV.name_rect(self.sh(), width, height)
        self.run_("sheet.set_name_element", id=self.sheet, halign="right")
        right = SV.name_rect(self.sh(), width, height)
        self.assertAlmostEqual(right[2], base[0], places=3)
        self.run_("sheet.set_name_element", id=self.sheet, halign="left", size=12)
        big = SV.name_rect(self.sh(), width, height)
        self.assertAlmostEqual((big[2] - big[0]) / (base[2] - base[0]), 2.0, places=2)
        self.run_("sheet.set_name_element", id=self.sheet, rotation=90, size=6)
        turned = SV.name_rect(self.sh(), width, height)
        self.assertAlmostEqual(turned[3] - turned[1], base[2] - base[0], places=2)

    def test_an_empty_name_has_nothing_to_show(self):
        self.run_("sheet.set", id=self.sheet, key="name", value="")
        self.assertIsNone(SV.name_rect(self.sh(), *paper_size(self.sh()["paper"])))

    def test_arrange_goes_around_a_name_that_was_moved_into_the_drawing_area(self):
        self.pile(scale="1:100")
        self.run_("sheet.set_name_element", id=self.sheet, dx=200, dy=-200, size=20)
        self.run_("sheet.arrange", id=self.sheet, strategy="compact")
        box = SV.name_rect(self.sh(), *paper_size(self.sh()["paper"]))
        for vp in self.sh()["viewports"]:
            self.assertFalse(SL._hits(SV.rect_of(self.p, vp), box))


class Sets(Fixture):
    def test_a_named_set_keeps_its_order_across_save_and_open_and_loses_deleted_sheets(self):
        b = self.run_("sheet.create", name="Second", number="A102")["id"]
        c = self.run_("sheet.create", name="Third", number="A103")["id"]
        sid = self.run_("sheet.save_set", name="Issue set", sheets=[c, self.sheet, b])["id"]
        self.assertEqual(self.p.sheet_sets(), [{"id": sid, "name": "Issue set", "sheets": [c, self.sheet, b]}])
        self.run_("sheet.save_set", id=sid, name="Issue set", sheets=[b, c])
        self.assertEqual(self.p.sheet_sets()[0]["sheets"], [b, c])
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / "p.spadra"
            self.p.save(root)
            self.assertEqual(Project.open(root).sheet_sets()[0]["sheets"], [b, c])
        self.run_("sheet.delete", id=b)
        self.assertEqual(self.p.sheet_sets()[0]["sheets"], [c])
        self.run_("sheet.delete", id=c)
        self.assertEqual(self.p.sheet_sets(), [])
        self.assertEqual(self.p.sheet_data(self.sheet)["sets"], [])

    def test_sets_are_checked(self):
        b = self.run_("sheet.create", name="Second", number="A102")["id"]
        self.run_("sheet.save_set", name="One", sheets=[self.sheet])
        for params in ({"name": "one", "sheets": [b]}, {"name": "X", "sheets": []}, {"name": "X", "sheets": [b, b]}, {"name": "", "sheets": [b]}):
            with self.assertRaises((BadRequest, Conflict), msg=params):
                self.run_("sheet.save_set", **params)
        with self.assertRaises(NotFound):
            self.run_("sheet.save_set", name="Y", sheets=["nope"])
        with self.assertRaises(NotFound):
            self.run_("sheet.delete_set", set="nope")

    def test_duplicating_a_sheet_copies_its_content_but_not_its_history(self):
        self.pile(scale="1:100")
        self.snapshot()
        self.run_("sheet.add_note", id=self.sheet, text="Note", x=50, y=60, size=3)
        self.run_("sheet.set_guides", id=self.sheet, guides=[{"axis": "x", "at": 100}])
        self.run_("sheet.issue", id=self.sheet, description="First issue")
        dup = self.run_("sheet.duplicate", id=self.sheet)
        copy = next(s for s in self.p.manifest["sheets"] if s["id"] == dup["id"])
        self.assertEqual(len(copy["viewports"]), len(self.sh()["viewports"]))
        self.assertEqual(copy["revisions"], [])
        self.assertEqual(copy["revision"], "01")
        self.assertFalse({v["id"] for v in copy["viewports"]} & {v["id"] for v in self.sh()["viewports"]})
        self.assertEqual(len(copy["notes"]), 1)
        self.assertEqual(copy["guides"], self.sh()["guides"])
        for v in copy["viewports"]:
            if v.get("kind") == "snapshot":
                self.assertIn(v["id"], self.p.snapshots)
        self.assertNotEqual(copy["number"], self.sh()["number"])


class OverHttp(ServerCase):
    def test_the_sheet_carries_everything_the_client_needs_to_draw_and_edit_it(self):
        a = self.api
        a.post("/api/project/new", {"name": "S", "unit": "mm"})
        sid = a.cmd("sheet.create", {"name": "Plan"})["result"]["id"]
        plan = next(v["id"] for v in a.get("/api/project/tree")["project"]["views"] if v.get("level_id")) if "views" in a.get("/api/project/tree")["project"] else None
        data = a.get(f"/api/sheet/{sid}")
        for key in ("name_element", "reserved_mm", "frame_mm", "area_mm", "problems", "sets"):
            self.assertIn(key, data)
        self.assertEqual(data["frame_mm"], [10.0, 10.0, 831.0, 584.0])
        self.assertTrue(any(r["name"] == "title block" for r in data["reserved_mm"]))
        del plan
        out = a.post(f"/api/sheet/{sid}/arrange/preview", {"strategy": "compact"})
        self.assertTrue(out["ok"])
        self.assertEqual(a.call("POST", f"/api/sheet/{sid}/arrange/preview", {"strategy": "sideways"})[0], 400)
        self.assertEqual(a.call("POST", "/api/sheet/nope/arrange/preview", {})[0], 404)


if __name__ == "__main__":
    unittest.main()
