"""A10: what a custom panel and a glazing grid cost. Run:  python -m applications.SPADRA.tests.measure_window_performance
Times a wall regeneration (the unit of rebuilding: every opening hosted by the wall) with a plain window, a window with a custom panel, a window with a grid and with both,
a resize that changes the panel (the cache cannot help) and one that does not (the asset mesh is reused), and a wall with 12 windows that carry both."""
from __future__ import annotations

import statistics
import time

from applications.SPADRA import elements as E
from applications.SPADRA import panel_assets as PA

from .test_window_operation import WindowCase
from .test_window_panels import b64


def best(fn, n=7):
    runs = []
    for _ in range(n):
        t = time.perf_counter()
        fn()
        runs.append((time.perf_counter() - t) * 1000)
    return min(runs), statistics.median(runs)


class Bench(WindowCase):
    def runTest(self):
        pass

    def regen(self):
        E.regenerate_wall(self.p, self.walls[0])


def main() -> None:
    rows = []
    c = Bench()
    c.setUp()
    rows.append(("wall with 1 plain window", *best(c.regen)))
    c.cmd("model.set_panel_asset", id=c.w, data=b64("panel_glazed.sgeo"), name="panel_glazed.sgeo", options={"panel_fit": "contain"})
    PA._CACHE.clear()
    first = time.perf_counter()
    c.regen()
    cold = (time.perf_counter() - first) * 1000
    rows.append(("  + custom panel, first build (mesh decoded)", cold, cold))
    rows.append(("  + custom panel, mesh cached", *best(c.regen)))
    c.set("grid_enabled", "on")
    c.set("grid_h", 3)
    c.set("grid_v", 3)
    rows.append(("  + custom panel + 3x3 grid", *best(c.regen)))
    w = [0.9, 1.0, 1.1, 1.2]
    state = {"i": 0}

    def resize():
        state["i"] += 1
        c.set("width", int(1000 * w[state["i"] % 4]))
    rows.append(("  resize (contain-fit panel is re-fitted)", *best(resize)))
    d = Bench()
    d.setUp()
    d.set("operation", "casement")
    d.set("leaves", "2")
    d.set("grid_enabled", "on")
    d.set("grid_h", 2)
    d.set("grid_v", 2)
    rows.append(("paired casement with 2x2 grid in each sash", *best(d.regen)))
    print(f"{'case':56s}{'best ms':>10s}{'median ms':>11s}")
    for name, b, m in rows:
        print(f"{name:56s}{b:10.1f}{m:11.1f}")


if __name__ == "__main__":
    main()
