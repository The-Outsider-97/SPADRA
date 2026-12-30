"""What has to be true before a simulation, step by step; what bodies do to each other; and the labelled mesh. No test here expects a strength, a safety factor or a pass for physics: SPADRA has no
solver, and saying otherwise would be the defect."""
from __future__ import annotations

import json
import math
import random
import unittest

from applications.SPADRA.modeller import readiness as RD
from applications.SPADRA.modeller.errors import ModellerError, ModellerNotFound
from applications.SPADRA.modeller.model import Model
from applications.SPADRA.modeller.session import Session
from applications.SPADRA.tests.harness import ServerCase


def session(unit: str = "mm") -> Session:
    return Session(Model("t", unit))


def make(S: Session, kind: str, position=(0, 0, 0), **args) -> str:
    return S.run("create_primitive", {"kind": kind, "args": args, "position": list(position)})["result"]["body"]


def boolean(S: Session, a: str, b: str, how: str = "subtract") -> None:
    S.run("add_modifier", {"body": a, "kind": "boolean", "args": {"operation": how, "operand": b}})


def ready(S: Session, body: str, **spec) -> tuple[dict, dict]:
    r = S.run("readiness", {"body": body, **({"spec": spec} if spec else {})})["result"]
    return r, {s["stage"]: s for s in r["stages"]}


def plate() -> tuple[Session, str, str]:
    S = session()
    a = make(S, "box", width=100, depth=60, height=20)
    b = make(S, "cylinder", (20, 0, -5), radius=5, height=40, segments=16)
    boolean(S, a, b)
    return S, a, b


class Steps(unittest.TestCase):
    ORDER = ["specification", "operations", "solid", "mesh", "boundaries", "simulation", "provenance"]

    def test_steps(self):
        with self.subTest("a good part passes the geometry steps and is still not simulated"):
            S, a, b = plate()
            r, s = ready(S, a, unit="mm", element_size=4, material={"youngs_modulus_gpa": 210, "poissons_ratio": 0.3},
                         boundaries=[{"name": "clamp", "kind": "support", "faces": ["f-x:0:0"]}, {"name": "pin", "kind": "load", "faces": [b + ":side"]}])
            self.assertEqual([x["stage"] for x in r["stages"]], self.ORDER)
            self.assertEqual([s[k]["state"] for k in self.ORDER], ["passed", "passed", "passed", "passed", "passed", "not_assessed", "passed"])
            self.assertTrue(r["mesh_ready"] and r["analysis_defined"])
            self.assertIsNone(r["structural_verdict"])
            self.assertEqual(s["simulation"]["solver"], {"available": False, "reached": False, "engine": None})
            self.assertEqual(s["boundaries"]["assignments"][1]["faces"], 16, "a round surface is named once, not chord by chord")
        with self.subTest("no answer holds a safety factor a stress or a verdict"):
            S, a, _ = plate()
            said = json.dumps(ready(S, a)[0]).lower()
            for word in ("safety_factor", "safety factor", "stress", "utilisation", "utilization", '"safe"'):
                self.assertNotIn(word, said)
        with self.subTest("checking changes nothing"):
            S, a, _ = plate()
            d, rev = S.model.digest(), S.model.d["revision"]
            ready(S, a, element_size=1)
            S.run("interference", {})
            S.run("labelled_mesh", {"body": a})
            self.assertEqual((S.model.digest(), S.model.d["revision"]), (d, rev))
        with self.subTest("a wrong specification fails there and does not hide the geometry"):
            S, a, _ = plate()
            for spec in ({"element_size": 0}, {"element_size": -3}, {"element_size": float("nan")}, {"element_size": "small"}, {"element_size": True}, {"unit": "m"}, {"colour": "red"}, {"material": "steel"},
                         {"material": {"youngs_modulus_gpa": -1, "poissons_ratio": 0.3}}, {"material": {"youngs_modulus_gpa": 210, "poissons_ratio": 0.5}}, {"material": {"youngs_modulus_gpa": 210}}):
                with self.subTest(spec=spec):
                    r, s = ready(S, a, **spec)
                    self.assertEqual(s["specification"]["state"], "failed")
                    self.assertEqual(s["solid"]["state"], "passed")
                    self.assertFalse(r["mesh_ready"] or r["analysis_defined"])
        with self.subTest("an open surface stops at the solid and the steps after it wait"):
            S = session()
            a = S.run("create_mesh", {"vertices": [[0, 0, 0], [10, 0, 0], [10, 10, 0], [0, 10, 0]], "faces": [[0, 1, 2, 3]]})["result"]["body"]
            r, s = ready(S, a)
            self.assertEqual((s["solid"]["state"], s["mesh"]["state"]), ("failed", "blocked"))
            self.assertFalse(r["mesh_ready"])
        with self.subTest("needle edges and loose pieces are remarks with numbers"):
            S = session()
            wedge = S.run("create_mesh", {"vertices": [[0, 0, 0], [100, 0, 0], [100, 0, 2], [0, 50, 0], [100, 50, 0], [100, 50, 2]], "faces": [[0, 1, 2], [3, 5, 4], [0, 3, 4, 1], [1, 4, 5, 2], [0, 2, 5, 3]]})["result"]["body"]
            _, s = ready(S, wedge)
            self.assertEqual(s["mesh"]["state"], "warning")
            self.assertAlmostEqual(s["mesh"]["sharpest_material_angle"], math.degrees(math.atan(0.02)), places=4)
            a = make(S, "box", (0, 200, 0), width=10, depth=10, height=10)
            boolean(S, a, make(S, "box", (50, 200, 0), width=10, depth=10, height=10), "union")
            _, s = ready(S, a)
            self.assertEqual((s["mesh"]["pieces"], s["mesh"]["cavities"], s["mesh"]["state"]), (2, 0, "warning"))
        with self.subTest("a cavity is a cavity and not a second piece"):
            S = session()
            a = make(S, "box", width=30, depth=30, height=30)
            boolean(S, a, make(S, "box", (0, 0, 10), width=10, depth=10, height=10))
            _, s = ready(S, a)
            self.assertEqual((s["mesh"]["pieces"], s["mesh"]["cavities"], s["mesh"]["state"]), (1, 1, "passed"))
        with self.subTest("elements coarser than the part s edges are pointed out"):
            S, a, _ = plate()
            self.assertEqual(ready(S, a, element_size=2)[1]["mesh"]["state"], "passed")
            coarse = ready(S, a, element_size=45)[1]["mesh"]
            self.assertEqual(coarse["state"], "warning")
            self.assertIn("shorter than the element size", coarse["message"])

    def test_steps_2(self):
        with self.subTest("a switched off step is mentioned"):
            S, a, _ = plate()
            m = S.model.body(a)["stack"][0]
            S.run("edit_modifier", {"modifier": m, "enabled": False})
            self.assertEqual(ready(S, a)[1]["operations"]["state"], "warning")
        with self.subTest("the same part has the same mesh fingerprint and a changed part another"):
            S, a, _ = plate()
            one, two = (ready(S, a)[1]["provenance"]["mesh_sha256"] for _ in range(2))
            S.run("set_dimension", {"body": a, "name": "width", "value": 101})
            self.assertEqual(one, two)
            self.assertNotEqual(ready(S, a)[1]["provenance"]["mesh_sha256"], one)


