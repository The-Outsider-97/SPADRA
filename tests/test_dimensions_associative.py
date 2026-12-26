"""Associative dimensions: links, constraints and what follows an edit."""
from __future__ import annotations

import math
import tempfile
import unittest
from pathlib import Path

from applications.SPADRA import dimension_links as DL, elements as E
from applications.SPADRA.project import Project
from applications.SPADRA.tests.harness import ServerCase
from applications.SPADRA.tests.test_bim import Case
from applications.tools.errors import BadRequest, Conflict


# ----------------------------------------------------------------------------------------------------
# dimensions associative
# Associative, bidirectional dimensions on real walls, columns and grids: the model drives the dimension, the dimension drives the model (through the owning
# element's own edit), locks and equal spacing hold, chains stay consistent, and everything is one undo, saved, and refused without a trace when it cannot be done.
class Base(Case):
    def setUp(self) -> None:
        super().setUp()
        self.south = self.wall(a=(0, 0), b=(6000, 0))
        self.north = self.wall(a=(0, 4000), b=(6000, 4000))
        self.plan = next(v["id"] for v in self.p.manifest["views"] if v.get("level_id") == self.l1)

    # -- helpers -------------------------------------------------------------------------------------------------------------------
    def dim(self, a, b, at=(3500, 2000), **extra):
        return self.run_("draw.dimension", drawing=self.plan, p1=list(a), p2=list(b), dimline_point=list(at), **extra)["id"]

    def room(self, **extra):
        return self.dim((3000, 125), (3000, 3875), orientation="vertical", **extra)

    def g(self, eid):
        return self.p.drawing(self.plan).get(eid)["geometry"]

    def info(self, eid):
        return DL.describe(self.p, self.plan, eid)

    def pos(self, wid, end="start"):
        return tuple(E.m(E.meta_of(self.p, wid), end))

    def thickness(self, wid):
        return float(E.m(E.meta_of(self.p, wid), "thickness"))

    def value(self, eid):
        return self.info(eid)["value"]

    def state(self):
        return (self.p.revision, self.pos(self.south), self.pos(self.north), self.thickness(self.south), self.thickness(self.north))

    def edit(self, eid, value, **extra):
        return self.run_("dimension.set_value", drawing=self.plan, id=eid, value=value, **extra)

    def chain(self, **extra):
        mid = self.wall(a=(0, 1500), b=(6000, 1500))
        out = self.run_("dimension.chain", drawing=self.plan, points=[[3000, 0], [3000, 1500], [3000, 4000]], dimline_point=[4000, 0], orientation="vertical", **extra)
        return mid, out


