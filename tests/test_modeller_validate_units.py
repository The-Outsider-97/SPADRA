"""The triangle-crossing test is unit independent: the same near miss gives the same answer in millimetres and in metres."""
from __future__ import annotations

import unittest

from ..modeller import validate as V


def tri_pair(scale: float):
    """Triangle A in z=0 and a triangle B whose edge pierces z=0 just outside A's edge (0.05 mm for scale 1, expressed in the unit being tested)."""
    a = [(0, 0, 0), (10 * scale, 0, 0), (0, 10 * scale, 0)]
    off = -0.05 * scale
    b = [(5 * scale, off, -1 * scale), (5 * scale, off, 1 * scale), (6 * scale, off, 1 * scale)]
    return tuple(a), tuple(b)


class ValidateUnitTests(unittest.TestCase):
    def test_a_near_miss_is_a_miss_in_every_unit(self):
        for scale, eps in ((1.0, 1e-6), (0.001, 1e-6), (0.001, 1e-9), (1 / 304.8, 1e-6)):
            a, b = tri_pair(scale)
            self.assertFalse(V._tri_tri(a, b, eps), "scale %g, tolerance %g" % (scale, eps))

    def test_a_real_crossing_is_still_found(self):
        for scale in (1.0, 0.001):
            a = ((0, 0, 0), (10 * scale, 0, 0), (0, 10 * scale, 0))
            b = ((2 * scale, 2 * scale, -1 * scale), (2 * scale, 2 * scale, 1 * scale), (3 * scale, 2 * scale, 1 * scale))
            self.assertTrue(V._tri_tri(a, b, 1e-6))


if __name__ == "__main__":
    unittest.main()
