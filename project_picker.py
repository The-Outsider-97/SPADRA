"""Select a folder on the same desktop as the loopback project server."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys


def pick_folder(initial: Path, title: str) -> dict:
    # Tk runs on its own main thread, independently of HTTP workers.
    result = subprocess.run([sys.executable, str(Path(__file__).resolve()), str(initial), title],
                            capture_output=True, check=False)
    if result.returncode:
        return {"available": False}
    return {"available": True, "path": json.loads(result.stdout) or None}


def list_folders(path: Path) -> dict:
    from ..tools.errors import classify_oserror
    try:
        path = path.resolve(strict=True)
        folders = sorted((p for p in path.iterdir() if p.is_dir()), key=lambda p: p.name.casefold())
    except OSError as exc:
        raise classify_oserror(exc, "browse this folder") from exc
    return {"path": str(path), "parent": str(path.parent),
            "folders": [{"name": p.name, "path": str(p)} for p in folders]}


if __name__ == "__main__":
    from tkinter import Tk, filedialog
    root = Tk()
    root.withdraw()
    try:
        root.attributes("-topmost", True)
        print(json.dumps(filedialog.askdirectory(parent=root, initialdir=sys.argv[1], title=sys.argv[2], mustexist=True)))
    finally:
        root.destroy()