class Associative(Base):
    # -- model drives dimension ----------------------------------------------------------------------------------------------------
    def test_a_dimension_says_what_each_reference_is_and_that_it_is_associative(self) -> None:
        room = self.room()
        info = self.info(room)
        self.assertEqual(info["kind"], "editable")
        self.assertEqual([r["kind"] for r in info["refs"]], ["face", "face"])
        self.assertTrue(all(r["movable"] for r in info["refs"]))
        free = self.dim((1000, 1000), (2000, 1000), orientation="horizontal")
        self.assertEqual(self.info(free)["kind"], "independent")
        self.assertIn("not tied", self.info(free)["blocked"])

    def test_the_drawing_payload_carries_the_dimension_state_for_the_client(self) -> None:
        room = self.room()
        item = next(e for e in self.p.drawing_data(self.plan)["entities"] if e["id"] == room)
        self.assertEqual(item["dim"]["kind"], "editable")
        self.assertEqual(item["dim"]["orientation"], "vertical")

    def test_a_dimension_follows_the_model_when_a_wall_is_moved_stretched_or_made_thicker(self) -> None:
        room = self.room()
        self.run_("model.set_property", id=self.north, key="thickness", value=300)
        self.assertAlmostEqual(self.value(room), 3725)
        self.run_("model.move", id=self.north, dx=0, dy=0.5)
        self.assertAlmostEqual(self.value(room), 4225)
        self.assertAlmostEqual(self.g(room)["p2"][1], 4350)                   # 4500 centre line, 300 thick: its face is 150 in

    # -- candidates and independent points -----------------------------------------------------------------------------------------
    def test_candidates_are_listed_nearest_first_and_the_independent_point_is_always_last(self) -> None:
        found = DL.candidates(self.p, self.plan, (3000, 125))
        self.assertEqual(found[0]["kind"], "face")
        self.assertTrue(found[0]["associative"])
        self.assertTrue(any(c["kind"] == "axis" for c in DL.candidates(self.p, self.plan, (3000, 0))))
        self.assertEqual(found[-1]["index"], -1)
        self.assertFalse(found[-1]["associative"])

    def test_choosing_the_independent_point_keeps_it_where_it_was_put(self) -> None:
        room = self.room(picks=[None, -1])
        self.assertEqual(self.info(room)["refs"][1]["kind"], "free")
        self.run_("model.move", id=self.north, dx=0, dy=0.5)
        self.assertAlmostEqual(self.g(room)["p2"][1], 3875)                  # the free end did not follow
        self.assertAlmostEqual(self.value(room), 3750)

    def test_the_probe_route_data_matches_the_candidates(self) -> None:
        self.assertEqual(DL.candidates(self.p, self.plan, (3000, 125))[0]["label"], self.info(self.room())["refs"][0]["label"])

    # -- dimension drives model ----------------------------------------------------------------------------------------------------
    def test_editing_a_dimension_moves_the_wall_of_its_second_reference_and_one_undo_puts_it_back(self) -> None:
        room = self.room()
        before = self.state()
        out = self.edit(room, 4000)
        self.assertAlmostEqual(self.value(room), 4000)
        self.assertAlmostEqual(self.pos(self.north)[1], 4.25)                # metres: 250 mm further out
        self.assertAlmostEqual(self.pos(self.south)[1], 0.0)                 # the stationary side did not move
        self.assertEqual(out["stationary"], 0)
        self.p.undo()
        self.assertEqual(self.state()[1:], before[1:])
        self.p.redo()
        self.assertAlmostEqual(self.value(room), 4000)

    def test_the_person_can_keep_the_other_reference_still(self) -> None:
        room = self.room()
        self.edit(room, 4000, side=1)
        self.assertAlmostEqual(self.pos(self.north)[1], 4.0)
        self.assertAlmostEqual(self.pos(self.south)[1], -0.25)               # the first wall gave way instead
        self.assertEqual(self.info(room)["anchor"], 1)                       # and the choice is remembered

    def test_the_preview_says_what_would_move_without_moving_it(self) -> None:
        room = self.room()
        before = self.state()
        plan = DL.plan_value(self.p, self.plan, room, 4000)
        self.assertTrue(plan["ok"])
        self.assertIn("moves", plan["summary"])
        self.assertEqual(self.state(), before)

    def test_a_dimension_between_a_wall_s_two_faces_changes_its_thickness_and_the_stationary_face_stays(self) -> None:
        across = self.dim((3000, -125), (3000, 125), at=(3400, 0), orientation="vertical")
        self.assertEqual([r["kind"] for r in self.info(across)["refs"]], ["face", "face"])
        self.edit(across, 300)
        self.assertAlmostEqual(self.thickness(self.south), 0.3)
        self.assertAlmostEqual(self.g(across)["p1"][1], -125 - 0.0, places=6)    # the first (stationary) face is where it was
        self.assertAlmostEqual(self.value(across), 300)

    def test_a_dimension_between_a_wall_s_two_ends_changes_its_length(self) -> None:
        length = self.dim((0, 0), (6000, 0), at=(3000, -600), orientation="horizontal")
        self.assertEqual([r["kind"] for r in self.info(length)["refs"]], ["corner", "corner"])
        self.edit(length, 7000)
        self.assertAlmostEqual(self.pos(self.south, "end")[0], 7.0)
        self.assertAlmostEqual(self.pos(self.south, "start")[0], 0.0)
        self.assertAlmostEqual(self.value(length), 7000)

    def test_columns_and_grids_are_moved_by_their_dimensions(self) -> None:
        a = self.run_("model.add_column", level=self.l1, point=[1000, 2000], base=0, top=3, width=300, depth=300)["id"]
        b = self.run_("model.add_column", level=self.l1, point=[3000, 2000], base=0, top=3, width=300, depth=300)["id"]
        d = self.dim((1000, 2000), (3000, 2000), at=(2000, 2500), orientation="horizontal")
        self.assertEqual([r["kind"] for r in self.info(d)["refs"]], ["centre", "centre"])
        self.edit(d, 2500)
        self.assertAlmostEqual(E.m(E.meta_of(self.p, b), "point")[0], 3.5)
        self.assertAlmostEqual(E.m(E.meta_of(self.p, a), "point")[0], 1.0)

    # -- refusals: nothing changes, and the reason is a sentence -----------------------------------------------------------------
    def test_a_reference_dimension_an_independent_one_and_a_pinned_wall_are_refused_without_a_trace(self) -> None:
        room = self.room()
        self.run_("dimension.set", drawing=self.plan, id=room, mode="reference")
        before = self.state()
        with self.assertRaises(Conflict) as why:
            self.edit(room, 4000)
        self.assertIn("reference", str(why.exception))
        self.assertEqual(self.state(), before)
        free = self.dim((1000, 1000), (2000, 1000), orientation="horizontal")
        with self.assertRaises(Conflict) as why:
            self.edit(free, 1500)
        self.assertIn("independent", str(why.exception))

    def test_a_pinned_element_is_never_moved_by_a_dimension(self) -> None:
        room = self.room()
        E._attach(self.p, self.north, {"pinned": True})
        info = self.info(room)
        self.assertFalse(info["refs"][1]["movable"])
        self.assertIn("pinned", info["refs"][1]["why"])
        out = self.edit(room, 4000)                                        # the pinned wall cannot give way, so the free one does (and the person is told which)
        self.assertEqual((out["stationary"], out["movable"], out["policy"]), (1, 0, "only"))
        self.assertAlmostEqual(self.pos(self.north)[1], 4.0)
        self.assertAlmostEqual(self.pos(self.south)[1], -0.25)
        with self.assertRaises(Conflict) as why:
            self.edit(room, 4200, side=0)                                  # asking for the pinned wall to be the one that moves is refused with the reason
        self.assertIn("pinned", str(why.exception))
        E._attach(self.p, self.south, {"pinned": True})
        with self.assertRaises(Conflict) as why:
            self.edit(room, 4500)
        self.assertIn("Neither reference can move", str(why.exception))

    def test_an_oblique_edit_is_refused_with_the_reason(self) -> None:
        slope = self.wall(a=(0, 6000), b=(3000, 7500))
        self.run_("model.add_column", level=self.l1, point=[5000, 6000], base=0, top=3, width=300, depth=300)
        d = self.dim((3000, 7500), (5000, 6000), at=(4500, 7000))          # corner of the sloped wall to a column centre: oblique to the wall
        self.assertEqual([r["kind"] for r in self.info(d)["refs"]], ["corner", "centre"])
        before = self.state()
        with self.assertRaises(Conflict) as why:
            self.edit(d, 3000, side=1)                                     # the column stays: the wall's end would have to move off its own line
        self.assertIn("oblique", str(why.exception))
        self.assertEqual(self.state(), before)
        self.assertTrue(slope)

    def test_a_dimension_cannot_be_driven_to_zero_or_to_nonsense(self) -> None:
        room = self.room()
        for bad in (0, -5, 1e15):
            with self.assertRaises(BadRequest):
                self.edit(room, bad)
        with self.assertRaises(BadRequest):
            self.edit(room, "wide")

    # -- locks -----------------------------------------------------------------------------------------------------------------------------
    def test_a_locked_dimension_holds_its_distance_when_the_stationary_wall_moves(self) -> None:
        room = self.room()
        self.run_("dimension.set", drawing=self.plan, id=room, locked=True)
        self.assertEqual(self.info(room)["kind"], "driving")
        self.run_("model.move", id=self.south, dx=0, dy=-0.5)
        self.assertAlmostEqual(self.value(room), 3750)
        self.assertAlmostEqual(self.pos(self.north)[1], 3.5)                 # the north wall followed
        self.p.undo()                                                          # one undo puts both walls back
        self.assertAlmostEqual(self.pos(self.north)[1], 4.0)
        self.assertAlmostEqual(self.pos(self.south)[1], 0.0)

    def test_moving_the_movable_side_of_a_locked_dimension_is_a_conflict_and_changes_nothing(self) -> None:
        room = self.room()
        self.run_("dimension.set", drawing=self.plan, id=room, locked=True)
        before = self.state()
        with self.assertRaises(Conflict) as why:
            self.run_("model.move", id=self.north, dx=0, dy=0.5)
        self.assertIn("locked", str(why.exception))
        self.assertEqual(self.state(), before)

    def test_a_locked_dimension_refuses_a_new_value_until_it_is_unlocked(self) -> None:
        room = self.room()
        self.run_("dimension.set", drawing=self.plan, id=room, locked=True)
        with self.assertRaises(Conflict) as why:
            self.edit(room, 4000)
        self.assertIn("unlock", str(why.exception))
        self.run_("dimension.set", drawing=self.plan, id=room, locked=False)
        self.edit(room, 4000)
        self.assertAlmostEqual(self.value(room), 4000)

    def test_a_lock_that_cannot_be_kept_refuses_the_command(self) -> None:
        mid = self.wall(a=(0, 2000), b=(6000, 2000))
        a = self.dim((3000, 125), (3000, 4000 - 125), orientation="vertical")                 # south face to north face, both ends held by one lock...
        b = self.dim((3000, 2000), (3000, 4000 - 125), at=(3800, 3000), orientation="vertical")  # ...and the middle wall's axis to the same north face
        self.run_("dimension.set", drawing=self.plan, id=a, locked=True)
        self.run_("dimension.set", drawing=self.plan, id=b, locked=True)
        before = self.state()
        with self.assertRaises(Conflict):
            self.run_("model.move", id=mid, dx=0, dy=0.3)                                    # the north wall cannot keep both distances
        self.assertEqual(self.state(), before)
        self.assertEqual(self.p.revision, before[0])

    def test_findings_name_lost_and_independent_dimensions_and_change_nothing(self) -> None:
        room = self.room()
        free = self.dim((1000, 1000), (2000, 1000), orientation="horizontal")
        self.run_("model.delete", id=self.north)
        before = self.p.revision
        kinds = {(f["type"], f.get("dimension")) for f in DL.analyze(self.p)}
        self.assertIn(("invalid", room), kinds)
        self.assertIn(("independent", free), kinds)
        self.assertEqual(self.p.revision, before)

    # -- lost references -----------------------------------------------------------------------------------------------------------
    def test_deleting_an_element_makes_the_reference_lost_and_it_is_never_reattached_by_itself(self) -> None:
        room = self.room()
        self.run_("model.delete", id=self.north)
        info = self.info(room)
        self.assertEqual(info["kind"], "invalid")
        self.assertIn("\u26a0", next(e for e in self.p.drawing_data(self.plan)["entities"] if e["id"] == room)["text"])
        self.assertAlmostEqual(self.g(room)["p2"][1], 3875)                                    # it stays where it was
        replacement = self.wall(a=(0, 3875), b=(6000, 3875))                                   # a new wall exactly there is not silently adopted
        self.assertEqual(self.info(room)["kind"], "invalid")
        with self.assertRaises(Conflict):
            self.edit(room, 4000)
        self.run_("dimension.reassociate", drawing=self.plan, id=room, side=1, point=[3000, 3875 - 125 + 125])
        self.assertNotEqual(self.info(room)["kind"], "invalid")
        self.assertTrue(replacement)
        self.p.undo()
        self.assertEqual(self.info(room)["kind"], "invalid")

    # -- chains ----------------------------------------------------------------------------------------------------------------------------
    def test_a_chain_shares_its_references_and_an_overall_dimension_is_derived_from_the_ends(self) -> None:
        mid, out = self.chain(overall=True)
        a, b = (self.g(e) for e in out["segments"])
        self.assertEqual(a["p2"], b["p1"])
        self.assertEqual(len(set(tuple(self.g(e)["dimline_point"]) for e in out["segments"])), 1)       # one dimension line
        self.assertAlmostEqual(self.value(out["overall"]), 4000)
        self.run_("model.move", id=mid, dx=0, dy=0.5)
        self.assertAlmostEqual(self.value(out["segments"][0]), 2000)
        self.assertAlmostEqual(self.value(out["segments"][1]), 2000)
        self.assertAlmostEqual(self.value(out["overall"]), 4000)

    def test_editing_one_segment_of_a_chain_moves_only_what_that_segment_measures(self) -> None:
        mid, out = self.chain(overall=True)
        self.edit(out["segments"][0], 1000)                                                  # the middle wall comes closer to the south wall
        self.assertAlmostEqual(self.pos(mid)[1], 1.0)
        self.assertAlmostEqual(self.value(out["segments"][1]), 3000)
        self.assertAlmostEqual(self.value(out["overall"]), 4000)                             # the outer references did not move

    def test_references_can_be_added_removed_and_the_overall_toggled_in_one_undo_each(self) -> None:
        mid, out = self.chain()
        added = self.run_("dimension.chain_add", drawing=self.plan, chain=out["chain"], point=[3000, 3000])
        self.assertEqual(len(added["segments"]), 3)
        values = [self.value(e) for e in added["segments"]]
        self.assertAlmostEqual(sum(values), 4000)
        self.p.undo()
        self.assertEqual(len(DL._chain_members(self.p.drawing(self.plan), DL._dimensions(self.p.drawing(self.plan)))[out["chain"]]), 2)
        self.run_("dimension.chain_remove", drawing=self.plan, chain=out["chain"], ref=1)
        left = DL._chain_members(self.p.drawing(self.plan), DL._dimensions(self.p.drawing(self.plan)))[out["chain"]]
        self.assertEqual(len(left), 1)
        self.assertAlmostEqual(self.value(left[0][1]), 4000)
        with self.assertRaises(BadRequest):
            self.run_("dimension.chain_remove", drawing=self.plan, chain=out["chain"], ref=0)         # a chain keeps at least one dimension
        shown = self.run_("dimension.chain_overall", drawing=self.plan, chain=out["chain"], on=True)
        self.assertIsNotNone(shown["overall"])
        self.assertIsNone(self.run_("dimension.chain_overall", drawing=self.plan, chain=out["chain"], on=False)["overall"])

    def test_references_must_be_picked_in_order_along_the_chain(self) -> None:
        self.wall(a=(0, 1500), b=(6000, 1500))
        with self.assertRaises(BadRequest):
            self.run_("dimension.chain", drawing=self.plan, points=[[3000, 0], [3000, 1500], [3000, 1500]], dimline_point=[4000, 0], orientation="vertical")

    def test_equal_spacing_spaces_the_inner_references_equally_and_keeps_the_ends(self) -> None:
        mid, out = self.chain()
        self.run_("dimension.eq", drawing=self.plan, chain=out["chain"], on=True)
        values = [self.value(e) for e in out["segments"]]
        self.assertAlmostEqual(values[0], 2000)
        self.assertAlmostEqual(values[1], 2000)
        self.assertAlmostEqual(self.pos(mid)[1], 2.0)
        self.assertAlmostEqual(self.pos(self.south)[1], 0.0)
        self.assertAlmostEqual(self.pos(self.north)[1], 4.0)
        shown = next(e for e in self.p.drawing_data(self.plan)["entities"] if e["id"] == out["segments"][0])["text"]
        self.assertEqual(shown, "EQ")
        self.run_("model.move", id=self.north, dx=0, dy=1.0)                                  # the group stays equal when an end moves
        self.assertAlmostEqual(self.value(out["segments"][0]), self.value(out["segments"][1]))
        self.assertAlmostEqual(self.pos(mid)[1], 2.5)

    def test_equal_spacing_is_refused_when_a_segment_is_locked(self) -> None:
        mid, out = self.chain()
        self.run_("dimension.set", drawing=self.plan, id=out["segments"][0], locked=True)
        before = self.state()
        with self.assertRaises(BadRequest):
            self.run_("dimension.eq", drawing=self.plan, chain=out["chain"], on=True)
        self.assertEqual(self.state(), before)

    # -- persistence -----------------------------------------------------------------------------------------------------------------
    def test_everything_survives_save_and_reopen(self) -> None:
        room = self.room()
        self.run_("dimension.set", drawing=self.plan, id=room, locked=True, anchor=0)
        mid, out = self.chain(overall=True)
        with tempfile.TemporaryDirectory() as tmp:
            self.p.save(Path(tmp) / "x.spadra")
            q = Project.open(Path(tmp) / "x.spadra")
        info = DL.describe(q, self.plan, room)
        self.assertEqual((info["kind"], info["locked"], info["anchor"]), ("driving", True, 0))
        self.assertIsNotNone(DL.describe(q, self.plan, out["overall"])["chain"])
        q.execute("model.move", {"id": self.south, "dx": 0, "dy": -0.5})
        self.assertAlmostEqual(DL.describe(q, self.plan, room)["value"], 3750)

    def test_moving_the_dimension_line_moves_the_whole_chain_and_measures_the_same(self) -> None:
        mid, out = self.chain(overall=True)
        self.run_("dimension.move", drawing=self.plan, id=out["segments"][0], dx=300, dy=0)
        self.assertEqual({tuple(self.g(e)["dimline_point"]) for e in out["segments"]}, {(4300.0, 0.0)})
        self.assertAlmostEqual(self.value(out["segments"][0]), 1500)

    def test_a_grip_dragged_off_the_wall_lets_the_link_go_and_one_dropped_on_a_face_makes_it(self) -> None:
        room = self.room()
        self.run_("draw.set_geometry", drawing=self.plan, id=room, geometry={"p1": [3000, 800], "p2": [3000, 3875], "dimline_point": [3500, 2000]})
        self.assertEqual(self.info(room)["refs"][0]["kind"], "free")
        self.run_("draw.set_geometry", drawing=self.plan, id=room, geometry={"p1": [3000, 125], "p2": [3000, 3875], "dimline_point": [3500, 2000]})
        self.assertEqual(self.info(room)["refs"][0]["kind"], "face")


