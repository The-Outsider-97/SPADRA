"""Scan-to-BIM topology on real plans (the shape ``reconstruct.run`` returns) and a real project: walls that nearly meet are joined within a bound, rooms are found as the faces
of the wall graph, a gap is *proposed* as an inferred wall and built only when accepted. Nothing is mocked; the last tests build the result into a SPADRA project."""
from __future__ import annotations

import json
import math
import unittest

from applications.SPADRA import elements as E
from applications.SPADRA import recon_topology as RT
from applications.SPADRA.project import Project
from applications.tools.errors import BadRequest


def wall(wid, a, b, t=200.0, conf=0.9, openings=None):
    return {"id": wid, "start": list(a), "end": list(b), "thickness_mm": t, "length_mm": math.dist(a, b), "openings": openings or [], "confidence": conf, "evidence": {}}


def plan(*walls, spaces=()):
    return {"version": "spadra.reconstruction.v1", "walls": list(walls), "spaces": list(spaces)}


def box(x0=0, y0=0, x1=6000, y1=4000, prefix="w"):
    return [wall(f"{prefix}0", (x0, y0), (x1, y0)), wall(f"{prefix}1", (x1, y0), (x1, y1)), wall(f"{prefix}2", (x1, y1), (x0, y1)), wall(f"{prefix}3", (x0, y1), (x0, y0))]


def by_id(result, wid):
    return next(w for w in result["model"]["walls"] if w["id"] == wid)


