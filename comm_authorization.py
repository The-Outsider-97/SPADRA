"""SPADRA's side of SLAI Communication authorization.

SLAI Communication (``src/communication``) supplies an authorized, sender-bound ``AgentCommunication`` and an encrypted, signed SLDC journal. It deliberately
supplies **no** policy, no identity and no recipient route: those belong to the trusted host. This module is how SPADRA plugs into that without making the
host's decisions for it.

What SPADRA adds (and nothing else):

* **Fail closed.** Nothing is created, installed or defaulted. Without an operator-initialised service directory, its independently pinned root, an
  operator-written policy file and a host-supplied delivery route, :func:`from_environment` raises :class:`CommunicationUnavailable` saying which is missing.
  There is no permissive policy and no direct ``SharedMemory`` broadcast.
* **Operator policy, read on every decision.** The policy file names the sender it is written for and, per recipient, the message kinds, classifications and sessions that may be sent and the
  payload fields that may leave SPADRA. It is read again each time SLAI asks (SLAI asks twice per message: before the journal write and before delivery),
  so revoking a recipient or a rule takes effect at the next check, including between those two. An unreadable, malformed or group/world-writable policy
  denies everything.
* **Sender binding.** The sender id comes from the operator's configuration; callers of :meth:`CommunicationBridge.send` cannot choose it.
* **Data minimisation.** Payload fields the policy does not list are removed before the record is authorised, journalled or delivered, and the ledger names what
  was removed (never the values).
* **A durable ledger with cancellation and bounded retry.** Every attempt is written (and fsynced) to ``outbox.jsonl`` *before* the step it describes, with
  metadata only: ids, recipient, kind, state, attempt counts, a SHA-256 of the payload. Message bodies live only in SLAI's encrypted journal. Retrying needs the
  caller to supply the same payload again (checked against the hash), because SPADRA does not keep a plaintext copy.

What this does **not** do, and cannot prove from here: bind the sending *process* to an operating-system or Governance identity (the host's composition root
does that when it creates the sender), verify NTFS ACLs, route to an authenticated recipient (``deliver`` is the host's), or protect against code running in
the same process. See ``docs/SLAI_INTEGRATION.md``.

Delivery states: ``submitted`` (written, nothing else yet), ``delivered``, ``denied`` (policy, cancellation or Governance refused it; nothing was sent),
``not_dispatched`` (the message was journalled but the delivery route was never invoked), ``uncertain`` (the delivery route was invoked and did not return
normally, so the recipient may or may not have it), ``cancelled``. Only ``denied`` and ``not_dispatched`` may be retried freely; retrying ``uncertain`` can
deliver twice and needs ``confirm_duplicate=True``. An attempt that a crash left without an outcome is closed as ``uncertain`` or ``not_dispatched``
when the next bridge opens the ledger.
"""
from __future__ import annotations

import hashlib
import json
import os
import stat
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping
from uuid import uuid4

__all__ = ["CommunicationUnavailable", "CommunicationBridge", "from_environment", "status", "shared", "reset_shared", "POLICY_SCHEMA", "ENV"]

POLICY_SCHEMA = "spadra.communication-policy.v1"
ENV = {"service": "SLAI_COMM_SERVICE_DIR", "root": "SLAI_COMM_TRUSTED_ROOT", "policy": "SPADRA_COMM_POLICY", "outbox": "SPADRA_COMM_OUTBOX", "sender": "SPADRA_COMM_SENDER"}
MAX_ATTEMPTS = 3
RETRYABLE = frozenset({"denied", "not_dispatched"})
FINAL = frozenset({"delivered", "cancelled"})


class CommunicationUnavailable(RuntimeError):
    """SPADRA cannot send: something the trusted host must provide is missing. ``missing`` lists what, in words an operator can act on."""

    def __init__(self, missing: list[str]):
        super().__init__("; ".join(missing))
        self.missing = list(missing)


