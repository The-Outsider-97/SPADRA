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
  caller to supply the same payload again (checked against the hash), because SPADRA does not keep a plaintext copy. The entry id is the message's
  ``correlation_id`` on every attempt, so it is the durable execution id a recipient can recognise a repeat by.
* **One attempt at a time, across processes.** An attempt holds an operating-system lock beside the ledger from before its first row until its outcome; the
  system releases it if the process dies. An attempt without an outcome is therefore closed only while that lock is held, which proves nobody is still
  running it: a second SPADRA that opens the same outbox can neither end nor repeat what the first one is sending. A cancel never waits for that lock.
* **Reconciliation before repetition.** SLAI's journal keeps its own record of every delivery. Whenever SPADRA's ledger lacks an outcome, or holds an
  ``uncertain`` one, the journal is asked first: a delivery it knows was completed (or that an operator settled with ``CommunicationRuntime.reconcile``) is
  recorded as such and never sent again.
* **File permissions.** The policy and the ledger's folder must not be changeable by other accounts: mode bits and owner on POSIX, the NTFS access list on Windows.

What this does **not** do, and cannot prove from here: bind the sending *process* to an operating-system or Governance identity (the host's composition root
does that when it creates the sender), route to an authenticated recipient (``deliver`` is the host's), or protect against code running in the same
process. See ``docs/SLAI_INTEGRATION.md``.

Delivery states: ``submitted`` (written, nothing else yet), ``delivered``, ``denied`` (policy, cancellation or Governance refused it; nothing was sent),
``not_dispatched`` (the message was journalled but the delivery route was never invoked), ``uncertain`` (the delivery route was invoked and did not return
normally, so the recipient may or may not have it), ``cancelled``. Only ``denied`` and ``not_dispatched`` may be retried freely; retrying ``uncertain`` can
deliver twice and needs ``confirm_duplicate=True``. An attempt that a crash left without an outcome is closed by the next process that gets the attempt lock:
as SLAI's journal recorded it or else as ``uncertain`` / ``not_dispatched``. ``busy`` is an answer, not a state: another process was sending and nothing was
written. ``ledger_unavailable`` likewise: the ledger could not be written, so nothing was sent.
"""
from __future__ import annotations

import hashlib
import json
import os
import stat
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping
from uuid import uuid4

from .utils.process_lock import LockBusy, available as locks_available, process_lock

__all__ = ["CommunicationUnavailable", "CommunicationBridge", "from_environment", "status", "shared", "reset_shared", "POLICY_SCHEMA", "ENV"]

POLICY_SCHEMA = "spadra.communication-policy.v1"
ENV = {"service": "SLAI_COMM_SERVICE_DIR", "root": "SLAI_COMM_TRUSTED_ROOT", "policy": "SPADRA_COMM_POLICY", "outbox": "SPADRA_COMM_OUTBOX", "sender": "SPADRA_COMM_SENDER"}
MAX_ATTEMPTS = 3
ATTEMPT_LOCK_SECONDS = 15.0        # how long a send waits for another process's attempt before it answers "busy"
WRITE_LOCK_SECONDS = 10.0          # a row is one short write; longer than this means the disk or the other process is stuck
RETRYABLE = frozenset({"denied", "not_dispatched"})
FINAL = frozenset({"delivered", "cancelled"})


class CommunicationUnavailable(RuntimeError):
    """SPADRA cannot send: something the trusted host must provide is missing. ``missing`` lists what, in words an operator can act on."""

    def __init__(self, missing: list[str]):
        super().__init__("; ".join(missing))
        self.missing = list(missing)


class LedgerBusy(RuntimeError):
    """Another process is in the middle of an attempt on the same ledger. Nothing was written."""


# ------------------------------------------------------------------------------------------------------------------------- file permissions
def _refuse_other_writers(path: Path, what: str) -> None:
    """Windows: ``PermissionError`` naming the accounts besides this one, SYSTEM and Administrators that could change ``path``. An access list that cannot be read is refused too."""
    from .utils import windows_acl as ACL
    try:
        others = ACL.untrusted_writers(path)
    except OSError as exc:
        raise PermissionError(f"the Windows permissions of {what} could not be read ({exc})") from exc
    if others:
        raise PermissionError(f"{what} can be changed by {', '.join(others)}; keep it to this account with: {ACL.remedy(path)}")


# ------------------------------------------------------------------------------------------------------------------------- policy
def _read_policy(path: Path) -> str:
    """The policy's text. On POSIX the checks are made on the opened file, so what is checked is what is read."""
    if os.name != "posix":
        if not stat.S_ISREG(path.stat().st_mode):
            raise PermissionError("the communication policy must be a regular file")
        if os.name == "nt":
            _refuse_other_writers(path, "the communication policy")
        return path.read_text(encoding="utf-8")
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
            raise PermissionError("the communication policy must be a regular file that only its owner can write")
        if info.st_uid not in (0, os.geteuid()):
            raise PermissionError("the communication policy must belong to this user or root")
        return handle.read().decode("utf-8")


def load_policy(path: Path) -> dict[str, Any]:
    """The validated policy. Raises ``PermissionError`` for anything the operator should fix; callers treat every exception as a denial."""
    data = json.loads(_read_policy(Path(path)))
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
def _private_folder(directory: Path) -> None:
    """Create the ledger's folder for this account alone, or check that an existing one cannot be changed by others."""
    fresh = not directory.exists()
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    if os.name == "nt":
        if fresh:
            from src.communication.communication_security import restrict_windows_acl        # SLAI's own rule for a private service folder
            restrict_windows_acl(directory)
        _refuse_other_writers(directory, "the send ledger's folder")
    elif os.name == "posix":
        info = directory.stat()
        if info.st_uid not in (0, os.geteuid()):
            raise PermissionError("the send ledger's folder must belong to this user or root")
        if info.st_mode & (stat.S_IWGRP | stat.S_IWOTH):                                    # a folder an earlier version made under a loose umask: it is ours, so close it
            os.chmod(directory, stat.S_IMODE(info.st_mode) & ~(stat.S_IWGRP | stat.S_IWOTH))


@contextmanager
def _process_lock(path: Path, timeout: float) -> Iterator[None]:
    try:
        with process_lock(path, timeout):
            yield
    except LockBusy as exc:
        raise LedgerBusy("another process is using the send ledger") from exc


class Ledger:
    """Append-only JSON-lines record of what SPADRA tried to send. Metadata only. Rows are written under a lock shared by every process that uses the folder; :meth:`attempt`
    is the longer lock one delivery holds from its first row to its outcome."""

    def __init__(self, directory: Path):
        self.directory = Path(directory)
        _private_folder(self.directory)
        self.path = self.directory / "outbox.jsonl"
        self._lock = threading.RLock()
        self._attempt_lock = threading.RLock()
        self._attempt_depth = 0
        self._write_depth = 0

    @contextmanager
    def attempt(self, timeout: float = ATTEMPT_LOCK_SECONDS) -> Iterator[bool]:
        """Hold the right to run a delivery attempt; ``LedgerBusy`` when another process keeps it past ``timeout``. Yields whether this is the outermost attempt of this
        thread (a delivery route that sends a message itself is inside one already)."""
        started = time.monotonic()
        if not self._attempt_lock.acquire(timeout=timeout):
            raise LedgerBusy("another delivery is still in progress")
        try:
            if self._attempt_depth:
                self._attempt_depth += 1
                try:
                    yield False
                finally:
                    self._attempt_depth -= 1
                return
            with _process_lock(self.directory / ".attempt.lock", max(0.0, timeout - (time.monotonic() - started))):
                self._attempt_depth = 1
                try:
                    yield True
                finally:
                    self._attempt_depth = 0
        finally:
            self._attempt_lock.release()

    @contextmanager
    def exclusive(self) -> Iterator[None]:
        """Hold the row lock, so that what is read here still stands when the row that depends on it is written."""
        with self._lock:
            if self._write_depth:
                yield
                return
            with _process_lock(self.directory / ".write.lock", WRITE_LOCK_SECONDS):
                self._write_depth = 1
                try:
                    yield
                finally:
                    self._write_depth = 0

    def write(self, entry: str, event: str, **fields: Any) -> None:
        row = {"at": datetime.now(timezone.utc).isoformat(), "entry": entry, "event": event, **fields}
        line = json.dumps(row, ensure_ascii=True, separators=(",", ":")) + "\n"
        data = line.encode("ascii")
        with self.exclusive():
            if self._torn():
                data = b"\n" + data             # keep a half-written line from a crash apart, so this row is not lost with it
            fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_BINARY", 0), 0o600)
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

    def recover_interrupted(self, settled: Callable[[Mapping[str, Any]], str | None] = lambda entry: None) -> None:
        """Close every attempt left without an outcome. Call only while holding :meth:`attempt`: that is what proves the attempt is not still running somewhere.

        ``settled`` is asked first what the journal knows. Without an answer: ``dispatch_started`` is written before the route is touched, so with it the recipient
        may have the message (``uncertain``) and without it the route was never invoked (``not_dispatched``).
        """
        for entry, cur in self.entries().items():
            if cur["state"] == "submitted" and "recipient" in cur:
                known = settled(cur) if cur["dispatch_started"] else None
                state = known or ("uncertain" if cur["dispatch_started"] else "not_dispatched")
                self.write(entry, "outcome", state=state, reason="established from the communication journal" if known else "interrupted before the outcome was recorded")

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
                if row["message_id"] not in cur["message_ids"]:
                    cur["message_ids"].append(row["message_id"])
            elif event == "dispatch_started":
                cur["dispatch_started"] = True
                if row.get("message_id") and row["message_id"] not in cur["message_ids"]:
                    cur["message_ids"].append(row["message_id"])
            elif event == "not_accepted":                                            # the route said it certainly did not take the message
                cur["dispatch_started"] = False
            elif event == "outcome":
                if row["state"] == "delivered" or not cur.get("cancelled"):         # a cancel is final unless delivery really happened first
                    cur["state"] = row["state"]
                    cur["reason"] = row.get("reason")
            elif event == "cancelled" and cur["state"] != "delivered":                # what was delivered cannot be cancelled afterwards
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
        self.max_attempts = max_attempts
        self._deliver = deliver
        self._journal = journal
        try:
            with self.ledger.attempt(timeout=0.0):
                self.ledger.recover_interrupted(self._settled)
        except LedgerBusy:
            pass                                                              # another process is sending right now: whoever gets the lock next closes what is left open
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

    def _dispatch(self, recipient: str, record: dict) -> Any:
        from src.communication import RetryableDelivery
        try:
            self.ledger.write(record["correlation_id"], "dispatch_started", message_id=record["id"])     # durable intent before the route is touched
        except (OSError, LedgerBusy) as exc:
            raise RetryableDelivery("the send ledger could not be written, so the route was not used") from exc
        try:
            return self._deliver(recipient, record)
        except RetryableDelivery:                                             # SLAI's word for "certainly not processed": free to retry, not uncertain
            self.ledger.write(record["correlation_id"], "not_accepted")
            raise

    def _settled(self, entry: Mapping[str, Any]) -> str | None:
        """What SLAI's journal has recorded about the entry's latest message: ``delivered``, ``not_dispatched``, or None when it cannot say either."""
        lookup = getattr(self._journal, "delivery_state", None)
        if lookup is None or not entry["message_ids"]:
            return None
        try:
            found = lookup(entry["message_ids"][-1])
        except Exception:                                                     # noqa: BLE001 - an unreadable journal establishes nothing
            return None
        delivery = found["delivery"] if found else None
        return "delivered" if delivery in ("returned", "acknowledged", "queued") else "not_dispatched" if delivery == "not_dispatched" else None

    @contextmanager
    def _attempting(self) -> Iterator[None]:
        with self.ledger.attempt() as outermost:
            if outermost:
                self.ledger.recover_interrupted(self._settled)
            yield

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
        try:
            with self._attempting():
                self.ledger.write(entry, "submitted", recipient=recipient, kind=kind, session_id=session_id, classification=classification, payload_sha256=digest, dropped_fields=dropped)
                return self._attempt(entry, recipient, kind, payload, session_id, classification, task_id)
        except LedgerBusy as exc:
            return {"ok": False, "entry": entry, "state": "busy", "reason": f"{exc}; nothing was sent"}
        except OSError as exc:                                                # the full disk or lost folder is met before anything is sent: no ledger, no message
            return {"ok": False, "entry": entry, "state": "ledger_unavailable", "reason": f"the send ledger could not be written ({exc.strerror or exc}); nothing was sent"}

    def retry(self, entry: str, payload: dict[str, Any], *, confirm_duplicate: bool = False) -> dict[str, Any]:
        """Send an earlier entry again with the same payload. Free for ``denied`` / ``not_dispatched``; ``uncertain`` needs ``confirm_duplicate``; never for delivered or cancelled."""
        try:
            with self._attempting():
                return self._retry(entry, payload, confirm_duplicate)
        except LedgerBusy as exc:
            return {"ok": False, "entry": entry, "state": "busy", "reason": f"{exc}; nothing was sent"}
        except OSError as exc:
            return {"ok": False, "entry": entry, "state": "ledger_unavailable", "reason": f"the send ledger could not be written ({exc.strerror or exc}); nothing was sent"}

    def _retry(self, entry: str, payload: dict[str, Any], confirm_duplicate: bool) -> dict[str, Any]:
        cur = self.ledger.entries().get(entry)
        if cur is None or "recipient" not in cur:
            return {"ok": False, "entry": entry, "state": "unknown", "reason": "no such entry"}
        if cur["state"] == "uncertain":                                       # SLAI's journal, or an operator through it, may have settled it since
            known = self._settled(cur)
            if known:
                self.ledger.write(entry, "outcome", state=known, reason="established from the communication journal")
                cur = {**cur, "state": known}
                if known == "delivered":
                    return {"ok": True, "entry": entry, "state": "delivered", "message_id": cur["message_ids"][-1], "reason": "it had already been delivered; nothing was sent again"}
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
        except Exception:                                                     # noqa: BLE001
            return {"ok": False, "entry": entry, "state": cur["state"], "reason": "the payload is not valid"}
        return self._attempt(entry, cur["recipient"], cur["kind"], payload, cur["session_id"], cur["classification"], None)

    def cancel(self, entry: str, reason: str = "cancelled by the operator") -> dict[str, Any]:
        """Stop an entry that has not been delivered. Effective at the very next policy check, including the one just before delivery. A delivered entry cannot be cancelled."""
        with self.ledger.exclusive():                                         # not the attempt lock: a cancel must land in the middle of a delivery
            cur = self.ledger.entries().get(entry)
            if cur is None:
                return {"ok": False, "entry": entry, "state": "unknown", "reason": "no such entry"}
            if cur["state"] == "delivered":
                return {"ok": False, "entry": entry, "state": "delivered", "reason": "already delivered"}
            self.ledger.write(entry, "cancelled", reason=str(reason)[:200])
            return {"ok": True, "entry": entry, "state": "cancelled"}

    def entries(self) -> list[dict[str, Any]]:
        """Every entry, the oldest first. One that looks as if it is still being sent is checked: when nobody holds the attempt lock its sender is gone, possibly since this bridge was made
        (Windows frees the locks of an ended process a moment later), and it is closed here instead of at the next send."""
        if any(e["state"] == "submitted" for e in self.ledger.entries().values()):
            try:
                with self.ledger.attempt(timeout=0.0) as outermost:
                    if outermost:
                        self.ledger.recover_interrupted(self._settled)
            except (LedgerBusy, OSError):
                pass                                                          # it really is being sent, or the ledger cannot be written now: shown as it stands
        return sorted(self.ledger.entries().values(), key=lambda e: e.get("submitted_at", ""))

    # -- one attempt ----------------------------------------------------------------------------------------------------------
    def _attempt(self, entry: str, recipient: str, kind: str, payload: dict[str, Any], session_id: str, classification: str, task_id: str | None) -> dict[str, Any]:
        from src.communication import DeliveryError
        self.ledger.write(entry, "attempt")
        try:
            message_id = self._client.send(recipient, kind, payload, session_id=session_id, task_id=task_id, correlation_id=entry, classification=classification)
        except DeliveryError as exc:
            cur = self.ledger.entries()[entry]
            state = (self._settled({"message_ids": [exc.message_id]}) or "uncertain") if cur["dispatch_started"] else "not_dispatched"
            recorded = self._close(entry, exc.message_id, state, "delivery did not complete" if state != "delivered" else "established from the communication journal")
            return {"ok": state == "delivered", "entry": entry, "state": state, "message_id": exc.message_id, "reason": "delivery did not complete", "recorded": recorded}
        except PermissionError:
            recorded = self._close(entry, None, "denied", "refused by policy, cancellation or governance")
            return {"ok": False, "entry": entry, "state": "denied", "reason": "refused by policy, cancellation or governance", "recorded": recorded}
        except Exception:                                                     # noqa: BLE001 - a malformed message or a failing journal: nothing was delivered
            recorded = self._close(entry, None, "rejected", "the message was not accepted")
            return {"ok": False, "entry": entry, "state": "rejected", "reason": "the message was not accepted", "recorded": recorded}
        recorded = self._close(entry, message_id, "delivered", None)
        return {"ok": True, "entry": entry, "state": "delivered", "message_id": message_id, "recorded": recorded}

    def _close(self, entry: str, message_id: str | None, state: str, reason: str | None) -> bool:
        """Record the outcome. False when the ledger cannot take it (a full disk): what happened has happened, so the caller is told the truth, and the row that is missing is
        written from SLAI's journal by the next attempt. It is never a reason to send again."""
        try:
            if message_id is not None:
                self.ledger.write(entry, "journalled", message_id=message_id)
            self.ledger.write(entry, "outcome", state=state, **({"reason": reason} if reason else {}))
            return True
        except (OSError, LedgerBusy):
            return False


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
    elif policy:
        try:
            load_policy(Path(policy))
        except (OSError, ValueError) as exc:                                  # PermissionError says what the operator should change; never the policy's content
            missing.append(f"{ENV['policy']} is not usable: {exc if isinstance(exc, PermissionError) else 'it is not valid JSON'}")
    try:
        from src.communication.communication_storage import CommunicationJournal        # noqa: F401
    except Exception:                                                         # noqa: BLE001 - no SLAI checkout, or cryptography is missing
        missing.append("SLAI Communication cannot be imported on this computer")
    if not locks_available():
        missing.append("the Python package portalocker (part of SLAI's own requirements) is not installed")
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
    except PermissionError as exc:
        raise CommunicationUnavailable([str(exc)]) from None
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
