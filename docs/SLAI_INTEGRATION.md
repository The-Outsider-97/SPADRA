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
| 4. Controlled learning | Blocked for production use | No SPADRA learning authority, user-scoped training consent and retention configuration or validated outcome dataset was identified. The existing SLAI LearningSignal and LearningMemory APIs alone do not establish authorization or improvement. Project-specific correction, reset and measured adaptation remain open. |
| 5. Memory | Partially implemented | Bounded proposal retention and request traces, reusable spatial signatures, project-session approval invalidation, and application-scoped Profiler sessions. Provenance retries stay with the originating project. Retry queues are in memory and can grow during a prolonged storage outage. Semantic/procedural retrieval, memory migration and crash-durable retries remain open. |
| 6. Communication | Partially implemented | Request traces are isolated and bounded. SLAI Communication exposes an authorized sender and encrypted SLDC journal. SPADRA does not yet provision sender-bound delivery, key storage or durable cancellation/retry. At SLAI e8e6287, BaseAgent.broadcast still calls SharedMemory.set directly. Worker, tool, export and delegation enforcement remain open. |
| 7. Scheduling and orchestration | Partially implemented | Fixed assistant intents continue to route to deterministic commands or specific native agents. Per-query spatial synchronization is serialized with queries. Workload-based dispatch, general asynchronous cancellation and new-agent delegation remain open. |
| 8. Speed | Partially implemented | Only changed AABB payloads reach the agent. Repeated reads of a synchronized revision reuse project cache data. A new revision still scans SGEO bounds. Large mixed BIM models, UI latency, startup, GPU, I/O and inference costs require measurements. |
| 9. Native formats | Partially implemented | Real SGEO edits, SDRW section rollback, and project save/open are exercised. Failure to decompress a corrupt SDRW is reported through Profiler's existing domain error. Native encrypted SLDC communication is tested in SLAI; a SPADRA sender-to-recipient integration remains open. |
| 10. Predictive assistance | Partially implemented | Existing geometry checks, connection diagnoses and bounded spatial analyses remain available. Calibrated predictions, cross-domain evidence and notification precision remain open. |
| 11. Governance, provenance and regulations | Partially implemented | Structured spatial, engineering, simulation, optimization, animation and observability task dispatch consults an installed SLAI AgentGate before execution and applies its release policy. Typed subservices and all worker/export paths have not been certified. Standalone startup does not install a gate. Each recorder owns its lineage store with Shared Memory publication disabled. A real deny decision and project-isolated retry are tested. NL, Aruba and US regulatory coverage, policy applicability, and legally authoritative compliance remain unverified. |
| 12. Interface | Partially implemented | Existing agent list, review, cancellation, status and undo paths are live. Four selectable assistance modes and learning controls remain open. |
| 13. Transactions and recovery | Partially implemented | Command groups retain the first state of each touched document and roll back on execution or verification exceptions. Prior undo/redo history survives a failed group. Reopening the same project invalidates prior consent. Native command, HTTP and browser tests cover the approval flow. Power-loss and distributed delivery recovery remain open. |
| 14. Benchmarks | Partially implemented | See measured results above. These are small synthetic wall projects. No representative production-scale dataset, longitudinal recommendation labels, GPU/VRAM or target Windows desktop measurements were available in this run. |
| 15. Verification | Partially implemented | Real installed agents, HTTP, browser assistant flows, and baseline-versus-changed Python suites were exercised. Outstanding gates include production data, all assistance modes, governed worker/export paths and prolonged failure recovery. |
| 16–18. Priorities, deliverables and release | Partially implemented | README, User Guide, this matrix and repeatable workload are supplied. P0 still has unresolved authority and recovery gaps. P1 and P2 remain open. |

The native SLAI gate requires a trusted host to supply identity, policy and enforcement mode. Installing a permissive authority in SPADRA would make deployment-specific authorization decisions on the operator's behalf. An end-to-end enforcement test must exercise an actual bound sender, deny and revoke decisions at execution time, recipient delivery, and failure recovery under that host configuration.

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
