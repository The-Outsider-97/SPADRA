"""A model keeps the order its parts were made in when it is saved and opened again. (Models are stored with sorted keys, so ``o10`` used to come back before ``o2``.)"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from applications.SPADRA.modeller import sgeo_io as IO
from applications.SPADRA.modeller.model import Model
from applications.SPADRA.modeller.session import Session


class OrderSurvivesSaving(unittest.TestCase):
    def test_objects_bodies_and_modifiers_come_back_in_creation_order(self) -> None:
        S = Session(Model("Order", "mm"))
        names = ["Part %d" % i for i in range(14)]
        for n in names:
            S.run("create_primitive", {"kind": "box", "name": n, "args": {"width": 10, "depth": 10, "height": 10}})
        first = next(iter(S.model.d["bodies"]))
        for _ in range(6):
            S.run("add_modifier", {"body": first, "kind": "taper", "args": {"top_scale": 0.99}})
        before = {t: list(S.model.d[t]) for t in ("objects", "bodies", "modifiers")}
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "order.sgeo")
            IO.save(S, path)
            R, _ = IO.open_file(path)
        self.assertEqual([o["name"] for o in R.model.d["objects"].values()], names)
        for table, ids in before.items():
            self.assertEqual(list(R.model.d[table]), ids, table)


if __name__ == "__main__":
    unittest.main()
