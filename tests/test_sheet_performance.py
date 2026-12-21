"""Sheets stay responsive with many of them: reading a sheet, planning an arrangement, checking every sheet, planning and writing a batch export of forty sheets."""
from __future__ import annotations

import time
import unittest

from applications.SPADRA import sheet_print as SP
from applications.SPADRA import sheetlayout as SL
from applications.SPADRA import sheets as SH

from .test_sheet_print import svg
from .test_smart_arrange import Fixture


class ManySheets(Fixture):
    SHEETS, SECONDS = 40, 20.0

    def setUp(self) -> None:
        super().setUp()
        views = [self.plan, self.section, *self.elevations.values()]
        self.ids = [self.sheet]
        for i in range(self.SHEETS - 1):
            sid = self.run_("sheet.create", name=f"Sheet {i}", number=f"B{i:03d}")["id"]
            self.ids.append(sid)
            for v in views:
                self.run_("sheet.place_view", id=sid, view_id=v, scale="1:50", x=40, y=40)
        self.pile()

    def timed(self, work, limit: float):
        t0 = time.perf_counter()
        out = work()
        took = time.perf_counter() - t0
        self.assertLess(took, limit, f"took {took:.2f} s, the limit is {limit} s")
        return out

    def test_reading_planning_and_checking_stay_fast_with_forty_sheets_of_six_viewports(self):
        data = self.timed(lambda: self.p.sheet_data(self.ids[1]), 2.0)
        self.assertEqual(len(data["viewports"]), 6)
        plan = self.timed(lambda: SL.plan_arrangement(self.p, SH.find(self.p, self.ids[1]), {"strategy": "automatic"}), 2.0)
        self.assertTrue(plan["ok"])
        for strategy in ("grid", "compact", "hierarchy"):
            self.assertTrue(self.timed(lambda s=strategy: SL.plan_arrangement(self.p, SH.find(self.p, self.ids[1]), {"strategy": s}), 2.0)["ok"], strategy)
        found = self.timed(lambda: [SL.problems(self.p, SH.find(self.p, i)) for i in self.ids], 10.0)
        self.assertEqual(len(found), self.SHEETS)
        plan_all = self.timed(lambda: SP.plan(self.p, self.ids, {}), 5.0)
        self.assertEqual(len(plan_all["sheets"]), self.SHEETS)

    def test_a_batch_export_of_forty_sheets_is_one_correct_file_in_good_time(self):
        selected = SP.facts(self.p, self.ids)
        body = "".join(f'<rect x="{10 + i % 30 * 20}" y="{10 + i // 30 * 20}" width="15" height="15" fill="none" stroke="#000" stroke-width="0.35"/>' for i in range(300))
        svgs = {f.id: svg(f.width, f.height, body + '<text x="20" y="20" font-size="5">Sheet</text>') for f in selected}
        result = self.timed(lambda: SP.build("Perf", "", selected, svgs, {"layout": "combined"}), self.SECONDS)
        self.assertEqual((result.public()["exported"], result.public()["failed"]), (self.SHEETS, 0))
        self.assertEqual(len(result.files), 1)
        self.assertEqual(result.files[0][0].endswith(".pdf"), True)
        self.assertEqual(result.files[0][1].count(b"/Type /Page "), self.SHEETS)


if __name__ == "__main__":
    unittest.main()