class Joining(unittest.TestCase):
    def test_joining(self):
        with self.subTest("a closed rectangle is one observed room and nothing changes"):
            r = RT.analyse(plan(*box()))
            t = r["topology"]
            self.assertEqual(len(t["rooms"]), 1)
            self.assertAlmostEqual(t["rooms"][0]["area_m2"], 24.0, places=6)
            self.assertEqual((t["rooms"][0]["state"], t["walls"]["observed"], t["walls"]["reconstructed"], t["free_ends"], t["nothing_invented"]), ("observed", 4, 0, [], True))
            self.assertEqual(r["model"]["walls"][0]["start"], [0.0, 0.0])
        with self.subTest("walls that stop short or run past are joined within the bound"):
            ws = box()
            ws[0]["end"] = [5970, 0]                                           # 30 mm short of the right wall
            ws[2]["end"] = [-40, 4000]                                         # 40 mm past the left wall
            r = RT.analyse(plan(*ws))
            t = r["topology"]
            self.assertEqual(len(t["rooms"]), 1)
            self.assertAlmostEqual(t["rooms"][0]["area_m2"], 24.0, places=6)
            self.assertEqual(by_id(r, "w0")["end"], [6000.0, 0.0])
            self.assertEqual(by_id(r, "w2")["end"], [0.0, 4000.0])
            self.assertEqual(by_id(r, "w0")["evidence"]["topology"]["state"], "reconstructed")
            self.assertLessEqual(by_id(r, "w0")["evidence"]["topology"]["moved_max_mm"], RT.DEFAULTS["max_move_mm"])
            self.assertEqual(by_id(r, "w1")["evidence"]["topology"]["state"], "observed")        # the wall that did not need to move says so
        with self.subTest("a wall never changes direction when it is joined"):
            ws = box()
            ws[1]["start"] = [6000, 20]
            r = RT.analyse(plan(*ws))
            w = by_id(r, "w1")
            self.assertEqual(w["start"][0], w["end"][0])                                      # still exactly vertical
        with self.subTest("a gap larger than the bound is not forced"):
            ws = box()
            ws[0]["end"] = [5600, 0]                                           # 400 mm gap: beyond max_move_mm
            r = RT.analyse(plan(*ws))
            t = r["topology"]
            self.assertEqual(by_id(r, "w0")["end"], [5600.0, 0.0])
            self.assertEqual(t["rooms"], [])
            self.assertTrue({"wall": "w0", "end": "end"} in [{k: f[k] for k in ("wall", "end")} for f in t["free_ends"]])
            self.assertEqual(sum(1 for d in r["diagnostics"] if d["code"] == "topology.free_end"), len(t["free_ends"]))
        with self.subTest("near axis walls become exactly axis aligned and oblique ones do not"):
            ws = box()
            ws[0]["end"] = [6000, 80]                                          # 0.76 degrees off
            r = RT.analyse(plan(*ws))
            self.assertEqual(by_id(r, "w0")["start"][1], by_id(r, "w0")["end"][1])
            oblique = wall("o", (0, 0), (6000, 400))                           # 3.8 degrees: a genuinely oblique wall
            r = RT.analyse(plan(oblique))
            self.assertNotEqual(by_id(r, "o")["start"][1], by_id(r, "o")["end"][1])
        with self.subTest("a wall drawn twice is merged and its openings survive"):
            a = wall("a", (0, 0), (4000, 0), openings=[{"id": "a.o0", "kind": "door", "offset_mm": 1000.0, "width_mm": 900.0, "confidence": 0.8, "evidence": {}}])
            b = wall("b", (3000, 10), (8000, 10), openings=[{"id": "b.o0", "kind": "window", "offset_mm": 3500.0, "width_mm": 1200.0, "confidence": 0.8, "evidence": {}}])
            r = RT.analyse(plan(a, b))
            self.assertEqual(len(r["model"]["walls"]), 1)
            w = r["model"]["walls"][0]
            self.assertEqual(w["evidence"]["topology"]["merged_from"], ["b"])
            self.assertAlmostEqual(w["length_mm"], 8000.0, places=3)
            offs = sorted((o["id"], round(o["offset_mm"], 1)) for o in w["openings"])
            self.assertEqual(offs, [("a.o0", 1000.0), ("b.o0", 6500.0)])
        with self.subTest("an opening keeps its place in the world when the wall start moves"):
            ws = box()
            ws[0] = wall("w0", (30, 0), (6000, 0), openings=[{"id": "d", "kind": "door", "offset_mm": 1000.0, "width_mm": 900.0, "confidence": 0.8, "evidence": {}}])
            r = RT.analyse(plan(*ws))
            self.assertEqual(by_id(r, "w0")["start"], [0.0, 0.0])
            self.assertAlmostEqual(by_id(r, "w0")["openings"][0]["offset_mm"], 1030.0, places=3)
        with self.subTest("an interior partition makes a t junction and two rooms"):
            r = RT.analyse(plan(*box(), wall("p", (3000, 20), (3000, 4000))))
            t = r["topology"]
            self.assertIn("T", {j["kind"] for j in t["junctions"]})
            self.assertEqual(len(t["rooms"]), 2)
            self.assertAlmostEqual(sum(x["area_m2"] for x in t["rooms"]), 24.0, places=6)

    def test_matching_rooms_to_the_raster_spaces(self):
        space = {"id": "r0", "polygon": [[100, 100], [5900, 100], [5900, 3900], [100, 3900]], "area_m2": 22.0, "confidence": 0.8}
        r = RT.analyse(plan(*box(), spaces=[space]))
        room = r["topology"]["rooms"][0]
        self.assertEqual(room["matches_space"], "r0")
        self.assertAlmostEqual(room["area_ratio_to_space"], 24.0 / 22.0, places=3)


