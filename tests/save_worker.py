"""A second SPADRA process for ``test_save_integrity``. Not a test module.

``python -m applications.SPADRA.tests.save_worker crash <folder> <n>`` opens the project, edits it and dies without any clean-up at the n-th file it writes;
``save <folder> <go file> <name>`` waits for the go file, renames the project and saves; ``hold <data folder> <ready file>`` has unsaved work, writes a recovery copy and stays."""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

from applications.SPADRA import project as PJ


def main() -> None:
    mode, folder, third = sys.argv[1], Path(sys.argv[2]), sys.argv[3]
    if mode == "hold":
        project = PJ.Project.create("Other window")
        project.manifest["id"] = "shared-project"
        owner = PJ.AutosaveOwner(folder)
        project.autosave(folder, owner)
        Path(third).write_text("ready", encoding="ascii")
        time.sleep(600)
    project = PJ.Project.open(folder)
    if mode == "crash":
        project.execute("project.set", {"name": "Second version"})
        left, real = [int(third)], PJ.atomic_write

        def dying(path, data, **kw):
            left[0] -= 1
            if left[0] < 0:
                Path(path).parent.mkdir(parents=True, exist_ok=True)
                with open(path, "wb") as handle:                               # a power cut leaves half of what was being written
                    handle.write(data[: len(data) // 2])
                    handle.flush()
                os._exit(9)
            real(path, data, **kw)
        PJ.atomic_write = dying
        PJ.atomic_write_json = lambda path, value: dying(path, json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False).encode("utf-8"))
        project.save()
        os._exit(0)
    while not Path(third).exists():
        time.sleep(0.002)
    project.execute("project.set", {"name": sys.argv[4]})
    try:
        project.save()
        print("saved")
    except PJ.Conflict:
        print("refused")


if __name__ == "__main__":
    main()