class Boundaries(unittest.TestCase):
    def state(self, boundaries, S=None, a=None):
        if S is None:
            S, a, _ = plate()
        return ready(S, a, boundaries=boundaries)[1]["boundaries"]

    def test_boundaries(self):
        with self.subTest("missing double and malformed assignments fail with the reason"):
            ok = {"name": "clamp", "kind": "support", "faces": ["f-x:0:0"]}
            for extra, why in (({"name": "pull", "kind": "load", "faces": ["f+q:0:0"]}, "do not exist"), ({"name": "pull", "kind": "load", "faces": ["f-x:0:0"]}, "both claim"), ({"name": "pull", "kind": "wind", "faces": ["f+x:0:0"]}, "support or load"),
                               ({"name": "pull", "kind": "load", "faces": []}, "needs"), ({"name": "pull", "kind": "load", "faces": [7]}, "do not exist"), ("pull", "needs"), ({"name": "pull", "kind": "load", "faces": [{"reference": "r99"}]}, "do not exist")):
                with self.subTest(extra=extra):
                    s = self.state([ok, extra])
                    self.assertEqual(s["state"], "failed")
                    self.assertIn(why, s["message"])
            self.assertEqual(self.state("everywhere")["state"], "failed")
            self.assertEqual(self.state([ok])["state"], "warning", "a support without a load is not an analysis")
            self.assertEqual(self.state(None)["state"], "not_requested")
        with self.subTest("a support on a reference follows the face and fails when the face is gone"):
            S, a, _ = plate()
            r = S.run("make_reference", {"body": a, "kind": "face", "element": "f+z:0:0"})["result"]["reference"]
            both = [{"name": "top", "kind": "support", "faces": [{"reference": r}]}, {"name": "pull", "kind": "load", "faces": ["f+x:0:0"]}]
            self.assertEqual(self.state(both, S, a)["state"], "passed")
            S.run("set_dimension", {"body": a, "name": "height", "value": 25})
            self.assertEqual(self.state(both, S, a)["state"], "passed")
            boolean(S, a, make(S, "box", (0, 0, 15), width=300, depth=300, height=50))
            self.assertEqual(self.state(both, S, a)["state"], "failed")