class Closures(unittest.TestCase):
    def open_box(self):
        ws = box(0, 0, 4000, 3000)
        ws[2]["start"] = [3600, 3000]                                      # the top wall stops 400 mm short of the right wall: a gap, not a joint
        return ws

    def test_closures(self):
        with self.subTest("a gap is proposed as an inferred wall and not added until accepted"):
            r = RT.analyse(plan(*self.open_box()))
            t = r["topology"]
            self.assertEqual(t["rooms"], [])
            self.assertEqual(len(r["model"]["walls"]), 4)                                     # nothing invented
            self.assertTrue(t["nothing_invented"])
            self.assertEqual(len(t["closures"]), 1)
            c = t["closures"][0]
            self.assertAlmostEqual(c["length_mm"], 400.0, places=3)
            self.assertEqual((c["state"], c["proposed"], c["accepted"]), ("inferred", True, False))
            self.assertEqual(len(t["rooms_if_proposal_accepted"]), 1)
            self.assertEqual(t["rooms_if_proposal_accepted"][0]["state"], "inferred")
            self.assertEqual(t["rooms_if_proposal_accepted"][0]["needs"], [c["id"]])
        with self.subTest("an accepted closure becomes an inferred wall and closes the room"):
            first = RT.analyse(plan(*self.open_box()))
            cid = first["topology"]["closures"][0]["id"]
            r = RT.analyse(plan(*self.open_box()), accept=[cid])
            self.assertEqual(len(r["model"]["walls"]), 5)
            inferred = next(w for w in r["model"]["walls"] if w["id"].startswith("i-"))
            self.assertEqual(inferred["evidence"]["topology"]["state"], "inferred")
            self.assertLess(inferred["confidence"], 0.5)                                       # evidence-based, never above half of what its neighbours had
            room = r["topology"]["rooms"][0]
            self.assertEqual(room["state"], "inferred")
            self.assertAlmostEqual(room["area_m2"], 12.0, places=6)
            self.assertFalse(r["topology"]["nothing_invented"])
        with self.subTest("only closures that close something are proposed"):
            stub = wall("stub", (3000, 3000), (3000, 3500))                                    # a free-standing stub outside the room: nothing to close
            r = RT.analyse(plan(*box(0, 0, 4000, 3000), stub))
            t = r["topology"]
            self.assertEqual(t["proposal"]["chosen"], [])
            self.assertIn({"wall": "stub", "end": "end"}, [{k: f[k] for k in ("wall", "end")} for f in t["free_ends"]])
        with self.subTest("the selection is exact for few candidates and says so"):
            a, b = self.open_box(), box(10000, 0, 14000, 3000, "v")
            b[2]["start"] = [13600, 3000]
            r = RT.analyse(plan(*a, *b))
            p = r["topology"]["proposal"]
            self.assertEqual((p["method"], p["optimal"], len(p["chosen"])), ("exhaustive", True, 2))
            self.assertIn("MILP", p["justification"])
        with self.subTest("the greedy fallback is deterministic and not claimed optimal"):
            a, b = self.open_box(), box(10000, 0, 14000, 3000, "v")
            b[2]["start"] = [13600, 3000]
            exact = RT.analyse(plan(*a, *b))["topology"]["proposal"]
            greedy = RT.analyse(plan(*a, *b), {"exhaustive_limit": 0})["topology"]["proposal"]
            self.assertEqual((greedy["method"], greedy["optimal"]), ("greedy", False))
            self.assertEqual(sorted(greedy["chosen"]), sorted(exact["chosen"]))
            self.assertIn("not guaranteed optimal", greedy["note"])
        with self.subTest("a gap longer than the closure limit is not offered"):
            ws = box(0, 0, 4000, 3000)
            ws[2]["start"] = [2500, 3000]                                       # 1500 mm gap, limit 1200
            r = RT.analyse(plan(*ws))
            self.assertEqual(r["topology"]["closures"], [])
            far = RT.analyse(plan(*ws), {"closure_gap_mm": 2000})
            self.assertEqual(len(far["topology"]["closures"]), 1)


class Refusals(unittest.TestCase):
    def test_refusals_input(self):
        with self.subTest("bad input is refused or flagged never guessed"):
            bad = wall("bad", (0, 0), (float("nan"), 0))
            r = RT.analyse(plan(*box(), bad))
            self.assertEqual([x["id"] for x in r["topology"]["walls"]["invalid"]], ["bad"])
            self.assertFalse(r["ok"])
            self.assertEqual(len(r["topology"]["rooms"]), 1)                                   # the usable walls are still analysed
            for call in (lambda: RT.analyse(plan(*box()), {"nope": 1}), lambda: RT.analyse(plan(*box()), {"snap_mm": 999}), lambda: RT.analyse(plan(*box()), {"snap_mm": 400, "max_move_mm": 100}),
                         lambda: RT.analyse(plan(*box()), accept=["c99"]), lambda: RT.analyse({"walls": "x"}), lambda: RT.analyse(plan(box()[0], box()[0]))):
                with self.assertRaises(BadRequest):
                    call()
        with self.subTest("the result does not depend on the order of the input"):
            ws = box()
            ws[0]["end"] = [5970, 0]
            a = RT.analyse(plan(*ws))
            b = RT.analyse(plan(*reversed(ws)))
            self.assertEqual(json.dumps(a, sort_keys=True), json.dumps(b, sort_keys=True))
            self.assertEqual(json.dumps(a, sort_keys=True), json.dumps(RT.analyse(plan(*ws)), sort_keys=True))
        with self.subTest("the input plan is not modified"):
            p = plan(*box())
            before = json.dumps(p, sort_keys=True)
            RT.analyse(p)
            self.assertEqual(json.dumps(p, sort_keys=True), before)


