"""Faces keep their identity through Booleans, and an operation either happens completely or not at all: names and references through edits, undo, save and reload, what is reported as ambiguous
or deleted, repair of slivers, and a broad set of requests that must be refused without a trace."""
from __future__ import annotations

import copy
import math
import os
import random
import tempfile
import unittest

from applications.SPADRA.modeller import geom as G
from applications.SPADRA.modeller import lineage as LN
from applications.SPADRA.modeller import sgeo_io as IO
from applications.SPADRA.modeller import validate as V
from applications.SPADRA.modeller.errors import ModellerConflict, ModellerError
from applications.SPADRA.modeller.model import Model
from applications.SPADRA.modeller.session import Session


def session(unit: str = "mm") -> Session:
    return Session(Model("t", unit))


def make(S: Session, kind: str, position=(0, 0, 0), **args) -> str:
    return S.run("create_primitive", {"kind": kind, "args": args, "position": list(position)})["result"]["body"]


def drilled(segments: int = 16) -> tuple[Session, str, str, str]:
    S = session()
    a = make(S, "box", width=100, depth=60, height=20)
    b = make(S, "cylinder", (20, 0, -5), radius=5, height=40, segments=segments)
    m = S.run("add_modifier", {"body": a, "kind": "boolean", "args": {"operation": "subtract", "operand": b}})["result"]["modifier"]
    return S, a, b, m


def mesh(S: Session, bid: str) -> G.PolyMesh:
    return S.state.bodies[bid].mesh


def looking(S: Session, bid: str, axis: int, sign: int) -> str:
    m = mesh(S, bid)
    return next(f for f in m.f if m.face_normal(f)[axis] * sign > 0.999)


def ref_state(S: Session, rid: str) -> dict:
    return S.state.refs[rid]


class Names(unittest.TestCase):
    def test_names(self):
        with self.subTest("a face of the result is called after the face it was part of"):
            S, a, b, _ = drilled()
            names = set(mesh(S, a).f)
            self.assertTrue({"f+x:0:0", "f-x:0:0", "f+y:0:0", "f-y:0:0", "f+z:0:0", "f-z:0:0"} <= names, sorted(names))
            walls = [f for f in names if LN.operand_of(f) == b]
            self.assertEqual(len(walls), 16)
            self.assertTrue(all(LN.origin_of(f).startswith(b + ":side") for f in walls))
        with self.subTest("names do not depend on how the other solid is tessellated"):
            S, a, b, _ = drilled()
            before = {f for f in mesh(S, a).f if LN.operand_of(f) is None}
            for seg in (8, 17, 30, 64):
                S.run("set_dimension", {"body": b, "name": "segments", "value": seg})
                self.assertEqual({f for f in mesh(S, a).f if LN.operand_of(f) is None}, before, seg)
        with self.subTest("two pieces of one face are told apart by their neighbours"):
            S = session()
            a = make(S, "box", width=100, depth=60, height=20)
            b = make(S, "box", (20, 0, 10), width=10, depth=80, height=20)
            S.run("add_modifier", {"body": a, "kind": "boolean", "args": {"operation": "subtract", "operand": b}})
            top = [f for f in mesh(S, a).f if LN.origin_of(f) == "f+z:0:0"]
            self.assertEqual(len(top), 2)
            self.assertFalse(any(LN.is_ambiguous(f) for f in top))
            left = min(top, key=lambda f: mesh(S, a).face_center(f)[0])
            S.run("set_dimension", {"body": b, "name": "width", "value": 14})
            self.assertIn(left, mesh(S, a).f)
            self.assertLess(mesh(S, a).face_center(left)[0], 0)
        with self.subTest("every face of a chain of booleans still leads to its first owner"):
            S, a, b, _ = drilled()
            c = make(S, "box", (-30, 0, 10), width=20, depth=20, height=30)
            S.run("add_modifier", {"body": a, "kind": "boolean", "args": {"operation": "union", "operand": c}})
            owners = {LN.operand_of(f) for f in mesh(S, a).f}
            self.assertEqual(owners, {None, b, c})
        with self.subTest("names are the same every time"):
            first, second = (list(mesh(*drilled()[:2]).f) for _ in range(2))
            self.assertEqual(first, second)
        with self.subTest("heal joins what is closer than the tolerance and leaves the rest alone"):
            # a tetrahedron whose top is two corners a billionth apart, with the two slivers between them
            v = [[0, 0, 0], [1, 0, 0], [0, 1, 0], [0, 0, 1], [0, 1e-9, 1]]
            t = [[0, 2, 1], [0, 1, 3], [1, 2, 4], [1, 4, 3], [2, 0, 3], [2, 3, 4]]
            hv, ht, joined = LN.heal(v, t, 1e-6)
            self.assertEqual((joined, len(ht)), (1, 4))
            self.assertEqual(LN.heal(v, t, 1e-12), (v, t, 0))
            sheet = [[0, 1, 2], [0, 2, 3], [0, 3, 4]]
            flat = [[0, 0, 0], [1, 0, 0], [1, 1, 0], [1, 1 + 1e-9, 0], [0, 1, 0]]
            self.assertEqual(LN.heal(flat, sheet, 1e-6)[2], 0, "an open surface is not touched")


