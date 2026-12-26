"""How long everyday work takes, cold and warm, on this computer. Run it on two checkouts to compare them; the same file works on both.

    python -m applications.SPADRA.tests.benchmark_operations [--walls 200] [--repeat 15] [--json FILE]

Every case runs in its own process on its own temporary data. *cold* is the first call in a new process, *warm* the calls after it (median and 95th percentile). *peak_mb* is the most memory
that process ever held, libraries included. Nothing here is a pass/fail threshold."""
from __future__ import annotations

import argparse
import json
import os
import platform
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[3]


def building(walls: int) -> Any:
    """A row of separate walls with a door in every tenth: the size grows, the kind of work does not."""
    from applications.SPADRA.project import Project
    project = Project.create("Benchmark", unit="mm")
    level = project.manifest["levels"][0]["id"]
    for k in range(walls):
        y = k * 1500
        made = project.execute("model.add_wall", {"start": [0, y], "end": [6000, y], "level": level, "thickness": 200, "height": 3.0})
        if k % 10 == 0:
            project.execute("model.add_door", {"wall": made["result"]["id"], "offset": 2.0})
    return project, level


def measure(work: Callable[[], Any], repeat: int, between: Callable[[], Any] | None = None) -> dict[str, float]:
    took = []
    for _ in range(repeat + 1):
        if between:
            between()
        start = time.perf_counter()
        work()
        took.append((time.perf_counter() - start) * 1000)
    warm = sorted(took[1:])
    return {"cold_ms": took[0], "warm_p50_ms": statistics.median(warm), "warm_p95_ms": warm[min(len(warm) - 1, int(round(0.95 * (len(warm) - 1))))], "calls": len(took)}


def case_checkpoint_probe(walls: int, repeat: int) -> dict[str, float]:
    from applications.SPADRA import impact
    return measure(impact.learned_prediction, repeat)


def case_add_wall(walls: int, repeat: int) -> dict[str, float]:
    project, level = building(walls)
    y = iter(range(walls * 1500, 10**9, 1500))
    return measure(lambda: project.execute("model.add_wall", {"start": [0, (at := next(y))], "end": [6000, at], "level": level, "thickness": 200, "height": 3.0}), repeat)


def case_undo_redo(walls: int, repeat: int) -> dict[str, float]:
    project, _ = building(walls)
    return measure(lambda: (project.undo(), project.redo()), repeat)


def case_save(walls: int, repeat: int) -> dict[str, float]:
    project, _ = building(walls)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        path = Path(folder) / "project.spadra"
        project.save(path)
        n = iter(range(10**6))
        return measure(project.save, repeat, between=lambda: project.execute("project.set", {"description": f"change {next(n)}"}))


def case_open(walls: int, repeat: int) -> dict[str, float]:
    from applications.SPADRA.project import Project
    project, _ = building(walls)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        path = Path(folder) / "project.spadra"
        project.save(path)
        return measure(lambda: Project.open(path), repeat)


def case_sheet_pdf(walls: int, repeat: int) -> dict[str, float]:
    """An A1 sheet with 40 lines and 2 texts per wall, through the same drawing code as the export."""
    from applications.SPADRA import pdfwrite, svgpdf
    body = "".join(f'<path d="M{10 + (k * 7 + j) % 780} {10 + (k * 3 + j * 5) % 560}l12 3" stroke="#000" stroke-width="0.25" fill="none"/>' for k in range(walls) for j in range(40))
    body += "".join(f'<text x="{10 + (k * 11) % 780}" y="{12 + (k * 13) % 560}" font-size="2.5">Wall {k} 250 mm</text>' for k in range(2 * walls))
    svg = f'<svg xmlns="http://www.w3.org/2000/svg" width="841mm" height="594mm" viewBox="0 0 841 594">{body}</svg>'
    size: list[int] = []
    embed = {"embed_fonts": True} if "embed_fonts" in svgpdf.Options.__dataclass_fields__ else {}

    def work() -> None:
        doc = pdfwrite.PdfDocument()
        page = doc.add_page(841, 594)
        svgpdf.draw_sheet(page, svgpdf.parse_svg(svg), svgpdf.Options(**embed))
        size.append(len(doc.save()))
    return {**measure(work, repeat), "file_kb": 0.0, **({"file_kb": size[-1] / 1024} if size else {})}


CASES = {name[5:]: value for name, value in list(globals().items()) if name.startswith("case_")}


def peak_mb() -> float | None:
    try:
        import psutil
    except ImportError:
        return None
    info = psutil.Process().memory_info()
    if hasattr(info, "peak_wset"):
        return info.peak_wset / 2**20
    import resource
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--walls", type=int, default=200)
    parser.add_argument("--repeat", type=int, default=15)
    parser.add_argument("--json", type=Path)
    parser.add_argument("--case", choices=sorted(CASES), help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.case:
        print(json.dumps({**CASES[args.case](args.walls, args.repeat), "peak_mb": peak_mb()}))
        return 0
    out = {"schema": "spadra.operations-benchmark/1", "python": platform.python_version(), "system": platform.platform(), "processors": os.cpu_count(), "walls": args.walls, "cases": {}}
    for name in CASES:
        run = subprocess.run([sys.executable, "-m", "applications.SPADRA.tests.benchmark_operations", "--case", name, "--walls", str(args.walls), "--repeat", str(args.repeat)], cwd=ROOT, capture_output=True, text=True)
        if run.returncode:
            print(run.stderr, file=sys.stderr)
            return 1
        out["cases"][name] = row = json.loads(run.stdout.strip().splitlines()[-1])
        print(f"{name:18}" + "  ".join(f"{k} {v:9.2f}" for k, v in row.items() if isinstance(v, (int, float))), flush=True)
    if args.json:
        args.json.write_text(json.dumps(out, indent=1) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