# ------------------------------------------------------------------------------------------------------------------------- policy
def load_policy(path: Path) -> dict[str, Any]:
    """The validated policy. Raises ``PermissionError`` for anything the operator should fix; callers treat every exception as a denial."""
    path = Path(path)
    info = path.stat()
    if os.name == "posix":
        if not stat.S_ISREG(info.st_mode) or info.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
            raise PermissionError("the communication policy must be a regular file that only its owner can write")
        if info.st_uid not in (0, os.geteuid()):
            raise PermissionError("the communication policy must belong to this user or root")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("schema") != POLICY_SCHEMA:
        raise PermissionError("unsupported communication policy")
    if not isinstance(data.get("sender"), str) or not data["sender"] or not isinstance(data.get("revoked", False), bool):
        raise PermissionError("invalid communication policy")
    rules = data.get("rules")
    if not isinstance(rules, list):
        raise PermissionError("invalid communication policy")
    for rule in rules:
        if not isinstance(rule, dict) or not isinstance(rule.get("recipient"), str):
            raise PermissionError("invalid communication policy rule")
        for key in ("kinds", "classifications", "sessions", "fields"):
            value = rule.get(key)
            if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value):
                raise PermissionError(f"invalid communication policy rule: {key}")
        if "*" in rule["recipient"] or "*" in rule["kinds"] or "*" in rule["classifications"] or "*" in rule["fields"]:
            raise PermissionError("wildcards are allowed only for sessions")
    return data


def _rule_for(policy: Mapping[str, Any], record: Mapping[str, Any]) -> Mapping[str, Any] | None:
    if policy.get("revoked"):
        return None
    for rule in policy["rules"]:
        if (rule["recipient"] == record["recipient"] and record["kind"] in rule["kinds"] and record["classification"] in rule["classifications"]
                and ("*" in rule["sessions"] or record["session_id"] in rule["sessions"])):
            return rule
    return None


# ------------------------------------------------------------------------------------------------------------------------- ledger
class Ledger:
    """Append-only JSON-lines record of what SPADRA tried to send. Metadata only. One process at a time (a lock inside the process; the file is not locked across processes)."""

    def __init__(self, directory: Path):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.path = self.directory / "outbox.jsonl"
        self._lock = threading.RLock()

    def write(self, entry: str, event: str, **fields: Any) -> None:
        row = {"at": datetime.now(timezone.utc).isoformat(), "entry": entry, "event": event, **fields}
        line = json.dumps(row, ensure_ascii=True, separators=(",", ":")) + "\n"
        data = line.encode("ascii")
        with self._lock:
            if self._torn():
                data = b"\n" + data             # keep a half-written line from a crash apart, so this row is not lost with it
            fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            try:
                view = memoryview(data)
                while view:
                    view = view[os.write(fd, view):]
                os.fsync(fd)
            finally:
                os.close(fd)

    def _torn(self) -> bool:
        """Whether the file ends in the middle of a line."""
        try:
            with self.path.open("rb") as stream:
                stream.seek(-1, os.SEEK_END)
                return stream.read(1) != b"\n"
        except OSError:                              # no file yet, or an empty one
            return False

    def recover_interrupted(self) -> None:
        """Close every attempt an earlier run left without an outcome. Call only before this process sends anything.

        ``dispatch_started`` is written before the route is touched: with it the recipient may have the message (``uncertain``), without it the route was
        never invoked (``not_dispatched``).
        """
        for entry, cur in self.entries().items():
            if cur["state"] == "submitted" and "recipient" in cur:
                state = "uncertain" if cur["dispatch_started"] else "not_dispatched"
                self.write(entry, "outcome", state=state, reason="interrupted before the outcome was recorded")

    def rows(self) -> list[dict[str, Any]]:
        with self._lock:
            if not self.path.exists():
                return []
            out = []
            for line in self.path.read_text(encoding="ascii").splitlines():
                try:
                    out.append(json.loads(line))
                except ValueError:                       # a torn last line after a crash: ignored, everything before it still stands
                    continue
            return out

    def entries(self) -> dict[str, dict[str, Any]]:
        """Each entry's current state, replayed from the rows."""
        out: dict[str, dict[str, Any]] = {}
        for row in self.rows():
            cur = out.setdefault(row["entry"], {"id": row["entry"], "state": "submitted", "attempts": 0, "message_ids": [], "dispatch_started": False})
            event = row["event"]
            if event == "submitted":
                cur.update({k: row[k] for k in ("recipient", "kind", "session_id", "classification", "payload_sha256", "dropped_fields", "submitted_at") if k in row}, submitted_at=row["at"])
            elif event == "attempt":
                cur["attempts"] += 1
                cur["dispatch_started"] = False
                cur["state"] = "cancelled" if cur.get("cancelled") else "submitted"
            elif event == "journalled":
                cur["message_ids"].append(row["message_id"])
            elif event == "dispatch_started":
                cur["dispatch_started"] = True
            elif event == "outcome":
                if row["state"] == "delivered" or not cur.get("cancelled"):         # a cancel is final unless delivery really happened first
                    cur["state"] = row["state"]
                    cur["reason"] = row.get("reason")
            elif event == "cancelled":
                cur["cancelled"] = True
                cur["state"] = "cancelled"
                cur["reason"] = row.get("reason")
        return out

    def cancelled(self, entry: str) -> bool:
        return self.entries().get(entry, {}).get("state") == "cancelled"