class References(unittest.TestCase):
    def test_references(self):
        with self.subTest("a reference made before a boolean survives it"):
            S = session()
            a = make(S, "box", width=100, depth=60, height=20)
            r = S.run("make_reference", {"body": a, "kind": "face", "element": looking(S, a, 2, 1)})["result"]["reference"]
            b = make(S, "cylinder", (20, 0, -5), radius=5, height=40, segments=16)
            S.run("add_modifier", {"body": a, "kind": "boolean", "args": {"operation": "subtract", "operand": b}})
            self.assertNotEqual(ref_state(S, r)["state"], "lost")
            self.assertAlmostEqual(mesh(S, a).face_normal(S.model.d["references"][r]["element"])[2], 1.0)
        # The defect this replaces: with numbered faces, ``bool:26`` stayed 'ok' while it had become a different face.
        with self.subTest("a reference into the result never slides to another face"):
            S, a, b, _ = drilled()
            r = S.run("make_reference", {"body": a, "kind": "face", "element": looking(S, a, 0, 1)})["result"]["reference"]
            for seg in (17, 18, 20, 24, 30, 40, 12, 8):
                S.run("set_dimension", {"body": b, "name": "segments", "value": seg})
                e = S.model.d["references"][r]["element"]
                self.assertAlmostEqual(mesh(S, a).face_normal(e)[0], 1.0, msg=str(seg))
        with self.subTest("a face that was cut away is lost and says so"):
            S = session()
            a = make(S, "box", width=100, depth=60, height=20)
            r = S.run("make_reference", {"body": a, "kind": "face", "element": looking(S, a, 2, 1)})["result"]["reference"]
            b = make(S, "box", (0, 0, 15), width=200, depth=200, height=50)
            S.run("add_modifier", {"body": a, "kind": "boolean", "args": {"operation": "subtract", "operand": b}})
            self.assertEqual(ref_state(S, r)["state"], "lost")
            S.undo_one()
            self.assertNotEqual(ref_state(S, r)["state"], "lost")
        with self.subTest("a model saved with numbered faces still opens with its references"):
            S, a, _, _ = drilled()
            side = looking(S, a, 0, 1)
            r = S.run("make_reference", {"body": a, "kind": "face", "element": side})["result"]["reference"]
            d = S.model.to_dict() if hasattr(S.model, "to_dict") else S.model.d
            old = Model.from_dict({**d, "references": {r: {**d["references"][r], "element": "bool:0"}}})
            T = Session(old)
            self.assertTrue(any(f.startswith("bool:") for f in T.state.bodies[a].mesh.f), "an old file keeps the old names its references were made with")

    def test_references_survive_undo_redo_save_and_reload(self):
        S, a, b, _ = drilled()
        faces = [looking(S, a, k, s) for k in range(3) for s in (1, -1)]
        refs = [S.run("make_reference", {"body": a, "kind": "face", "element": f})["result"]["reference"] for f in faces]
        S.run("set_dimension", {"body": a, "name": "width", "value": 140})
        S.undo_one()
        S.redo_one()
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "m.sgeo")
            IO.save(S, path)
            S2, _ = IO.open_file(path)
        self.assertEqual(S2.model.digest(), S.model.digest())
        for r, f in zip(refs, faces):
            self.assertEqual(S2.model.d["references"][r]["element"], f)
            self.assertNotEqual(ref_state(S2, r)["state"], "lost")


