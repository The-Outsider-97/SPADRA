"""The parametric sunflower example: one Height parameter drives the whole plant, and the highest point stays at Height."""
from __future__ import annotations

import unittest

from ..modeller.examples import sunflower as SF



class SunflowerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.plants = {h: SF.build(h) for h in (500.0, 1000.0, 2000.0)}

    def value(self, S, name):
        for p in S.run("params", {})["result"]["parameters"]:
            if p["name"] == name:
                return p["value"]
        raise KeyError(name)

    def test_total_height_is_the_height_parameter(self):
        for h, S in self.plants.items():
            self.assertAlmostEqual(SF.height_of(S), h, delta=h * 1e-4, msg="height at Height=%g" % h)

    def test_every_part_is_a_closed_solid(self):
        for h, S in self.plants.items():
            for bid in S.model.d["bodies"]:
                self.assertEqual(S.run("measure", {"body": bid})["result"]["class"], "closed_solid", "%s at %g" % (S.model.d["bodies"][bid]["name"], h))

    def test_taller_plants_are_thicker_with_more_petals_and_a_bigger_head(self):
        s5, s10, s20 = (self.plants[h] for h in (500.0, 1000.0, 2000.0))
        for name in ("StemR", "DiscR", "PetalL", "LeafL"):
            self.assertLess(self.value(s5, name), self.value(s10, name))
            self.assertLess(self.value(s10, name), self.value(s20, name))
        self.assertLess(self.value(s5, "PetalsPerRow"), self.value(s10, "PetalsPerRow"))
        self.assertLess(self.value(s10, "PetalsPerRow"), self.value(s20, "PetalsPerRow"))
        self.assertLess(self.value(s5, "LeafPairs"), self.value(s20, "LeafPairs"))

    def test_changing_height_on_an_existing_model_rescales_it(self):
        S = SF.build(1000.0)
        key = next(k for k, p in S.model.d["params"].items() if p["name"] == "Height")
        S.run("set_param", {"key": key, "value": 1500.0})
        self.assertAlmostEqual(SF.height_of(S), 1500.0, delta=0.15)

    def test_every_piece_is_attached_nothing_floats(self):
        for h, S in self.plants.items():
            floating = [(r["part"], r["vertices"]) for r in SF.attachment_report(S) if not r["attached"]]
            self.assertEqual(floating, [], "floating pieces at Height=%g" % h)

    def test_every_leaf_is_present(self):
        # a stack of two arrays used to lose copies; 2 leaves per pair, one pair per LeafPairs
        for S in self.plants.values():
            body = next(bid for bid, b in S.model.d["bodies"].items() if b["name"] == "Leaves")
            self.assertEqual(len(S.state.bodies[body].mesh.v), 2 * int(self.value(S, "LeafPairs")) * 238)

    def test_template_builds_in_every_unit(self):
        # metres and feet used to fail: the crossing test compared an area with the tolerance, so it read near misses as hits the larger the unit was
        from ..modeller import templates as T
        from ..modeller.session import Session
        self.assertIn("sunflower", T.TEMPLATES)
        for unit, per_metre in (("m", 1.0), ("ft", 1 / 0.3048)):
            S = Session(T.build("sunflower", "Sunflower", unit))
            self.assertAlmostEqual(SF.height_of(S), per_metre, delta=0.001 * per_metre, msg=unit)

    def test_petal_count_is_a_multiple_of_four(self):
        # the highest petal tip then always lies on the bend plane, which is what keeps the height exact at every size
        for S in self.plants.values():
            self.assertEqual(int(self.value(S, "PetalsPerRow")) % 4, 0)


if __name__ == "__main__":
    unittest.main()