class ClosuresMeetTheEndsTheyLandOn(unittest.TestCase):
    """An accepted closing wall that lands exactly on another wall's free end meets it: that end is no longer reported as open (it used to be, because only the end the closure
    *started* from was cleared)."""

    def setUp(self):
        ws = box(0, 0, 4000, 3000)
        ws[2]["start"] = [3600, 3000]                                       # the top wall stops 400 mm short of the right wall's top end
        self.ws = ws

    def free(self, r):
        return sorted((f["wall"], f["end"]) for f in r["topology"]["free_ends"])

    def test_before_acceptance_both_ends_of_the_gap_are_free(self):
        r = RT.analyse(plan(*self.ws))
        self.assertEqual(self.free(r), [("w1", "end"), ("w2", "start")])

    def test_after_acceptance_the_end_it_lands_on_is_met_too(self):
        first = RT.analyse(plan(*self.ws))
        cid = first["topology"]["closures"][0]["id"]
        r = RT.analyse(plan(*self.ws), accept=[cid])
        self.assertEqual(self.free(r), [])
        self.assertEqual(sum(1 for d in r["diagnostics"] if d["code"] == "topology.free_end"), 0)
        self.assertEqual(len(r["topology"]["rooms"]), 1)
        self.assertEqual(r["topology"]["rooms"][0]["state"], "inferred")                   # the room exists only because of the accepted wall

    def test_an_end_the_closure_does_not_reach_stays_open(self):
        ws = box(0, 0, 4000, 3000)
        ws[2]["start"] = [3600, 3000]
        ws.append(wall("stub", (1000, 1000), (1500, 1000)))                                 # unrelated, free at both ends
        r = RT.analyse(plan(*ws), accept=[RT.analyse(plan(*ws))["topology"]["closures"][0]["id"]])
        self.assertEqual([f for f in self.free(r)], [("stub", "end"), ("stub", "start")])


class Building(unittest.TestCase):
    def test_the_result_builds_into_a_project_with_its_state_recorded(self):
        ws = box(0, 0, 4000, 3000)
        ws[2]["start"] = [3600, 3000]
        cid = RT.analyse(plan(*ws))["topology"]["closures"][0]["id"]
        p = Project.create("recon", unit="mm")
        plain = p.execute("reconstruct.build", {"model": RT.analyse(plan(*ws))["model"], "min_confidence": 0.0})["result"]
        self.assertEqual(len(plain["walls"]), 4)                                            # without acceptance nothing is invented in the model
        q = Project.create("recon2", unit="mm")
        made = q.execute("reconstruct.build", {"model": RT.analyse(plan(*ws), accept=[cid])["model"], "min_confidence": 0.0})["result"]
        self.assertEqual(len(made["walls"]), 5)
        inferred = made["walls"][f"i-{cid}"]
        recon = E.meta_of(q, inferred)["spadra"]["recon"] if "spadra" in E.meta_of(q, inferred) else E.m(E.meta_of(q, inferred), "recon")
        self.assertEqual(recon["evidence"]["topology"]["state"], "inferred")
        observed = E.m(E.meta_of(q, made["walls"]["w0"]), "recon")
        self.assertEqual(observed["evidence"]["topology"]["state"], "observed")
        right = E.m(E.meta_of(q, made["walls"]["w1"]), "recon")                              # its top end met nothing before the closure was accepted ...
        before = E.m(E.meta_of(p, plain["walls"]["w1"]), "recon")
        self.assertEqual(before["evidence"]["topology"]["state"], "unresolved_end")
        self.assertEqual(right["evidence"]["topology"]["state"], "observed")                 # ... and is met once the accepted closing wall lands on it

    def test_min_confidence_skips_inferred_walls_unless_the_person_lowers_it(self):
        ws = box(0, 0, 4000, 3000)
        ws[2]["start"] = [3600, 3000]
        cid = RT.analyse(plan(*ws))["topology"]["closures"][0]["id"]
        model = RT.analyse(plan(*ws), accept=[cid])["model"]
        p = Project.create("recon3", unit="mm")
        made = p.execute("reconstruct.build", {"model": model, "min_confidence": 0.6})["result"]
        self.assertEqual(len(made["walls"]), 4)
        self.assertEqual([s["id"] for s in made["skipped"]], [f"i-{cid}"])


if __name__ == "__main__":
    unittest.main()