class Clashes(unittest.TestCase):
    def test_overlap_contact_gap_and_nothing(self):
        for x, clearance, state, volume, gap in ((8, 0, "overlap", 200.0, 0.0), (10, 0, "touching", 0.0, 0.0), (10.5, 1.0, "too_close", 0.0, 0.5), (10.5, 0.2, None, None, None), (300, 0, None, None, None)):
            with self.subTest(x=x, clearance=clearance):
                S = session()
                make(S, "box", width=10, depth=10, height=10)
                make(S, "box", (x, 0, 0), width=10, depth=10, height=10)
                r = S.run("interference", {"clearance": clearance})["result"]
                if state is None:
                    self.assertEqual((r["pairs"], r["ruled_out"], r["clear"]), ([], 1, True))
                    continue
                p = r["pairs"][0]
                self.assertEqual(p["state"], state)
                self.assertAlmostEqual(p["shared_volume"], volume, places=6)
                self.assertAlmostEqual(p["distance"], gap, places=9)
                self.assertEqual(r["clear"], state == "touching")

    def test_clashes(self):
        with self.subTest("a pin in its hole and a box in a box are told apart"):
            S = session()
            a = make(S, "box", width=100, depth=60, height=20)
            boolean(S, a, make(S, "cylinder", (20, 0, -5), radius=6, height=40, segments=32))
            S.run("set_object", {"object": S.model.d["bodies"][list(S.model.d["bodies"])[1]]["object"], "visible": False})
            make(S, "cylinder", (20, 0, -5), radius=5, height=40, segments=32)
            r = S.run("interference", {"clearance": 0.5})["result"]
            self.assertTrue(r["clear"], r["pairs"])                             # the boxes overlap; the solids do not
            make(S, "box", (-20, 0, 5), width=4, depth=4, height=4)               # wholly inside: no surfaces cross
            r = S.run("interference", {})["result"]
            self.assertEqual([p["state"] for p in r["pairs"]], ["overlap"])
            self.assertAlmostEqual(r["pairs"][0]["shared_volume"], 64.0, places=6)
        with self.subTest("an open surface can cross but has no shared volume"):
            S = session()
            make(S, "box", width=10, depth=10, height=10)
            S.run("create_mesh", {"vertices": [[-20, -20, 5], [20, -20, 5], [20, 20, 5], [-20, 20, 5]], "faces": [[0, 1, 2, 3]]})
            p = S.run("interference", {})["result"]["pairs"][0]
            self.assertEqual((p["state"], p["shared_volume"]), ("crossing", None))
        with self.subTest("bad requests are refused"):
            S, a, b = plate()
            for args in ({"clearance": -1}, {"clearance": "wide"}, {"clearance": float("inf")}, {"clearance": True}, {"bodies": [a]}, {"bodies": "all"}, {"bodies": [a, "b99"]}, {"bodies": [a, a]}):
                with self.subTest(args=args), self.assertRaises((ModellerError, ModellerNotFound)):
                    S.run("interference", args)

    def test_random_boxes_agree_with_the_exact_answer(self):
        rng = random.Random(3)
        S = session()
        boxes = []
        for _ in range(14):
            c, s = [rng.uniform(-40, 40) for _ in range(3)], [rng.uniform(5, 30) for _ in range(3)]
            boxes.append((make(S, "box", c, width=s[0], depth=s[1], height=s[2]), c, s))
        got = {frozenset((p["a"], p["b"])): p["shared_volume"] for p in S.run("interference", {})["result"]["pairs"] if p["state"] == "overlap"}
        want = {}
        for i, (a, ca, sa) in enumerate(boxes):
            for b, cb, sb in boxes[i + 1:]:
                lo = [max(ca[k] - (sa[k] / 2 if k < 2 else 0), cb[k] - (sb[k] / 2 if k < 2 else 0)) for k in range(3)]
                hi = [min(ca[k] + (sa[k] / 2 if k < 2 else sa[k]), cb[k] + (sb[k] / 2 if k < 2 else sb[k])) for k in range(3)]
                v = math.prod(max(0.0, h - l) for l, h in zip(lo, hi))
                if v > 0:
                    want[frozenset((a, b))] = v
        self.assertEqual(set(got), set(want))
        for k, v in want.items():
            self.assertAlmostEqual(got[k], v, delta=1e-6 * max(1.0, v))

    def test_what_cannot_be_measured_is_listed_and_never_clear(self):
        from unittest import mock
        S = session()
        make(S, "box", width=10, depth=10, height=10)
        make(S, "box", (5, 0, 0), width=10, depth=10, height=10)
        with mock.patch.object(RD, "MAX_MEASURED", 0):
            r = S.run("interference", {})["result"]
        self.assertEqual((len(r["not_assessed"]), r["clear"]), (1, False))


