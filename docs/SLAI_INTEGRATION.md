# SPADRA and SLAI integration evidence

SPADRA base `f314899` and SLAI `e8e6287` were tested with SPADRA installed at `applications/SPADRA`. The latter was the November 29 active SLAI branch head. SLAI main was `f4d8dff` from November 15. The changes are in SPADRA. Existing project packages, replay checkpoints and project manifests require no migration.

## Performance

Linux, Python 3.12.14, real SGEO projects and SLAI Spatial Agent. Both checkouts ran the same benchmark. Each project was synchronized once, then one wall was resized ten times. Timings cover synchronization after the edit. They exclude command execution, rendering and the initial index build. Both benchmark processes shared the host with other work. The call counts were identical across all ten edits within each case.

| Walls | Calls per edit before → after | Median ms before → after | Maximum ms before → after |
|---:|---:|---:|---:|
| 3 | 3 → 1 | 5.09 → 1.70 | 6.83 → 2.11 |
| 20 | 20 → 1 | 161.37 → 6.24 | 377.60 → 7.84 |
| 60 | 60 → 1 | 826.89 → 18.39 | 910.93 → 39.65 |

After 450 proposed and rejected wall creations, both versions retained 200 conversation messages. The proposal index retained 450 entries before and 200 after. Median request-plus-rejection time changed from 33.95 to 33.27 ms. The 95th percentile increased from 41.07 to 47.75 ms in these runs. Entry counts measure retention directly. They do not establish a process-wide RAM reduction.

Reproduce with `python -m applications.SPADRA.tests.benchmark_assistant` from the SLAI root. To reproduce the baseline, use the same script with the original SPADRA checkout on the Python path. The harness emits all spatial samples.

## Responsibilities and verification

| Assignment section | Status | Implementation, evidence and outstanding work |
|---|---|---|
| 1–2. Integration and baseline | Partially implemented | Compared active repository heads, traced native agent calls and measured two reproducible workloads. Other resource baselines remain open. |
| 3. Discovery, collaboration and context | Partially implemented | The agents dialog uses the SLAI factory source manifest in addition to curated application adapters. Unadapted agents remain inactive. Spatial queries use revision-bound label data and per-entity bounds. General task decomposition, cost-sensitive routing and conflict resolution remain open. See agent_hub.py, spatial_bridge.py and test_agents.py. |
| 4. Controlled learning | Partially implemented | Project-scoped, opt-in counting of the person's own decisions (`assistance.py`): per kind of finding or proposal, stored in the project file, retention configurable, readable, correctable per kind and resettable. Counts only; no SLAI LearningSignal or LearningMemory is used and no model is trained. Effect after enough decisions (at least three): a dismissed kind is listed last and not raised unasked; errors are never held back. The report states that no improvement is measured. Still open: a validated outcome dataset and any measured improvement, authority and consent for training a model, retention enforcement beyond the stated period. |
| 5. Memory | Partially implemented | Bounded proposal retention and request traces, reusable spatial signatures, project-session approval invalidation, and application-scoped Profiler sessions. Provenance retries stay with the originating project. Retry queues are in memory and can grow during a prolonged storage outage. Semantic/procedural retrieval, memory migration and crash-durable retries remain open. |
| 6. Communication | Partially implemented | Request traces are isolated and bounded. SLAI Communication exposes an authorized sender and encrypted SLDC journal. `comm_authorization.py` now connects SPADRA to it fail-closed: an operator-written policy file read on every decision, a sender fixed by configuration, payload minimisation, and a durable send ledger with cancellation and bounded retry (see Communication authorization below; 20 tests against the real encrypted journal and a real Governance boundary). Nothing is sent until the operator configures it and the host supplies a delivery route; no SPADRA feature sends messages by itself yet. Key storage stays with SLAI's service directory (SPADRA holds no keys). At SLAI e8e6287, BaseAgent.broadcast still calls SharedMemory.set directly. Worker, tool, export and delegation enforcement remain open. |
| 7. Scheduling and orchestration | Partially implemented | Fixed assistant intents continue to route to deterministic commands or specific native agents. Per-query spatial synchronization is serialized with queries. Workload-based dispatch, general asynchronous cancellation and new-agent delegation remain open. |
| 8. Speed | Partially implemented | Only changed AABB payloads reach the agent. Repeated reads of a synchronized revision reuse project cache data. A new revision still scans SGEO bounds. Large mixed BIM models, UI latency, startup, GPU, I/O and inference costs require measurements. |
| 9. Native formats | Partially implemented | Real SGEO edits, SDRW section rollback, and project save/open are exercised. Failure to decompress a corrupt SDRW is reported through Profiler's existing domain error. Native encrypted SLDC communication is tested in SLAI, and a SPADRA sender-to-recipient path (policy, journal, recipient callback, ledger) is tested end to end here. It has not been run against a real recipient route or an authenticated host adapter. |
| 10. Predictive assistance | Partially implemented | Existing geometry checks, connection diagnoses and bounded spatial analyses remain available. Calibrated predictions, cross-domain evidence and notification precision remain open. |
| 11. Governance, provenance and regulations | Partially implemented | Structured spatial, engineering, simulation, optimization, animation and observability task dispatch consults an installed SLAI AgentGate before execution and applies its release policy. Typed subservices and all worker/export paths have not been certified. Standalone startup does not install a gate. Each recorder owns its lineage store with Shared Memory publication disabled. A real deny decision and project-isolated retry are tested. NL, Aruba and US regulatory coverage, policy applicability, and legally authoritative compliance remain unverified. |
| 12. Interface | Partially implemented | Existing agent list, review, cancellation, status and undo paths are live. The four assistance modes (Disabled, Manual, Assisted, Proactive) are selectable per project in the assistant panel, with suggestions and learning controls. Verified here with unit and route tests and a headless Chrome walk-through; not yet in the repository's automated browser suite or on the Windows desktop. |
| 13. Transactions and recovery | Partially implemented | Command groups retain the first state of each touched document and roll back on execution or verification exceptions. Prior undo/redo history survives a failed group. Reopening the same project invalidates prior consent. Native command, HTTP and browser tests cover the approval flow. Power-loss and distributed delivery recovery remain open. |
| 14. Benchmarks | Partially implemented | See measured results above. These are small synthetic wall projects. No representative production-scale dataset, longitudinal recommendation labels, GPU/VRAM or target Windows desktop measurements were available in this run. |
| 15. Verification | Partially implemented | Real installed agents, HTTP, browser assistant flows, and baseline-versus-changed Python suites were exercised. Outstanding gates include production data, the assistance modes on Windows and in the automated browser suite, governed worker/export paths and prolonged failure recovery. |
| 16–18. Priorities, deliverables and release | Partially implemented | README, User Guide, this matrix and repeatable workload are supplied. P0 still has unresolved authority and recovery gaps. P1 and P2 remain open. |