class Panel(Base):
    """The Properties rows, the routes the client calls, old projects, and the cases that must not be mistaken for each other."""

    def rows(self, eid):
        out = self.p.properties({"drawing": self.plan, "entity": eid})
        group = next(g for g in out["groups"] if g["title"] == "Associations")
        return {r.get("key") or r["label"]: r for r in group["rows"]}

    def test_the_properties_panel_shows_value_behaviour_lock_and_which_reference_stays(self) -> None:
        room = self.room()
        rows = self.rows(room)
        self.assertEqual(rows["dim_value"]["type"], "number")
        self.assertAlmostEqual(rows["dim_value"]["value"], 3750)
        self.assertEqual({rows[k]["value"] for k in ("dim_mode", "dim_locked", "dim_anchor")}, {"editable", "off", "auto"})
        self.assertIn("still", " ".join(str(r["value"]) for r in rows.values() if r["label"] == "Editing keeps"))
        self.assertEqual(rows["First reference"]["type"], "link")                       # follow it back to the wall

    def test_an_independent_dimension_shows_no_value_to_edit_and_a_reference_one_cannot_be_edited(self) -> None:
        free = self.dim((1000, 1000), (2000, 1000), orientation="horizontal")
        rows = self.rows(free)
        self.assertNotIn("dim_value", rows)
        self.assertIn("plain measurement", rows["Association"]["value"])
        room = self.room(mode="reference")
        rows = self.rows(room)
        self.assertNotIn("dim_value", rows)
        self.assertEqual(rows["dim_mode"]["value"], "reference")

    def test_a_chain_offers_its_overall_dimension_and_equal_spacing(self) -> None:
        mid, out = self.chain(overall=True)
        rows = self.rows(out["segments"][0])
        self.assertEqual(rows[f"dim_overall:{out['chain']}"]["value"], "on")
        self.assertEqual(rows[f"dim_eq:{out['chain']}"]["value"], "off")

    def test_dimensions_in_other_views_and_other_kinds_are_left_alone(self) -> None:
        circle_dim = self.p.drawing(self.plan).add_dimension_radial([1000, 1000], [1200, 1000])
        self.assertEqual(DL.describe(self.p, self.plan, circle_dim)["kind"], "unsupported")
        self.assertNotIn("Associations", [g["title"] for g in self.p.properties({"drawing": self.plan, "entity": circle_dim})["groups"]])
        self.assertEqual(DL.analyze(self.p), [])

    def test_an_old_project_s_dimensions_keep_working_without_the_new_settings(self) -> None:
        """A dimension saved before dimension settings existed carries only anchors in the first format; it must still follow the wall and now also be editable."""
        room = self.room()
        doc = self.p.drawing(self.plan)
        ent = doc.get(room)
        doc.update(room, metadata={k: v for k, v in ent["metadata"].items() if k != DL.DIM})            # as saved by the previous version
        self.assertEqual(self.info(room)["kind"], "editable")
        self.run_("model.set_property", id=self.north, key="thickness", value=300)
        self.assertAlmostEqual(self.value(room), 3725)
        self.edit(room, 4000)
        self.assertAlmostEqual(self.value(room), 4000)

    def test_an_element_hidden_from_this_plan_is_not_a_lost_reference(self) -> None:
        from unittest import mock
        room = self.room()
        with mock.patch.object(DL, "_frames", return_value={}):                                 # nothing of the model is shown in this plan
            DL.sync(self.p)
        anchors = DL._anchors_of(self.p.drawing(self.plan).get(room))
        self.assertFalse(any(a.get("lost") for a in anchors))
        self.assertEqual(self.info(room)["kind"], "editable")

    def test_a_chain_follows_a_reference_dragged_between_two_segments(self) -> None:
        mid, out = self.chain()
        first, second = out["segments"]
        g = dict(self.g(first))
        self.run_("draw.set_geometry", drawing=self.plan, id=first, geometry={"p1": g["p1"], "p2": [3000, 1800], "dimline_point": g["dimline_point"]})
        self.assertEqual(self.g(second)["p1"], [3000, 1800])                                    # the neighbour's reference moved with it
        self.assertEqual(self.info(first)["refs"][1]["kind"], "free")

    def test_a_picked_candidate_is_the_one_attached_and_the_point_sits_exactly_on_it(self) -> None:
        found = DL.candidates(self.p, self.plan, (3000, 125.4))
        axis = next(c for c in found if c["kind"] == "axis") if any(c["kind"] == "axis" for c in found) else None
        self.assertIsNone(axis)                                                                 # 125 mm from the axis: only the face is within reach
        room = self.dim((3000, 125.4), (3000, 3875), orientation="vertical", picks=[0, None])
        self.assertAlmostEqual(self.g(room)["p1"][1], 125)                                      # snapped onto the face, not left 0.4 mm away
        self.assertEqual(self.info(room)["refs"][0]["kind"], "face")