class Validity(unittest.TestCase):
    def test_validity(self):
        with self.subTest("a counterbore is a valid solid"):
            S = session()
            a = make(S, "box", width=60, depth=60, height=20)
            for r, z in ((5, -5), (10, 12)):
                b = make(S, "cylinder", (0, 0, z), radius=r, height=40, segments=48)
                S.run("add_modifier", {"body": a, "kind": "boolean", "args": {"operation": "subtract", "operand": b}})
            self.assertTrue(S.state.reports[a]["ok"], S.state.reports[a]["issues"])
            self.assertEqual(S.state.reports[a]["self_intersections"], 0)
        with self.subTest("two triangles that touch do not cross and two that cross do"):
            flat = ((0, 0, 0), (4, 0, 0), (0, 4, 0))
            for touching in (((0, 0, 0), (1, 1, 3), (-2, 1, 3)), ((2, 0, 0), (2, -1, 3), (3, -1, 3)), ((-3, 2, 0), (0, 2, 0), (-1, 2, 4)), ((5, 0, 0), (9, 0, 0), (7, 0, 5))):
                self.assertFalse(V._tri_tri(flat, touching, 1e-9), "%s meets the outline in a point, or not at all" % (touching,))
            for inside in (((1, 1, 0), (1, 1, 3), (2, 1, 3)), ((-1, 1, 0), (5, 1, 0), (2, 1, 3)), ((1, 1, 0), (2, 1, 0), (2, 1, -3)), ((1, 0, 0), (3, 0, 0), (2, 0, 5))):
                self.assertTrue(V._tri_tri(flat, inside, 1e-9), "%s has a stretch in common, or a corner inside" % (inside,))
                self.assertTrue(V._tri_tri(inside, flat, 1e-9))
            self.assertTrue(V._tri_tri(flat, ((1, 1, -1), (1, 1, 3), (2, 1, 3)), 1e-9))
            self.assertFalse(V._tri_tri(flat, ((1, 1, 1), (1, 1, 3), (2, 1, 3)), 1e-9))
        with self.subTest("the bulk test and the one by one test give the same answer"):
            import numpy as np
            rng = random.Random(11)
            pick = lambda: tuple(tuple(float(rng.choice((0, 1, 2, 3))) if grid else rng.random() for _ in range(3)) for _ in range(3))          # noqa: E731
            for grid in (True, False):                                      # on a small grid most pairs touch, share a plane, or have no area
                pairs = [(pick(), pick()) for _ in range(6000)]
                many = V._tri_tri_many(np.array([p for p, _ in pairs]), np.array([q for _, q in pairs]), 1e-9, np).tolist()
                self.assertEqual(many, [V._tri_tri(p, q, 1e-9) for p, q in pairs])
                self.assertTrue(any(many) and not all(many))
        with self.subTest("the wall of a through hole is no separate piece"):
            S, a, _, _ = drilled()
            self.assertEqual(S.state.reports[a]["components"], 1)

    def test_a_body_is_judged_the_same_without_numpy(self):
        from unittest import mock
        S, a, _, _ = drilled()
        crossed = mesh(S, a).copy() if hasattr(mesh(S, a), "copy") else copy.deepcopy(mesh(S, a))
        v = next(iter(crossed.v))
        crossed.v[v] = tuple(-3 * c + 1 for c in crossed.v[v])
        for m in (mesh(S, a), crossed):
            fast = V.self_intersections(m)
            with mock.patch.dict("sys.modules", {"numpy": None}):
                self.assertEqual(V.self_intersections(m), fast)
        self.assertTrue(V.self_intersections(crossed))

    def test_a_face_with_a_hole_near_one_end_is_triangulated(self):
        n = 24
        m = G.PolyMesh()
        for i in range(n):
            t = math.pi * i / (n - 1) - math.pi / 2
            m.vertex("a%d" % i, (80 + 20 * math.cos(t), 20 + 20 * math.sin(t), 0.0))
        m.vertex("p", (0.0, 40.0, 0.0))
        m.vertex("q", (0.0, 0.0, 0.0))
        for i in range(n):
            t = -2 * math.pi * i / n
            m.vertex("h%d" % i, (20 + 8 * math.cos(t), 20 + 8 * math.sin(t), 0.0))
        m.face("f", ["q"] + ["a%d" % i for i in range(n)] + ["p"], [["h%d" % i for i in range(n)]])
        t = G.triangulate(m)
        area = sum(G.length(G.cross(G.sub(t["vertices"][b], t["vertices"][a]), G.sub(t["vertices"][c], t["vertices"][a]))) / 2 for a, b, c in t["triangles"])
        self.assertAlmostEqual(area, m.face_area("f"), places=6)


