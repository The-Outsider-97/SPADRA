"""Profiler <-> Modeller over HTTP: a Profiler region becomes a Modeller body (and refreshes), a Modeller body's cross-section becomes a Profiler drawing."""
from __future__ import annotations

import math
import unittest

from . import profiler_env  # noqa: F401
from .harness import ServerCase


class ModellerInterop(ServerCase):
    def profiler(self, size=200.0, hole=None):
        p = self.api.post("/api/profiler/new", {"template": "blank", "name": "Plate", "unit": "mm"})
        sid = p["status"]["id"]
        self.api.post("/api/profiler/%s/op" % sid, {"op": "rectangle", "args": {"p1": [0, 0], "p2": [size, size], "constrain": False}})
        if hole:
            self.api.post("/api/profiler/%s/op" % sid, {"op": "circle", "args": {"center": [size / 2, size / 2], "radius": hole}})
        return sid

    def modeller(self):
        return self.api.post("/api/modeller/new", {"template": "blank", "unit": "mm"})["status"]["id"]

    def volume(self, msid, bid="b1"):
        d = self.api.get("/api/modeller/%s" % msid)["diagnostics"]["bodies"][bid]
        return d["volume"], d["class"]

    def test_region_with_hole_extrudes_and_refreshes(self):
        psid, msid = self.profiler(200, hole=40), self.modeller()
        out = self.api.post("/api/modeller/%s/import_profile" % msid, {"from": {"sid": psid}, "kind": "extrude", "depth": 100})
        bid = out["result"]["body"]
        self.assertEqual(out["source"]["tool"], "profiler")
        vol, cls = self.volume(msid, bid)
        self.assertEqual(cls, "closed_solid")
        self.assertAlmostEqual(vol, (200 * 200 - math.pi * 40 * 40) * 100, delta=0.01 * 200 * 200 * 100)
        # change the drawing, refresh the body: modifiers stay, geometry follows
        self.api.post("/api/profiler/%s/op" % psid, {"op": "rectangle", "args": {"p1": [300, 0], "p2": [350, 50], "constrain": False}})
        status, _ = self.api.call("POST", "/api/modeller/%s/refresh_profile" % msid, {"body": bid, "from": {"sid": psid}})
        self.assertIn(status, (200, 400))      # two separate regions now: the stored edges still pick the original one
        self.assertEqual(status, 200)
        self.assertAlmostEqual(self.volume(msid, bid)[0], (200 * 200 - math.pi * 40 * 40) * 100, delta=0.01 * 200 * 200 * 100)

    def test_revolve_and_undo(self):
        psid, msid = self.profiler(100), self.modeller()
        self.assertEqual(self.api.get("/api/modeller/%s" % msid)["scene"]["bodies"], [])
        out = self.api.post("/api/modeller/%s/import_profile" % msid, {"from": {"sid": psid}, "kind": "revolve", "plane": "xz", "angle": 360,
                                                                      "axis_point": [-10, 0, 0], "axis_dir": [0, 0, 1]})
        self.assertTrue(out["changed"])
        self.assertEqual(len(out["scene"]["bodies"]), 1)
        self.assertEqual(self.api.post("/api/modeller/%s/undo" % msid)["scene"]["bodies"], [])             # one transaction, one undo

    def test_refresh_of_a_body_that_did_not_come_from_profiler_is_refused(self):
        msid = self.api.post("/api/modeller/new", {"template": "column"})["status"]["id"]
        bid = self.api.get("/api/modeller/%s" % msid)["scene"]["bodies"][0]["id"]
        psid = self.profiler(100)
        status, body = self.api.call("POST", "/api/modeller/%s/refresh_profile" % msid, {"body": bid, "from": {"sid": psid}})
        self.assertEqual(status, 400)

    def test_section_of_a_box_opens_in_profiler(self):
        msid = self.modeller()
        made = self.api.post("/api/modeller/%s/op" % msid, {"op": "create_primitive", "args": {"kind": "box", "args": {"width": 400, "depth": 300, "height": 200}}})
        bid = made["result"]["body"]
        out = self.api.post("/api/modeller/%s/section_to_profiler" % msid, {"body": bid, "axis": "z", "offset": 100})
        self.assertEqual(out["loops"], 1)
        self.assertFalse(out["open_surface"])
        psid = out["profiler"]["status"]["id"]
        regions = self.api.post("/api/profiler/%s/op" % psid, {"op": "regions", "args": {}})["result"]
        self.assertAlmostEqual(regions["regions"][0]["area"], 400 * 300, delta=1.0)
        status, _ = self.api.call("POST", "/api/modeller/%s/section_to_profiler" % msid, {"body": bid, "axis": "z", "offset": 5000})
        self.assertEqual(status, 400)


if __name__ == "__main__":
    unittest.main()