class Routes(ServerCase):
    def start(self):
        self.api.post("/api/project/new", {"name": "Dimensions", "unit": "mm"})
        tree = self.api.get("/api/project/tree")
        self.plan = tree["tree"]["sections"][0]["children"][1]["children"][0]["id"]
        self.level = tree["levels"][0]["id"]

    def test_probe_plan_and_analyze_are_read_only_and_the_commands_work_over_http(self) -> None:
        self.start()
        a = self.api
        south = a.cmd("model.add_wall", {"start": [0, 0], "end": [6000, 0], "level": self.level, "thickness": 250, "height": 3.2})["result"]["id"]
        north = a.cmd("model.add_wall", {"start": [0, 4000], "end": [6000, 4000], "level": self.level, "thickness": 250, "height": 3.2})["result"]["id"]
        room = a.cmd("draw.dimension", {"drawing": self.plan, "p1": [3000, 125], "p2": [3000, 3875], "dimline_point": [3500, 2000], "orientation": "vertical"})["result"]["id"]
        revision = a.get("/api/bootstrap")["project"]["revision"]
        found = a.post("/api/dimension/probe", {"view": self.plan, "point": [3000, 125]})["candidates"]
        self.assertEqual((found[0]["kind"], found[-1]["index"]), ("face", -1))
        plan = a.post("/api/dimension/plan", {"view": self.plan, "id": room, "value": 4000})
        self.assertTrue(plan["ok"])
        self.assertEqual(a.get("/api/dimension/analyze")["findings"], [])
        self.assertEqual(a.get("/api/bootstrap")["project"]["revision"], revision)               # none of the three changed anything
        data = a.get(f"/api/drawing/{self.plan}")
        shown = next(e for e in data["entities"] if e["id"] == room)
        self.assertEqual(shown["dim"]["kind"], "editable")
        a.cmd("dimension.set_value", {"drawing": self.plan, "id": room, "value": 4000})
        data = a.get(f"/api/drawing/{self.plan}")
        self.assertAlmostEqual(next(e for e in data["entities"] if e["id"] == room)["dim"]["value"], 4000)
        status, out = a.call("POST", "/api/dimension/plan", {"view": self.plan, "id": room, "value": "wide"})
        self.assertEqual((status, out["error"]["code"]), (400, "bad_request"))
        status, out = a.call("POST", "/api/dimension/probe", {"view": self.plan, "point": "here"})
        self.assertEqual(status, 400)
        self.assertTrue(south and north)


