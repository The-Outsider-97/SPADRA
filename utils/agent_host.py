"""Shared lazy agent loading, availability probes and bounded call timing."""
from __future__ import annotations

from contextlib import contextmanager
import importlib
import importlib.util
import math
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable

from ...tools.errors import DependencyMissing

AGENTS_PACKAGE = "src.agents"
MEMORY_MODULE = "src.agents.collaborative.shared_memory"


@dataclass(frozen=True)
class AgentSpec:
    key: str
    label: str
    module: str
    cls: str
    purpose: str = ""


class AgentHub:
    def __init__(self, specs, *, importer=importlib.import_module):
        self._specs = {s.key: s for s in specs}
        self._import = importer
        self._lock = threading.RLock()
        self._agents: dict[str, Any] = {}
        self._reasons: dict[str, str] = {}
        self._memory: Any = None
        self.calls: list[dict[str, Any]] = []
        self._factories: dict[str, Callable[[Any], Any]] = {}

    def register_factory(self, key: str, factory: Callable[[Any], Any]) -> None:
        """How to build the agent with its own configuration (the bridges that need non-default construction register it)."""
        self._factories[key] = factory

    def shared_memory(self) -> Any:
        if self._memory is None:
            self._memory = self._import(MEMORY_MODULE).SharedMemory()
        return self._memory

    def load(self, key: str) -> Any | None:
        spec = self._specs[key]
        with self._lock:
            if key in self._agents:
                return self._agents[key]
            if key in self._reasons:
                return None
            try:
                module = self._import(f"{AGENTS_PACKAGE}.{spec.module}")
                factory = self._factories.get(key)
                self._agents[key] = factory(module) if factory else getattr(module, spec.cls)(self.shared_memory(), None)
            except Exception as exc:
                self._reasons[key] = f"{type(exc).__name__}: {exc}"
                return None
            return self._agents[key]

    def require(self, key: str) -> Any:
        agent = self.load(key)
        if agent is None:
            raise DependencyMissing(f"The SLAI {self._specs[key].label} is not available", details={"reason": self._reasons.get(key)})
        return agent

    def reason(self, key: str) -> str | None:
        self.load(key)
        return self._reasons.get(key)

    def available(self, key: str) -> bool:
        return self.load(key) is not None

    def record(self, agent: str, operation: str, request_id: Any = None, ms: float | None = None, ok: bool = True) -> None:
        """One call SPADRA made to an agent: which, what for, its own request id, how long it took (ms) and whether it answered."""
        with self._lock:
            row: dict[str, Any] = {"agent": agent, "operation": operation, "request_id": request_id, "ok": bool(ok)}
            if ms is not None:
                row["ms"] = round(float(ms), 3)
            self.calls.append(row)
            del self.calls[:-200]

    def health(self) -> dict[str, Any]:
        """Aggregate outcomes and latency by operation over the retained calls."""
        with self._lock:
            calls = list(self.calls)
        groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for c in calls:
            groups.setdefault((c["agent"], c["operation"]), []).append(c)
        rows = []
        for (agent, op), cs in sorted(groups.items()):
            ms = sorted(float(c["ms"]) for c in cs if "ms" in c)
            row: dict[str, Any] = {"agent": agent, "operation": op, "calls": len(cs), "failures": sum(1 for c in cs if not c.get("ok", True)), "timed": len(ms)}
            if ms:
                row.update({"mean_ms": round(sum(ms) / len(ms), 3), "p95_ms": round(ms[min(len(ms) - 1, math.ceil(0.95 * len(ms)) - 1)], 3), "max_ms": round(ms[-1], 3)})
            rows.append(row)
        out: dict[str, Any] = {"operations": rows, "calls": len(calls), "basis": "the last 200 agent calls in this session"}
        return out

    def present(self, key):
        try:
            return importlib.util.find_spec(f"{AGENTS_PACKAGE}.{self._specs[key].module}") is not None
        except (ImportError, ValueError):
            return False

    def probe(self, key):
        try:
            self._import(f"{AGENTS_PACKAGE}.{self._specs[key].module}")
        except Exception as exc:
            return {"importable": False, "error": f"{type(exc).__name__}: {exc}"}
        return {"importable": True, "error": None}

    @contextmanager
    def timed(self, agent, operation):
        started = time.perf_counter()
        call = {}
        ok = False
        try:
            yield call
            ok = bool(call.get("ok", True))
        finally:
            self.record(agent, operation, call.get("request_id"), (time.perf_counter() - started) * 1000, ok)