def _digest(payload: Mapping[str, Any]) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=True, separators=(",", ":"), allow_nan=False).encode("ascii")).hexdigest()


# ------------------------------------------------------------------------------------------------------------------------- bridge
class CommunicationBridge:
    """Sends from one operator-named sender, through SLAI's ``AgentCommunication``, under the operator's policy file.

    ``journal`` is SLAI's ``CommunicationJournal`` (a trusted-process object); ``deliver(recipient, record)`` is the host's route to the authenticated recipient.
    Build it with :func:`from_environment` unless a host composes it itself (a test does).
    """

    def __init__(self, journal: Any, deliver: Callable[[str, dict], None], policy_path: Path, outbox_dir: Path, sender: str = "spadra", *, max_attempts: int = MAX_ATTEMPTS):
        from src.communication import AgentCommunication                      # imported here: SPADRA also runs without a SLAI checkout
        self.sender = sender
        self.policy_path = Path(policy_path)
        self.ledger = Ledger(outbox_dir)
        self.ledger.recover_interrupted()
        self.max_attempts = max_attempts
        self._deliver = deliver
        self._journal = journal
        self._lock = threading.RLock()
        self._client = AgentCommunication(sender, journal, self._authorize, self._sanitize, self._dispatch)

    # -- the three callbacks SLAI's AgentCommunication takes -----------------------------------------------------------------
    def _authorize(self, record: dict) -> bool:
        try:
            if record["sender"] != self.sender:
                return False
            policy = load_policy(self.policy_path)
            if policy["sender"] != self.sender or _rule_for(policy, record) is None:             # a policy written for another sender is not a licence for this one
                return False
            correlation = record.get("correlation_id")
            return not (correlation and self.ledger.cancelled(correlation))   # read again at every check, so a cancel lands between journal and delivery too
        except Exception:                                                     # noqa: BLE001 - anything unreadable or unexpected is a denial
            return False

    def _sanitize(self, record: dict) -> dict:
        try:
            policy = load_policy(self.policy_path)
        except Exception:                                                     # noqa: BLE001 - an unreadable policy permits nothing
            raise PermissionError("communication policy unavailable") from None
        rule = _rule_for(policy, record) if policy["sender"] == self.sender else None
        allowed = set(rule["fields"]) if rule else set()
        return {**record, "payload": {k: v for k, v in record["payload"].items() if k in allowed}}

    def _dispatch(self, recipient: str, record: dict) -> None:
        self.ledger.write(record["correlation_id"], "dispatch_started", message_id=record["id"])     # durable intent before the route is touched
        self._deliver(recipient, record)

    # -- public ---------------------------------------------------------------------------------------------------------------
    def send(self, recipient: str, kind: str, payload: dict[str, Any], *, session_id: str, classification: str = "internal", task_id: str | None = None) -> dict[str, Any]:
        """Send one message. Always returns ``{"ok", "entry", "state", ...}``; it does not raise for a refusal."""
        entry = uuid4().hex
        try:
            digest = _digest(payload)
        except Exception:                                                     # noqa: BLE001
            return {"ok": False, "entry": entry, "state": "rejected", "reason": "the payload is not valid"}
        try:
            policy = load_policy(self.policy_path)
            rule = _rule_for(policy, {"recipient": recipient, "kind": kind, "classification": classification, "session_id": session_id}) if policy["sender"] == self.sender else None
        except Exception:                                                     # noqa: BLE001 - an unreadable policy permits nothing
            rule = None
        dropped = sorted(k for k in payload if rule is None or k not in rule["fields"]) if isinstance(payload, dict) else []
        self.ledger.write(entry, "submitted", recipient=recipient, kind=kind, session_id=session_id, classification=classification, payload_sha256=digest, dropped_fields=dropped)
        return self._attempt(entry, recipient, kind, payload, session_id, classification, task_id)

    def retry(self, entry: str, payload: dict[str, Any], *, confirm_duplicate: bool = False) -> dict[str, Any]:
        """Send an earlier entry again with the same payload. Free for ``denied`` / ``not_dispatched``; ``uncertain`` needs ``confirm_duplicate``; never for delivered or cancelled."""
        with self._lock:
            cur = self.ledger.entries().get(entry)
            if cur is None or "recipient" not in cur:
                return {"ok": False, "entry": entry, "state": "unknown", "reason": "no such entry"}
            if cur["state"] in FINAL:
                return {"ok": False, "entry": entry, "state": cur["state"], "reason": f"a {cur['state']} entry is not retried"}
            if cur["state"] == "uncertain" and not confirm_duplicate:
                return {"ok": False, "entry": entry, "state": "uncertain", "reason": "the recipient may already have it; confirm_duplicate=True accepts a possible duplicate"}
            if cur["state"] not in RETRYABLE | {"uncertain"}:
                return {"ok": False, "entry": entry, "state": cur["state"], "reason": "an attempt is still in progress"}
            if cur["attempts"] >= self.max_attempts:
                return {"ok": False, "entry": entry, "state": cur["state"], "reason": f"{self.max_attempts} attempts were already made"}
            try:
                if _digest(payload) != cur["payload_sha256"]:
                    return {"ok": False, "entry": entry, "state": cur["state"], "reason": "the payload is not the one that was first submitted"}
            except Exception:                                                 # noqa: BLE001
                return {"ok": False, "entry": entry, "state": cur["state"], "reason": "the payload is not valid"}
            return self._attempt(entry, cur["recipient"], cur["kind"], payload, cur["session_id"], cur["classification"], None)

    def cancel(self, entry: str, reason: str = "cancelled by the operator") -> dict[str, Any]:
        """Stop an entry that has not been delivered. Effective at the very next policy check, including the one just before delivery. A delivered entry cannot be cancelled."""
        with self._lock:
            cur = self.ledger.entries().get(entry)
            if cur is None:
                return {"ok": False, "entry": entry, "state": "unknown", "reason": "no such entry"}
            if cur["state"] == "delivered":
                return {"ok": False, "entry": entry, "state": "delivered", "reason": "already delivered"}
            self.ledger.write(entry, "cancelled", reason=str(reason)[:200])
            return {"ok": True, "entry": entry, "state": "cancelled"}

    def entries(self) -> list[dict[str, Any]]:
        return sorted(self.ledger.entries().values(), key=lambda e: e.get("submitted_at", ""))

    # -- one attempt ----------------------------------------------------------------------------------------------------------
    def _attempt(self, entry: str, recipient: str, kind: str, payload: dict[str, Any], session_id: str, classification: str, task_id: str | None) -> dict[str, Any]:
        from src.communication import DeliveryError
        self.ledger.write(entry, "attempt")
        try:
            message_id = self._client.send(recipient, kind, payload, session_id=session_id, task_id=task_id, correlation_id=entry, classification=classification)
        except DeliveryError as exc:
            self.ledger.write(entry, "journalled", message_id=exc.message_id)
            state = "uncertain" if self.ledger.entries()[entry]["dispatch_started"] else "not_dispatched"
            self.ledger.write(entry, "outcome", state=state, reason="delivery did not complete")
            return {"ok": False, "entry": entry, "state": state, "message_id": exc.message_id, "reason": "delivery did not complete"}
        except PermissionError:
            self.ledger.write(entry, "outcome", state="denied", reason="refused by policy, cancellation or governance")
            return {"ok": False, "entry": entry, "state": "denied", "reason": "refused by policy, cancellation or governance"}
        except Exception:                                                     # noqa: BLE001 - a malformed message or a failing journal: nothing was delivered
            self.ledger.write(entry, "outcome", state="rejected", reason="the message was not accepted")
            return {"ok": False, "entry": entry, "state": "rejected", "reason": "the message was not accepted"}
        self.ledger.write(entry, "journalled", message_id=message_id)
        self.ledger.write(entry, "outcome", state="delivered")
        return {"ok": True, "entry": entry, "state": "delivered", "message_id": message_id}