# ----------------------------------------------------------------------------------------------------
# dimension links
# Dimensions placed on wall faces follow those faces when the wall changes (a layer added, a thicker wall, a moved wall).
class DimensionLinks(Case):
    def setUp(self) -> None:
        super().setUp()
        self.south = self.wall(a=(0, 0), b=(6000, 0))
        self.north = self.wall(a=(0, 4000), b=(6000, 4000))
        self.plan = next(v["id"] for v in self.p.manifest["views"] if v.get("level_id") == self.l1)

    def dimension(self, a, b, at=(3500, 2000)):
        return self.run_("draw.dimension", drawing=self.plan, p1=list(a), p2=list(b), dimline_point=list(at))["id"]

    def geometry(self, eid):
        return self.p.drawing(self.plan).get(eid)["geometry"]

    def length(self, eid):
        g = self.geometry(eid)
        return math.dist(g["p1"], g["p2"])

    def test_a_dimension_between_two_wall_faces_follows_a_layer_added_to_a_wall(self) -> None:
        room = self.dimension((3000, 125), (3000, 3875))                      # the faces that look into the room
        self.assertAlmostEqual(self.length(room), 3750)
        self.run_("model.add_layer", id=self.south, side="left", thickness=50, material="Plasterboard")
        self.assertAlmostEqual(self.geometry(room)["p1"][1], 150)             # the wall's face moved by 25 mm, so did the dimension's point
        self.assertAlmostEqual(self.geometry(room)["p2"][1], 3875)            # the other wall did not change
        self.assertAlmostEqual(self.length(room), 3725)

    def test_undo_removes_a_dimension_that_was_linked_while_it_was_drawn(self) -> None:
        """Linking changes the plan the command itself edits: Undo must still take the whole dimension away (a later copy of that plan must not win)."""
        before = len(self.p.drawing(self.plan).as_dict()["entities"])
        room = self.dimension((3000, 125), (3000, 3875))
        self.assertIsNotNone(self.p.drawing(self.plan).get(room).get("metadata", {}).get("spadra:anchors"))
        self.p.undo()
        self.assertEqual(len(self.p.drawing(self.plan).as_dict()["entities"]), before)
        self.p.redo()
        self.assertEqual(len(self.p.drawing(self.plan).as_dict()["entities"]), before + 1)

    def test_the_dimension_line_keeps_its_place_and_one_undo_puts_wall_and_dimension_back(self) -> None:
        room = self.dimension((3000, 125), (3000, 3875), at=(3500, 2000))
        before = self.geometry(room)
        self.run_("model.add_layer", id=self.south, side="left", thickness=50, material="Plasterboard")
        self.assertAlmostEqual(self.geometry(room)["dimline_point"][1], 2000 + 25 / 2)    # moved by the average of what its points moved
        self.p.undo()
        self.assertEqual(self.geometry(room), before)
        self.p.redo()
        self.assertAlmostEqual(self.geometry(room)["p1"][1], 150)

    def test_it_also_follows_a_wall_made_thicker_and_a_wall_that_moves(self) -> None:
        room = self.dimension((3000, 125), (3000, 3875))
        self.run_("model.set_property", id=self.south, key="thickness", value=400)
        self.assertAlmostEqual(self.geometry(room)["p1"][1], 200)
        self.run_("model.set_property", id=self.north, key="thickness", value=300)
        self.assertAlmostEqual(self.geometry(room)["p2"][1], 4000 - 150)
        self.run_("model.move", id=self.north, dx=0, dy=0.5)      # metres
        self.assertAlmostEqual(self.geometry(room)["p2"][1], 4500 - 150)
        self.assertAlmostEqual(self.length(room), 4500 - 150 - 200)

    def test_a_dimension_drawn_before_this_existed_is_linked_at_the_next_model_change(self) -> None:
        doc = self.p.drawing(self.plan)
        old = doc.add_dimension_aligned((3000, 125), (3000, 3875), (3500, 2000))           # bypasses the command that links
        self.assertIsNone(doc.get(old).get("metadata", {}).get("spadra:anchors"))
        self.run_("model.add_layer", id=self.south, side="left", thickness=50, material="Plasterboard")
        self.assertAlmostEqual(self.geometry(old)["p1"][1], 150)

    def test_points_that_are_not_on_a_wall_are_left_alone_and_the_axis_is_a_face_too(self) -> None:
        free = self.dimension((1000, 1000), (2000, 1000), at=(1500, 1300))
        centre = self.dimension((1000, 0), (1000, 4000), at=(1200, 2000))                  # centre line to centre line
        self.run_("model.add_layer", id=self.south, side="left", thickness=50, material="Plasterboard")
        self.run_("model.set_property", id=self.north, key="thickness", value=500)
        self.assertEqual((self.geometry(free)["p1"], self.geometry(free)["p2"]), ([1000, 1000], [2000, 1000]))
        self.assertEqual((self.geometry(centre)["p1"], self.geometry(centre)["p2"]), ([1000, 0], [1000, 4000]))

    def test_dragging_a_point_off_the_wall_lets_the_link_go(self) -> None:
        room = self.dimension((3000, 125), (3000, 3875))
        g = self.geometry(room)
        self.run_("draw.set_geometry", drawing=self.plan, id=room, geometry={"p1": [3000, 800], "p2": g["p2"], "dimline_point": g["dimline_point"]})
        self.run_("model.add_layer", id=self.south, side="left", thickness=50, material="Plasterboard")
        self.assertEqual(self.geometry(room)["p1"], [3000, 800])

    def test_a_deleted_wall_leaves_the_dimension_where_it_was(self) -> None:
        room = self.dimension((3000, 125), (3000, 3875))
        self.run_("model.delete", id=self.south)
        self.assertEqual(self.geometry(room)["p1"], [3000, 125])


