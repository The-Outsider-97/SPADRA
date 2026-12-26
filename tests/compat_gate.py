"""Does SPADRA work with this SLAI checkout? Two gates over the same checks.

    python -m applications.SPADRA.tests.compat_gate --pinned     the SLAI release in configs/slai_compat.json: the parts SPADRA uses must be that release's, file for file
    python -m applications.SPADRA.tests.compat_gate --moving     whatever SLAI is checked out: says what differs from the pin, then runs the same checks
    python -m applications.SPADRA.tests.compat_gate --pin        record this checkout as the release to pin (after both gates passed on it)

The checks are SPADRA's own contract tests against SLAI's real modules: start-up and shutdown, agent discovery, work with agents missing, commits, Communication, history and round trips
of the shared file formats. Nothing is replaced by a stand-in. What is compared is content, not a commit id, because a working copy can hold a release's files under another commit; line
endings do not count. Exit status 0 only when every check passed (and, pinned, nothing differs)."""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path

from applications.tools import slai

PIN = Path(__file__).resolve().parents[1] / "configs" / "slai_compat.json"
#: What SPADRA imports or serves from SLAI, by the part a difference would be reported under.
PARTS = {
    "formats": ("src/utils/sgeo.py", "src/utils/sdrw.py", "src/utils/sldc.py", "src/utils/spatial_formats", "src/utils/configuration"),
    "agents": ("src/agents/__init__.py", "src/agents/base", "src/agents/base_agent.py", "src/agents/stem_agent.py", "src/agents/simulation_agent.py", "src/agents/simulation", "src/agents/spatial_agent.py", "src/agents/spatial",
               "src/agents/optimization_agent.py", "src/agents/optimization", "src/agents/animation_agent.py", "src/agents/animation", "src/agents/provenance_agent.py", "src/agents/provenance",
               "src/agents/observability_agent.py", "src/agents/observability", "src/agents/collaborative"),
    "commits": ("src/agents/planning/project_adapter.py", "src/agents/planning/commit_reconciliation.py", "src/agents/planning/workflow_runtime.py", "src/agents/planning/revision_workflow.py"),
    "governance": ("src/agents/governance",), "communication": ("src/communication",),
    "tools": ("applications/tools",), "assets": ("applications/assets",),
}
CHECKS = ("test_lifecycle", "test_startup", "test_agents", "test_commits", "test_provenance", "test_comm_authorization", "test_comm_concurrency", "test_format_roundtrip",
          "test_project", "test_save_integrity", "test_library", "test_modeller_api")
_TEXT = {".py", ".json", ".yaml", ".yml", ".ts", ".mjs", ".js", ".css", ".html", ".md", ".svg", ".txt", ".toml"}
_SKIP = {"__pycache__", "node_modules", "tests", "logs", ".pytest_cache"}


def digests(root: Path) -> dict[str, dict[str, str]]:
    """The content of every file of every part, by path. Tests, caches and logs of SLAI itself are not part of what SPADRA uses."""
    out: dict[str, dict[str, str]] = {}
    for part, places in PARTS.items():
        files: dict[str, str] = {}
        for place in places:
            base = root / place
            for path in ([base] if base.is_file() else sorted(p for p in base.rglob("*") if p.is_file())):
                rel = path.relative_to(root)
                if _SKIP.intersection(rel.parts) or path.suffix in (".pyc", ".log", ".sqlite3", ".db", ".jsonl"):
                    continue
                data = path.read_bytes()
                files[rel.as_posix()] = hashlib.sha256(data.replace(b"\r\n", b"\n") if path.suffix in _TEXT else data).hexdigest()
        out[part] = files
    return out


def version(root: Path) -> str:
    for line in (root / "pyproject.toml").read_text(encoding="utf-8").splitlines():
        if line.startswith("version"):
            return line.split("=", 1)[1].strip().strip('"')
    return "unknown"


def commit(root: Path) -> str | None:
    try:
        got = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return got.stdout.strip() if got.returncode == 0 else None


def compare(root: Path, pin: dict) -> dict[str, list[str]]:
    """The pinned release's files that are changed or missing here, by part. A file the release does not have is not a difference: a checkout also holds what it built or learned."""
    now = digests(root)
    out = {part: sorted(p for p, digest in files.items() if now.get(part, {}).get(p) != digest) for part, files in pin["files"].items()}
    return {part: files for part, files in out.items() if files}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    for name in ("pinned", "moving", "pin"):
        mode.add_argument(f"--{name}", action="store_true")
    parser.add_argument("--branch", default="SLAI-v.2.5", help="the release branch recorded with --pin")
    args = parser.parse_args(argv)
    root = slai.find_slai_root()
    if root is None:
        print("There is no SLAI checkout here.", file=sys.stderr)
        return 2
    if args.pin:
        PIN.write_text(json.dumps({"schema": "spadra.slai-compat/1", "branch": args.branch, "version": version(root), "commit": commit(root), "files": digests(root)}, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        print(f"Pinned SLAI {version(root)} at {commit(root)}.")
        return 0
    pin = json.loads(PIN.read_text(encoding="utf-8"))
    print(f"Pinned : SLAI {pin['version']} {pin['commit']} ({pin['branch']})\nHere   : SLAI {version(root)} {commit(root)} at {root}")
    different = compare(root, pin)
    for part, files in different.items():
        print(f"  {part}: {len(files)} file(s) differ, such as {', '.join(files[:4])}")
    if not different:
        print("  everything SPADRA uses is the pinned release's")
    if args.pinned and different:
        print("FAILED: this is not the pinned release. Check it out, or use --moving to test this one.")
        return 1
    failed = []
    for name in CHECKS:
        run = subprocess.run([sys.executable, "-m", "unittest", f"applications.SPADRA.tests.{name}"], cwd=root, capture_output=True, text=True, encoding="utf-8", errors="replace")
        last = [line for line in run.stderr.strip().splitlines() if line][-1:] or ["no output"]
        print(f"  {'ok    ' if run.returncode == 0 else 'FAILED'} {name}: {last[0]}", flush=True)
        if run.returncode:
            failed.append(name)
            print("\n".join("      " + line for line in run.stderr.strip().splitlines()[-25:]))
    print("PASSED" if not failed else f"FAILED: {', '.join(failed)}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