# ------------------------------------------------------------------------------------------------------------------------- environment
def _missing(env: Mapping[str, str], has_route: bool) -> list[str]:
    """Everything the operator or host has still to provide. Reads the environment and the file system; creates nothing."""
    missing: list[str] = []
    service, pin, policy, outbox = (env.get(ENV[k], "").strip() for k in ("service", "root", "policy", "outbox"))
    for key, value, what in (("service", service, "the SLAI Communication service directory (initialised by the operator)"),
                             ("root", pin, "the independently verified root fingerprint of that service"),
                             ("policy", policy, "the operator's communication policy file"),
                             ("outbox", outbox, "a directory for SPADRA's send ledger")):
        if not value:
            missing.append(f"{ENV[key]}: {what}")
    if service and not Path(service).is_dir():
        missing.append(f"{ENV['service']} does not name an existing directory")
    if policy and not Path(policy).is_file():
        missing.append(f"{ENV['policy']} does not name an existing file")
    try:
        from src.communication.communication_storage import CommunicationJournal        # noqa: F401
    except Exception:                                                         # noqa: BLE001 - no SLAI checkout, or cryptography is missing
        missing.append("SLAI Communication cannot be imported on this computer")
    if not has_route:
        missing.append("a delivery route to an authenticated recipient, supplied by the host")
    return missing


