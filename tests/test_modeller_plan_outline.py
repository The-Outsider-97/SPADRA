"""A Modeller object sent to the project is drawn on the plan of its level: each separate solid piece outlined, picked by its whole outline."""
from __future__ import annotations

import unittest

from .. import elements as E
from ..modeller import transfer as T
from ..modeller.model import Model
from ..modeller.session import Session
from ..project import Project
from . import profiler_env  # noqa: F401


class PlanOutlineTests(unittest.TestCase):
    def test_hull_and_parts(self):
        verts = [(0, 0, 0), (1, 0, 0), (0, 1, 0), (10, 10, 0), (11, 10, 0), (10, 11, 0), (0.2, 0.2, 5)]
        faces = [(0, 1, 2), (3, 4, 5)]
        whole, parts = T.plan_outline(verts, faces, 1000.0)
        self.assertEqual(len(parts), 2)                         # two separate pieces
        self.assertGreaterEqual(len(whole), 3)
        xs = [p[0] for p in whole]
        self.assertEqual((min(xs), max(xs)), (0.0, 11000.0))     # scaled by the factor

    def test_a_sent_object_is_on_its_levels_plan(self):
        S = Session(Model("Plan", "mm"))
        S.run("create_primitive", {"kind": "box"})
        p = Project.create("Plan outline")
        out = p.execute("modeller.send", {"payload": T.prepare(S, {"mode": "static", "project_unit": p.manifest["unit"], "name": "Thing", "at": [0.0, 0.0, 0.0]})})
        oid = out["result"]["ids"][0]
        level = E.m(E.meta_of(p, oid), "level")
        items = [i for i in E.plan_items(p, level, 1000.0) if i["id"] == oid]
        self.assertEqual(len(items), 1)
        self.assertGreaterEqual(len(items[0]["polygon"]), 3)
        self.assertEqual(len(items[0]["parts"]), 1)


if __name__ == "__main__":
    unittest.main()
