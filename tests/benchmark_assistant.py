"""Run from the SLAI root with python -m applications.SPADRA.tests.benchmark_assistant."""
import json
import platform
import statistics
import time

from applications.SPADRA.assistant import Assistant
from applications.SPADRA.project import Project
from applications.SPADRA.spatial_bridge import BRIDGE, HUB


def spatial(size):
    project = Project.create("Spatial benchmark")
    level = project.manifest["levels"][0]["id"]
    ids = [project.execute("model.add_wall", {"start": [0, 1000 * i], "end": [5000, 1000 * i],
                                               "level": level})["result"]["id"] for i in range(size)]
    BRIDGE.sync(project)
    samples = []
    counts = []
    for i in range(10):
        project.execute("model.set_property", {"id": ids[0], "key": "height", "value": 3.1 + i / 10})
        prior = list(HUB.calls)
        seen = {id(row) for row in prior}
        start = time.perf_counter()
        BRIDGE.sync(project)
        samples.append(1000 * (time.perf_counter() - start))
        counts.append(sum(id(row) not in seen for row in HUB.calls))
    return {"elements": size, "calls_per_sync": counts, "median_ms": statistics.median(samples),
            "max_ms": max(samples), "samples_ms": samples}


def retention():
    assistant = Assistant()
    project = Project.create("Proposal benchmark")
    samples = []
    for _ in range(450):
        start = time.perf_counter()
        message = assistant.ask(project, "Create a wall 5 meters long, 200 mm thick and 3 meters high")
        assistant.reject(project, message["proposal"]["id"])
        samples.append(1000 * (time.perf_counter() - start))
    return {"messages": len(assistant.messages), "indexed_proposals": len(assistant.proposals),
            "median_ms": statistics.median(samples), "p95_ms": sorted(samples)[427]}


if __name__ == "__main__":
    print(json.dumps({"python": platform.python_version(), "platform": platform.system(),
                      "spatial": [spatial(n) for n in (3, 20, 60)], "retention": retention()}, indent=2))