def from_environment(deliver: Callable[[str, dict], None] | None = None, env: Mapping[str, str] | None = None) -> CommunicationBridge:
    """The bridge the operator has configured, or :class:`CommunicationUnavailable` naming everything still missing. Nothing is created or initialised here
    except SPADRA's own outbox directory once everything else is present."""
    env = os.environ if env is None else env
    missing = _missing(env, deliver is not None)
    if missing:
        raise CommunicationUnavailable(missing)
    from src.communication.communication_storage import CommunicationJournal
    try:
        journal = CommunicationJournal(Path(env[ENV["service"]].strip()), env[ENV["root"]].strip())
        return CommunicationBridge(journal, deliver, Path(env[ENV["policy"]].strip()), Path(env[ENV["outbox"]].strip()),             # type: ignore[arg-type]
                                   env.get(ENV["sender"], "spadra").strip() or "spadra")
    except Exception as exc:                                                  # noqa: BLE001 - a wrong pin or a service the current identity cannot open
        raise CommunicationUnavailable([f"the communication service could not be opened ({type(exc).__name__})"]) from None


_SHARED: dict[str, Any] = {}
_SHARED_LOCK = threading.Lock()


def shared(deliver: Callable[[str, dict], None] | None = None) -> CommunicationBridge:
    """The process-wide bridge. The host registers its delivery route on the first call; later calls reuse the bridge."""
    with _SHARED_LOCK:
        if "bridge" not in _SHARED:
            _SHARED["bridge"] = from_environment(deliver)
        return _SHARED["bridge"]


def reset_shared() -> None:
    with _SHARED_LOCK:
        _SHARED.clear()


def status(env: Mapping[str, str] | None = None) -> dict[str, Any]:
    """What an operator needs to know, never a secret: whether SPADRA can send and, if not, what is still missing. A delivery route belongs to the host, so it is reported apart."""
    env = os.environ if env is None else env
    sender = env.get(ENV["sender"], "spadra").strip() or "spadra"
    bridge = _SHARED.get("bridge")
    if bridge is not None:
        return {"enabled": True, "sender": bridge.sender, "entries": len(bridge.entries()), "missing": []}
    missing = _missing(env, True)
    return {"enabled": False, "sender": sender, "entries": 0, "missing": missing, "needs_host_route": True,
            "note": "Nothing is sent until the operator has configured every item above and the host has registered a delivery route."}