class LabelledMesh(unittest.TestCase):
    def test_every_triangle_knows_its_face_and_every_face_its_origin(self):
        S, a, b = plate()
        L = S.run("labelled_mesh", {"body": a})["result"]
        self.assertEqual(len(L["triangles"]), len(L["triangle_face"]))
        self.assertEqual(sorted(set(L["triangle_face"])), list(range(len(L["faces"]))))
        from_tool = [f for f in L["faces"] if f["source"]["body"] == b]
        self.assertEqual((len(from_tool), {f["surface"] for f in from_tool}, {f["source"]["step"] for f in from_tool}), (16, {b + ":side"}, {S.model.body(a)["stack"][0]}))
        area = [0.0] * len(L["faces"])
        V = L["vertices"]
        for t, f in zip(L["triangles"], L["triangle_face"]):
            p, q, r = (V[i] for i in t)
            u, w = [q[k] - p[k] for k in range(3)], [r[k] - p[k] for k in range(3)]
            area[f] += math.sqrt((u[1] * w[2] - u[2] * w[1]) ** 2 + (u[2] * w[0] - u[0] * w[2]) ** 2 + (u[0] * w[1] - u[1] * w[0]) ** 2) / 2
        for got, f in zip(area, L["faces"]):
            self.assertAlmostEqual(got, f["area"], places=6)

    def test_labelled_mesh(self):
        with self.subTest("sharp edges are those of the shape"):
            S = session()
            a = make(S, "box", width=100, depth=60, height=20)
            self.assertEqual(len(S.run("labelled_mesh", {"body": a})["result"]["sharp_edges"]), 12)
            c = make(S, "cylinder", (200, 0, 0), radius=10, height=30, segments=48)
            self.assertEqual(len(S.run("labelled_mesh", {"body": c})["result"]["sharp_edges"]), 96, "the two rims, not the 48 chords between")
            for angle in (0, 180, "x", True):
                with self.assertRaises(ModellerError):
                    S.run("labelled_mesh", {"body": a, "angle": angle})
        with self.subTest("it is where the object stands"):
            S = session()
            a = make(S, "box", (1000, 0, 0), width=10, depth=10, height=10)
            xs = [v[0] for v in S.run("labelled_mesh", {"body": a})["result"]["vertices"]]
            self.assertEqual((min(xs), max(xs)), (995.0, 1005.0))


class Http(ServerCase):
    def test_the_three_questions_are_answered_over_http_and_a_bad_one_is_a_400(self):
        sid = self.api.post("/api/modeller/new", {"template": "blank", "unit": "mm"})["status"]["id"]
        run = lambda op, args: self.api.post(f"/api/modeller/{sid}/op", {"op": op, "args": args})["result"]              # noqa: E731
        a = run("create_primitive", {"kind": "box", "args": {"width": 10, "depth": 10, "height": 10}})["body"]
        run("create_primitive", {"kind": "box", "args": {"width": 10, "depth": 10, "height": 10}, "position": [5, 0, 0]})
        self.assertTrue(run("readiness", {"body": a})["mesh_ready"])
        self.assertAlmostEqual(run("interference", {})["pairs"][0]["shared_volume"], 500.0)
        self.assertEqual(len(run("labelled_mesh", {"body": a})["triangles"]), 12)
        for op, args in (("readiness", {}), ("readiness", {"body": a, "spec": []}), ("interference", {"clearance": -1}), ("labelled_mesh", {"body": 5})):
            self.assertEqual(self.api.call("POST", f"/api/modeller/{sid}/op", {"op": op, "args": args})[0], 400, op)


if __name__ == "__main__":
    unittest.main()