The native SLAI gate requires a trusted host to supply identity, policy and enforcement mode. Installing a permissive authority in SPADRA would make deployment-specific authorization decisions on the operator's behalf. An end-to-end enforcement test must exercise an actual bound sender, deny and revoke decisions at execution time, recipient delivery, and failure recovery under that host configuration. `tests/test_comm_authorization.py` does that with a test-supplied delivery route and a real `EffectBoundary` in enforce mode; it cannot stand in for the deployment's own identity provider, policy and recipient route.

## Communication authorization (operator guide)

SPADRA does not choose who may be told what: that is the operator's decision. `comm_authorization.py` is the SPADRA side of SLAI Communication and refuses to work until the operator has provided all of the following.

1. **A service directory** created with SLAI's own tool (`python -m src.communication --service-dir <dir> init`), outside the Git checkout, with owner-only permissions. SPADRA never creates or initialises it and holds no keys: the root and archive keys stay in SLAI's `service.env`.
2. **The root fingerprint**, verified independently, in `SLAI_COMM_TRUSTED_ROOT`; the directory in `SLAI_COMM_SERVICE_DIR`.
3. **A policy file** (`SPADRA_COMM_POLICY`), JSON, owned by the operator and not writable by anyone else (checked from the file mode on Linux and macOS and from the access list on Windows, including the folders above it; a file that others can change is refused, and `GET /api/communication` names the account and the command that takes the right away):

```json
{"schema": "spadra.communication-policy.v1", "sender": "spadra", "revoked": false,
 "rules": [{"recipient": "planner", "kinds": ["event"], "classifications": ["internal"], "sessions": ["*"], "fields": ["element", "action"]}]}
```

   Only `sessions` accepts `*`. `fields` lists the only payload fields that leave SPADRA for that recipient; others are removed before the message is authorised, journalled or delivered, and the ledger records their names. Setting `"revoked": true`, deleting a rule, or making the file unreadable or malformed denies everything at the next check. SLAI checks twice for each message (before the journal write and again before delivery), and the file is read both times.
4. **A ledger directory** (`SPADRA_COMM_OUTBOX`), and optionally `SPADRA_COMM_SENDER` (default `spadra`). The policy must name the same sender.
5. **A delivery route**, supplied by the host in code: `comm_authorization.shared(deliver)` with `deliver(recipient, record)` that reaches an authenticated recipient. SPADRA supplies none and never writes to Shared Memory directly.

`GET /api/communication` says what is still missing (without secrets) or, once connected, lists the ledger. `POST /api/communication/cancel` cancels an undelivered entry. Sending and retrying are Python calls (`bridge.send`, `bridge.retry`) because a retry needs the original payload: the ledger keeps metadata and a SHA-256 of the payload, never the message body, which lives only in SLAI's encrypted journal.