# ----------------------------------------------------------------------------------------------------
# drawing constraints
# Geometric constraints in SPADRA drawings: analysis, preview-free solve as one undoable command, and refusal of unsolvable systems.
class Constraints(unittest.TestCase):
    def setUp(self):
        self.p = Project.create("C")
        self.view = next(iter(self.p.drawings))                                   # the project's first drawing view
        self.doc = self.p.drawing(self.view)

    def x(self, op, **kw):
        return self.p.execute(op, {"drawing": self.view, **kw})["result"]

    def test_analyze_then_solve_then_undo(self):
        a = self.x("draw.line", start=[0, 0], end=[4000, 300])["id"]
        b = self.x("draw.line", start=[0, 1000], end=[4000, 1500])["id"]
        cons = [{"kind": "horizontal", "entities": [a]}, {"kind": "parallel", "entities": [a, b]}]
        self.x("draw.constraints_set", constraints=cons)
        rep = self.p.drawing(self.view).analyze_constraints()
        self.assertEqual((rep["unresolved"], rep["status"]), ([], "under_constrained"))
        self.assertGreater(rep["dof"], 0)
        before = self.p.drawing(self.view).get(a)["geometry"]
        r = self.x("draw.constraints_solve")
        self.assertTrue(r["converged"] and a in r["moved"])
        g = self.p.drawing(self.view).get(a)["geometry"]
        self.assertAlmostEqual(g["start"][1], g["end"][1], places=7)
        self.p.undo()
        self.assertEqual(self.p.drawing(self.view).get(a)["geometry"], before)

    def test_an_unsolvable_system_is_refused_and_nothing_moves(self):
        a = self.x("draw.line", start=[0, 0], end=[4000, 300])["id"]
        cons = [{"kind": "horizontal", "entities": [a]}, {"kind": "vertical", "entities": [a]}]
        rev = self.p.revision
        before = self.p.drawing(self.view).get(a)["geometry"]
        with self.assertRaises(Exception):
            self.x("draw.constraints_solve", constraints=cons)
        self.assertEqual((self.p.revision, self.p.drawing(self.view).get(a)["geometry"]), (rev, before))
        rep = self.p.drawing(self.view).analyze_constraints(cons)
        self.assertEqual(rep["status"], "conflicting")
        self.assertEqual(rep["degenerate"], [a])                                  # it can only be "solved" by collapsing the line to a point


if __name__ == "__main__":
    unittest.main()