class AllOrNothing(unittest.TestCase):
    def refused(self, S: Session, name: str, args: dict, kind=ModellerError):
        before = (S.model.digest(), S.model.d["revision"], S.status()["can_undo"], S.status()["undo_label"])
        with self.assertRaises(kind):
            S.run(name, args)
        self.assertEqual((S.model.digest(), S.model.d["revision"], S.status()["can_undo"], S.status()["undo_label"]), before, (name, args))

    def test_all_or_nothing(self):
        with self.subTest("bad sizes are refused and nothing changes"):
            S, a, b, m = drilled()
            for v in (0, -1, float("nan"), float("inf"), "ten", None, [1], True, 1e300, {"expr": "Nope + 1"}, {"expr": "1 / 0"}, {"expr": "__import__('os')"}):
                self.refused(S, "set_dimension", {"body": a, "name": "width", "value": v})
        with self.subTest("impossible booleans are refused and nothing changes"):
            S, a, b, _ = drilled()
            far = make(S, "box", (5000, 0, 0), width=10, depth=10, height=10)
            self.refused(S, "add_modifier", {"body": a, "kind": "boolean", "args": {"operation": "intersect", "operand": far}})
            whole = make(S, "box", (0, 0, -50), width=500, depth=500, height=500)
            self.refused(S, "add_modifier", {"body": a, "kind": "boolean", "args": {"operation": "subtract", "operand": whole}})
            self.refused(S, "add_modifier", {"body": a, "kind": "boolean", "args": {"operation": "subtract", "operand": a}})
            self.refused(S, "add_modifier", {"body": b, "kind": "boolean", "args": {"operation": "union", "operand": a}})              # a needs b already: a loop
            self.refused(S, "add_modifier", {"body": a, "kind": "boolean", "args": {"operation": "divide", "operand": b}})
            self.refused(S, "add_modifier", {"body": a, "kind": "boolean", "args": {"operation": "subtract", "operand": "b999"}})
        with self.subTest("a solid something depends on cannot be deleted"):
            S, _, b, _ = drilled()
            self.refused(S, "delete_body", {"body": b})
        with self.subTest("unknown elements are refused"):
            S, a, _, m = drilled()
            for name, args in (("make_reference", {"body": a, "kind": "face", "element": "nope"}), ("make_reference", {"body": a, "kind": "side", "element": "f+x:0:0"}), ("edit_modifier", {"modifier": "m99", "enabled": False}),
                               ("set_dimension", {"body": a, "name": "girth", "value": 5}), ("set_param", {"key": "nope", "value": 5})):
                self.refused(S, name, args)
        with self.subTest("a stale revision is a conflict"):
            S, a, _, _ = drilled()
            old = S.model.d["revision"] - 1
            d = S.model.digest()
            with self.assertRaises(ModellerConflict):
                S.run("set_dimension", {"body": a, "name": "width", "value": 90}, expected_revision=old)
            self.assertEqual(S.model.digest(), d)

    def test_undo_and_redo_walk_the_same_states_whatever_was_done(self):
        rng = random.Random(7)
        S, a, b, m = drilled()
        states = [S.model.digest()]
        for _ in range(25):
            name, args = rng.choice([("set_dimension", {"body": a, "name": rng.choice(["width", "depth", "height"]), "value": rng.randint(50, 200)}), ("set_dimension", {"body": b, "name": "segments", "value": rng.randint(8, 40)}),
                                     ("edit_modifier", {"modifier": m, "enabled": rng.random() < 0.5}), ("move_objects", {"objects": [S.model.body(b)["object"]], "delta": [rng.uniform(-3, 3), rng.uniform(-3, 3), 0]})])
            if S.run(name, args)["changed"]:
                states.append(S.model.digest())
        for want in reversed(states[:-1]):
            S.undo_one()
            self.assertEqual(S.model.digest(), want)
        for want in states[1:]:
            S.redo_one()
            self.assertEqual(S.model.digest(), want)
        self.assertTrue(S.state.reports[a]["ok"])


if __name__ == "__main__":
    unittest.main()