Several SPADRA processes may share one ledger. Writing it, and each attempt to send, is under a lock between processes; the operating system releases it when a process dies. An attempt is closed as `uncertain` only when no living process holds it. A send that cannot get its lock answers `busy`, and one whose ledger cannot be written answers `ledger_unavailable`; neither sends anything. If the recipient was reached but writing the outcome failed, the answer is still what happened, with `"recorded": false`, and the next start asks SLAI's own journal what became of the message instead of sending it again.

Outcomes: `delivered`; `denied` (refused before anything was written); `not_dispatched` (journalled, delivery route never called, for example a revocation between the two checks); `uncertain` (the route was called and did not return normally, so the recipient may have the message); `cancelled`; `rejected` (not a valid message). `denied` and `not_dispatched` entries may be retried up to three attempts; an `uncertain` entry is retried only with `confirm_duplicate=True`, because that can deliver twice. A cancel is final, also when it arrives after the journal write.

Verified in `tests/test_comm_authorization.py`: fail-closed startup and status; default deny; sender fixed by configuration; revoked, malformed, wildcard, wrong-sender and group-writable policies; payload minimisation with no values in the ledger; revocation and cancel between journal and delivery; retry, duplicate confirmation and attempt bound; a torn ledger line after a crash; Governance in enforce mode (no governed context denies before anything is written, a lease withdrawn in flight stops delivery, another agent's context is refused); the two routes on a real server.

Not verified and not claimed: binding the SPADRA process to an operating-system or Governance identity (the host's composition root issues the sender); a real recipient route; the access-list check on a real Windows disk (it was run with Windows Python under Wine, and its rules against recorded access lists); crash recovery of the journal itself beyond what SLAI tests. The ledger is not tamper-evident; SLAI's signed audit is the authoritative record of dispatch. Only the SLAI Communication path is covered: worker, tool, export and delegation enforcement are still open.

## Regression results for implementation commit 6edf851

| Verification | Result |
|---|---|
| SPADRA Python discovery from the SLAI root | 2,358 run, 2,346 passed, 12 skipped, zero failures or errors |
| TypeScript type checking | Passed |
| TypeScript unit tests | 228 passed using Node's test runner with the tsx loader. The npm wrapper's Unix-socket listener was unavailable in this environment. |
| Assistant browser suite | 12 passed against a running SPADRA server with real agent-backed dialogs in headless Chromium on Linux |
| SLAI Governance runtime suite | 20 passed |
| SLAI Communication native and unit suites | 26 run, 25 passed, one skipped |
| SLAI native SLDC suites | 194 passed, six skipped, one failed. The future-format preview of a malformed heading contains a null level field. The compatibility contract expects that field to be absent. The failure is in the shared SLAI source. |

The original SPADRA run exposed stale Provenance role assertions, a Profiler session leak and an intermittent SDRW decompression error. The CADCon registry test also required the actual submodule at the commit pinned by SLAI. The final run used that submodule. Development runs caught two implementation regressions involving the shared call recorder and undoing design alternatives individually. Both regression tests pass on the implementation commit.

## Which SLAI this SPADRA works with

`configs/slai_compat.json` records the SLAI release SPADRA was tested with, and the content of every SLAI file it depends on. Run from the SLAI root:

- `python -m applications.SPADRA.tests.compat_gate --pinned`: is this checkout that release, and do the contract tests pass on it? It refuses a checkout that differs.
- `python -m applications.SPADRA.tests.compat_gate --moving`: what differs from that release here, and do the same contract tests pass anyway?
- `python -m applications.SPADRA.tests.compat_gate --pin`: record this checkout as the new release, after both passed.

The contract tests use SLAI's real modules: SPADRA is started, used, stopped and started again as a real program; it is started with the agents, Communication and the optional libraries missing; and the native formats, commits, history and Communication are exercised. `.github/workflows/spadra-ci.yml` runs both gates on Linux and Windows.

## Who owns which geometry and numbers

Reviewed on 24 December 2026. No code was merged, because no two parts were found to do the same job.

| Part | Owns |
|---|---|
| SLAI `src/utils/spatial_formats` | The SGEO, SDRW and SLDC files: schema, validation, atomic writing, transforms. SPADRA has no second reader or writer. |
| `project.py`, `elements.py` | The building model and its commands, in metres. |
| `modeller/` | Free-form modelling with its own history. `modeller/sgeo_io.py` stores it through SLAI's SGEO document and does not define a format. |
| `numerics.py` | What a number from outside may be (finite, unit, range) and how a refusal is worded. It does no geometry. |
| `recon_features.py`, `modeller/recon_apply.py` | The first measures, the second builds and compares. |

Several files have their own three-line vector helpers (`_dot`, `_cross`, `_unit`). They look alike, but differ in what counts as zero length (exactly 0, 1e-12, or the tool's own tolerance) and in the error the user gets. Merging them would change results at the edges and save about forty lines, so they stay.
