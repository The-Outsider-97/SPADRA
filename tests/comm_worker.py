"""A second SPADRA process for ``test_comm_concurrency``: it opens the same journal, policy and outbox as the test and does one thing. Not a test module.

``python -m applications.SPADRA.tests.comm_worker <mode> <service> <pin> <policy> <outbox> <folder> [entry]``; ``hang`` sends and stays inside the delivery route,
``retry`` waits for ``<folder>/go`` and retries the entry. Every use of the delivery route leaves one file in ``<folder>/delivered``."""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from uuid import uuid4

from applications.SPADRA import comm_authorization as CA

PAYLOAD = {"element": "w1", "action": "moved"}


def main() -> None:
    from src.communication.communication_storage import CommunicationJournal
    mode, service, pin, policy, outbox, folder = sys.argv[1:7]
    work = Path(folder)

    def route(recipient: str, record: dict) -> None:
        (work / "delivered" / f"{uuid4().hex}.json").write_text(json.dumps(record), encoding="utf-8")
        if mode == "hang":
            (work / "inside").write_text("x", encoding="utf-8")
            time.sleep(600)

    bridge = CA.CommunicationBridge(CommunicationJournal(Path(service), pin), route, Path(policy), Path(outbox))
    if mode == "hang":
        bridge.send("planner", "event", PAYLOAD, session_id="s")
        return
    (work / f"ready-{os.getpid()}").write_text("x", encoding="utf-8")
    while not (work / "go").exists():
        time.sleep(0.005)
    print(json.dumps(bridge.retry(sys.argv[7], PAYLOAD)))


if __name__ == "__main__":
    main()
