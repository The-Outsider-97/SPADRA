# SPADRA — P0/P1 completion report (2026-12-21)

Request: implement `SPADRA_Research_Implementation_Prompt_2026-12-18.md` (typed numeric integrity, spatial feasibility, authoritative feedback, recovery integrity, and construction-feature recovery from meshes and point clouds), with a benchmark, and match the GitHub repository to the desktop. A second round (2026-12-21) closed the items the first round had left partly done: export of a recovered part to SGEO and SDRW, the 3D preview / Reject / lineage in the dialog, opt-in strict mode, crash recovery of unsaved work (autosave), and recovery of non-convex footprints and of bosses.

Everything below was measured on this code. Where something was **not** run or is a limit, it says so (see *What was not done* and *Limits*).

## 1. Evidence of the starting state

| Item | Value |
|---|---|
| SPADRA repository | `https://github.com/The-Outsider-97/SPADRA.git`, nested at `applications/SPADRA/.git` of the SLAI desktop folder |
| Local branch / HEAD before the work | `claude/review-gpt-dimensions-regulation-20261202`, `b9f89aa` (2026-12-02), working tree mostly uncommitted |
| `origin/main` | `9dac4f4` (2026-12-18), 24 commits ahead of the merge-base `7f8ba51` |
| Desktop tree vs `origin/main` | equal, except the desktop-only Fluff Creature game export (`modeller/gameexport.py` and edits to `modeller/{api,model,ops,render}.py`); `tests/routes.py` existed only on GitHub and was restored |
| SLAI | branch `desktop-sync-20261204`, `c8c30da9` (2026-12-15), 45 commits behind `origin/SLAI-v.2.5` (`ffc6e109`). SLAI was **not modified**; SPADRA is not tracked by SLAI |
| Baseline suite | 161 Python test modules, 3094 tests, 15 skipped (missing optional packages), before the work |
| Environment | Linux VM, Python 3.10.12, numpy 2.2.6, 4 CPUs, Node 22 |

The two research manuscripts named in the prompt (NumCAD, "Beyond the Final Surface") were **not** treated as evidence and no code was copied from outside. Their claims remain unverified here; nothing in this work depends on them.

## 2. Requirement matrix

| Prompt requirement | Where | Status |
|---|---|---|
| Typed numeric integrity, extending existing mechanisms (no second schema) | `numerics.py`: payload scan, SGEO-evaluated `quantity()` (unit and dimension checked), `describe()` for structured command errors; `Project.execute` calls it first | Done |
| Spatial feasibility without banning partial or through-cut features | `supervised.py` `spatial.opening_outside_host` proposal (uses `elements.opening_clearances`); a host is checked, a cut that is meant to go through is not refused. Opt-in **strict mode** makes the direct command refuse it too | Done |
| Commands must not quietly drop what they were given | strict mode: `numerics.Tracked` records which keys a command read; an unread key is refused with the operation, the key and a "did you mean" suggestion (`input.unknown_parameter`) | Done, opt-in (`strict: true`); default behaviour unchanged |
| Authoritative feedback loop (propose → preflight → isolated run → verify → commit or atomic rollback), structured errors, bounded retries, approval for confirmed dimensions | `supervised.run(..., protect, approve_changes, expected_revision, cancel, strict)`; statuses `needs_approval`, `cancelled`, `rolled_back`, `committed` | Done |
| Recovery integrity (rollback, undo/redo, autosave, revision-bound writes) | `expected_revision` on the supervised commit and on the accept route; unchanged `Project.execute` rollback/undo; **new** `Project.autosave` / `list_autosaves` / `recover_autosave` / `discard_autosaves`: a complete, hash-checked recovery copy of unsaved work, written every minute while there are changes, offered after a crash | Done |
| Associate disconnected regions without merging by proximity | `recon_features._associate`: coplanar regions grouped on evidence; one fitted cylinder split into holes by non-overlapping axial ranges, reported in `not_merged` with the alternative reading | Done |
| observed / candidate / validated / accepted | report `state`, `candidate.state`; `accepted` is set only by the accept route | Done |
| Editable SDRW/SGEO features | the accepted candidate becomes Modeller parameters, a profile body, an `extrude` bound to `BaseHeight`, hole cylinders with `boolean subtract` and boss cylinders with `boolean union` modifiers (one atomic op `apply_reconstruction`). **New**: `POST /api/reconstruct/features/export` writes an `.sgeo` (the same parametric model, reopened with its parameters) or an `.sdrw` plan (outline, holes, bosses, centre marks, diameters, a note). The state in the file is the one the server measured, never the client's claim | Done |
| Bounded deterministic least-squares refinement | `_refine_cylinder`: `scipy.optimize.least_squares`, bounded, seeded, time-capped, cancellable, never accepted if worse | Done |
| BIM-aware UI | `src/client/recon_features_ui.ts`, Model → *Recover features*: plan view and a turnable 3D preview of the rebuilt part, per-feature evidence and **lineage** (input → footprint ← walls → extrusion ← caps → each hole or boss ← cylinder, support, RMS, coverage, end plane), residuals, state badge, **Accept**, **Reject**, **Undo accept**, **Download .sgeo / .sdrw**. File → *Recover unsaved work…* | Done (no browser run; see section 7) |
| Report fragmentation and false merges separately | `score_features`, `score_bosses`; benchmark reports both | Done |
| P2 research gates | evaluated after P0/P1 | **Deferred** (section 6) |
| Native fixtures, gates, separate metrics, baseline comparison | `tests/benchmark_p0_p1.py` (426 fixtures: 200 numeric, 156 recovery, 70 BIM); manifest and results in `docs/` | Done (section 4) |
| Completion report, docs, migration notes, honest limits | this file, `docs/USER_GUIDE.md`, `README.md` | Done |

## 3. What changed (all under `applications/SPADRA/`)

New: `numerics.py`, `recon_features.py`, `recon_export.py`, `modeller/recon_apply.py`, `src/client/recon_features_ui.ts`, `tests/test_numerics.py`, `tests/test_recon_features.py`, `tests/test_autosave.py`, `tests/recon_part_fixtures.py`, `tests/benchmark_p0_p1.py`, `tests_ts/recon_features_ui.test.ts`, the two benchmark JSON files in `docs/`.
Modified: `project.py` (finite-number gate, structured `BadRequest` details, `strict`, autosave), `supervised.py` (`strict`), `routes.py` (analyze / preview / accept / export, autosave routes, `strict` on `/api/command` and `/api/exec/run`), `app.py` (autosave folder, recovery, discard on save), `elements.py` (`opening_clearances`, strict opening check), `modeller/session.py` (registers the op), `src/client/{shell,store,types,project_dialogs}.ts`, `tests_ts/project_dialogs.test.ts`, `dist/` (rebuilt; `dist/` is git-ignored except for files already tracked).

### A defect found in `origin/main` and fixed
`supervised.run` rolled back **every** successful creation command (`commit.nondeterministic`): it compared the fingerprint of an element created in the scratch copy with the id it had there, but the real commit gives the element a different id. Measured on the baseline: 0 of 10 valid door/window placements committed (all `rolled_back`). Fixed by pairing scratch and real ids by position; now 10 of 10 commit.

### Mistakes of mine found and corrected during verification
- The payload-wide magnitude cap (1e12) rejected a legitimate 6.3 m³ volume in mm³ (`test_modeller_api` failed). The payload gate is now a separate `PAYLOAD_LIMIT = 1e18`; typed SI quantities keep the 1e12 bound. A test covers both.
- My new `tests/recon_fixtures.py` overwrote an existing file of the same name used by `test_reconstruct`. The original was restored and mine renamed `tests/recon_part_fixtures.py`.
- A NaN inside an error's `details` could not be JSON-encoded and dropped the connection instead of answering 400 (found by the export test); values are now shown as text.
- Recovering unsaved work with "discard" deleted the very recovery copy it came from; the copy now stays until the recovered project is saved (test).
- The convex path of the footprint accepted the **bounding rectangle** of an L-shaped part (all points were inside it); validation caught it, but it should not have been offered. A fill check now refuses a footprint the caps do not fill (section 8).
- Giving `supervised.run` a wrapper with `**kw` hid `protect`, `approve_changes` and the other parameters from introspection; the benchmark read "protected elements: absent". The wrapper now has the full explicit signature, with a test.
- Boss end planes: bosses of nearly equal height share one plane, and testing the whole plane against one boss's circle failed (found on held-out seeds, 2 of 3 bosses lost). Each connected region of the plane is now tried on its own (test).

## 4. Verification

### Tests
| Suite | Result |
|---|---|
| Python, 164 modules | 162 modules run as separate `python -m unittest` processes: 3137 tests, all OK except `test_startup`, which failed once because the built client was older than the sources; after `npm run build`-equivalent it passes (38 of 38). `test_recon_features` (50) was run by class: OK. `test_impact` (22) was run by class: OK. Total about 3209 tests, 0 failures, 5 skipped (optional packages) |
| `test_impact.Evaluation` | Takes over 170 s per call on this mount because `impact.learned_prediction` globs the whole app folder, including `node_modules`, for every case (existing behaviour, not changed). I ran all 129 cases in three chunks with that probe cached (runner only, repo code unchanged): 129 operations, 124 measured, 5 refused as predicted empty, 0 predictions outside bounds, 0 unexplained refusals, oracle 40 of 40. The five tests of the class pass |
| TypeScript typecheck | `tsc -p tsconfig.json`: clean |
| TypeScript unit tests | `tsx --test tests_ts/*.test.ts`: 443 passed, 0 failed |
| Client build | `node ../tools/build/build-static.mjs`: built; `test_startup` checks that the build matches the sources |
| Browser (Playwright) e2e | **Not run**: no browser is installed in the sandbox |
| Windows / Python 3.13 | **Not run** |

New tests: `test_numerics` (31), `test_recon_features` (50), `test_autosave` (12), `recon_features_ui.test.ts` (10), `project_dialogs.test.ts` (7, two new).

### Benchmark (`tests/benchmark_p0_p1.py`; 426 fixtures, seed 20261218; results in `docs/P0_P1_BENCHMARK_RESULTS_21122026.json`, fixture list and input digests in `docs/P0_P1_BENCHMARK_MANIFEST_21122026.json`)
The same file ran on a checkout of `origin/main` as the baseline. A capability the baseline lacks is *absent*, not failed. No single score is formed. The first round used 350 fixtures; this round added 20 strict-mode, 30 non-convex and 24 boss fixtures and replaced 3 L-shaped "out of scope" fixtures (L-shapes are now in scope) with 2 shapes that are still out of scope and 1 more of another kind.

**Numeric (200: 160 invalid inputs into 12 real commands, 40 valid extremes)**

| | Baseline | Now |
|---|---|---|
| Invalid inputs rejected | 160/160 | 160/160 |
| State unchanged after rejection | 160/160 | 160/160 |
| Error names operation, parameter, expected, actual, remediation | 0/160 | 160/160 |
| Offending parameter named | 153/160 | 160/160 |
| Valid extremes accepted | 40/40 | 40/40 |
| Crashes | 0 | 0 |

**BIM / transaction (70)**

| | Baseline | Now |
|---|---|---|
| Valid opening placements committed through `supervised.run` | 0/10 (all falsely rolled back) | 10/10 |
| Opening beyond its host wall: held for confirmation / refused | 0 / 1 | 9 / 1; after confirmation 9/9 inside the wall; none silently clipped |
| Protected elements held for approval, unchanged until approved, committed after approval | capability absent | 10/10, 10/10, 10/10 |
| Locked-dimension changes | 0 | 0 (5 refused, 5 moved with the locked value held) |
| Stale-revision write rejected, state unchanged | 10/10 (via `Project.execute` only) | 10/10 (also through the supervised pipeline) |
| NaN refused, rollback exact, undo/redo exact, save/reopen equal | 10/10 each | 10/10 each |
| **Strict mode**, direct opening beyond its wall: refused with a structured `spatial.opening_outside_host`, state unchanged; the same opening placed inside accepted; default (non-strict) behaviour unchanged | capability absent | 10/10, 10/10, 10/10, 10/10 |
| **Strict mode**, a misspelt parameter (`heigth`, `thikness`, `strat`, …): refused with `input.unknown_parameter`, the right name suggested, state unchanged; without strict it is silently ignored as before | capability absent | 10/10, 10/10, 10/10; ignored without strict 10/10 |

**Recovery (156; no baseline: the capability did not exist)**

| | Result |
|---|---|
| In scope (134 fixtures, 222 true holes) | 221 recovered: recall 0.996, precision 1.0; fragmentation 0, false merges 0 |
| Recall by family | exact meshes, polygons, oriented clouds, coaxial opposed holes, non-convex, non-convex clouds, boss and boss clouds 1.0; unoriented clouds 0.95 (one hole of 10 fixtures) |
| **Non-convex footprints** (30: L, T, U, Z outlines, 20 exact meshes and 10 noisy oriented clouds, half rotated) | 30/30 candidates, **30/30 validated**, outline corners equal to the truth 30/30, footprint area error median 4e-8, max 7e-5 (relative); hole recall 1.0; IoU min 0.99991 on the 20 exact meshes |
| **Bosses** (24 fixtures, 32 bosses, standing on the top or the bottom cap, with holes, 16 exact meshes and 8 noisy clouds) | 32/32 recovered with radius and height, precision 1.0, 0 false merges, 0 fragmentation; **24/24 validated**; IoU min 0.99997 on the 16 exact meshes |
| Below the sampling resolution (10 fixtures, holes of radius 0.6–1.6 mm) | recall 0.4; 0 invented holes |
| Out of scope (12: discs, spheres, a tapered body, internal cavities, rounded corners, a filleted L, domed and conical boss ends) | 0 invented holes, 0 invented bosses; 5 candidates built, **0 validated** |
| Candidates validated | 137 of 149; every validated one is a closed solid |
| IoU on the 86 exact meshes that have one | min 0.99991, median 0.99999; 86/86 ≥ 0.99 |
| Chamfer of the 137 validated candidates (fixture units, mm) | median 0.146, p95 0.309, max 0.361 |
| Hausdorff of validated candidates | median 0.57, p95 1.77, max 2.25 |
| 95th-percentile surface distance of validated candidates | median 0.29, p95 0.91, max 1.05 |
| Unvalidated candidates (12: 5 out of scope, 6 with a below-resolution hole they could not see, 1 unoriented cloud) | Chamfer up to 0.32 and Hausdorff up to 15.0 — they fail the gates, as intended |
| Latency | analysis median 1.2 s, p95 1.6 s; analysis plus validation median 4.1 s, p95 10.4 s |
| Peak memory (traced, 23 sampled fixtures) | median 67 MB, max 87 MB |

**Held-out checks (not part of the benchmark; seeds never used while developing).** 40 fresh non-convex fixtures (L/T/U/Z, exact and cloud): 40/40 validated, corners exact, recall 1.0, area error max 1.5e-4. 40 fresh boss fixtures: 40/40 validated, 69/69 bosses, recall 1.0. A first set of boss seeds found one failure (bosses of near-equal height, section 3); it was fixed and a second fresh set was run afterwards. The 5-sample-spacing minimum for an outline wall (below) was chosen after 2 of the 30 benchmark non-convex fixtures failed with a stray patch of noise; the non-convex held-out set was run after that choice.

Gates in the prompt: 100% validity of accepted geometry — met (0 validated candidates that are not closed solids; the accept route refuses a failed validation unless the caller explicitly overrides); IoU ≥ 0.99 on exact synthetic cases — met (86/86); zero locked-dimension changes — met (0).

What "validated" means: the rebuilt part agrees with the input to the stated tolerance (Chamfer, 95th percentile, no input left unexplained, nothing invented, IoU when the input is a closed mesh). It is **not** a statement about the true original part: a hole below the sampling resolution is not seen, so a candidate without it can validate. The gate thresholds are engineering choices, written in `modeller/recon_apply.GATES`; they were adjusted once during development after a candidate missing an 8 mm-deep blind hole passed IoU and Chamfer alone (the "explained" and "not invented" gates were added), and that case is a test.

### Autosave (crash recovery of unsaved work)
Examined first: the Modeller already had autosave and crash recovery; the BIM project had only atomic saves and `.backups/` of the previous *saved* version, nothing for unsaved in-memory changes. Added: while a project has unsaved changes, `Project.autosave` writes a complete project folder under `<data dir>/autosave/<project id>/` every minute (no write if nothing changed since the last one; the saved project, its `dirty` flag, revision and undo history are untouched). Every file is hashed; the marker with the hashes is written **last**, so a write that was interrupted has no marker and is never offered, and the previous complete copy stays until the new one is complete (the newest two are kept). Opening one verifies each hash (a changed byte is refused as damaged) and opens it as a new, unsaved copy with a new id; the copy it came from stays until that project is saved, then every copy for it is removed. Tested with 12 tests, including an interrupted write, a damaged file, path-like ids, a simulated process death followed by recovery through the API, and saving. Not tested: a real power cut, a full disk, or two SPADRA processes sharing one data folder.

## 5. Migration notes
- `Project.execute` now refuses `NaN`, infinities and numbers beyond 1e18 anywhere in a request, before the command runs (nothing changes). A `BadRequest` from a command now carries `details.issues[]` with `op`, `parameter`, `expected`, `actual`, `remediation` and `details.operation`. Existing messages are unchanged; clients reading `details` get more keys.
- `Project.execute(..., strict=False)`, `supervised.run(..., strict=False)`, and `strict` in the bodies of `/api/command` and `/api/exec/run`. Off by default: nothing that worked before changes. On, a parameter the command never read, or an opening whose offset leaves its wall, is refused (nothing changes).
- `supervised.run` accepts `protect`, `approve_changes`, `expected_revision`, `cancel`, and can return `needs_approval` and `cancelled`. Callers that ignore the new statuses should treat anything other than `committed` as "not applied". `/api/exec/run` passes the first three.
- New routes: `POST /api/reconstruct/features/analyze` (read-only), `…/preview`, `…/accept` (requires a Modeller `session`, `expected_revision`; 409 on a stale revision or a failed validation), `…/export` (`format` sgeo or sdrw; with a `source` the server re-validates and records the state it measured); `POST /api/project/autosave`, `GET /api/project/autosaves`, `POST /api/project/autosave/recover`, `POST /api/project/autosave/discard`.
- The reconstruction candidate gained `bosses` (always present, possibly empty) and `base.outline_method`; both are additive. A candidate written before has no `bosses` and is read as having none.
- New Modeller op `apply_reconstruction` (one undo step); the candidate's unit must equal the model's unit.
- A new folder `autosave/` appears in the data directory (next to `projects/`); it holds only recovery copies and can be deleted.
- No data format changed; projects saved before open as before.

## 6. P2 research gates: deferred
The prompt says to evaluate research ideas only after P0/P1 and to defer them when the evidence is insufficient. It is insufficient: both manuscripts are unverified, no implementation was available to compare, and the synthetic fixtures here do not stand in for real scans. Nothing from them is used or claimed.

## 7. What was not done
- No browser (e2e) run, no Windows or Python 3.13 run, no real-world scan data (all recovery fixtures are synthetic, generated with trimesh and manifold3d). The recovery dialog, the 3D preview and the unsaved-work dialog were built, type-checked and unit-tested (parsing, labels, lineage text, shading, timers, the recovery request), but not exercised by hand in a browser.
- Autosave was exercised against real files and the HTTP routes, not against a real crash of the server process, a full disk, or two processes on one data folder.
- SLAI was not touched; the desktop SLAI branch remains 45 commits behind `origin/SLAI-v.2.5`.
- The GitHub push (section 9).

## 8. Limits (kept honest)
- Scope is **prismatic parts**: one footprint extruded between two parallel planes, with cylindrical holes parallel to the extrusion and cylindrical bosses standing on a cap. The footprint may be non-convex (L, T, U, Z) if every wall is planar and meets its neighbours at corners. Oblique holes or bosses, internal cavities, curved, rounded, chamfered or tapered walls, domed or conical boss ends, a boss that does not stand on a cap, and outlines the walls do not close are reported as `unsupported` with the measured reason, never guessed.
- Outline from walls: a wall patch shorter than 5 sample spacings is not read as an edge (it cannot be told from noise), so a real jog or step that short makes the outline refuse. That threshold was set after seeing the benchmark (above), not before. A non-convex outline is accepted only if no more than 3% of the footprint (away from its edge and from holes) is without a cap point, and 0.1% of the points may lie outside it.
- A boss needs its flat end plane observed inside its circle; its height is measured to that plane. A boss and a hole may not overlap, and a boss on a face that is not a cap is not modelled.
- Features smaller than the sampling resolution are missed (recall 0.4 on the below-resolution fixtures).
- For a point cloud without oriented normals, "hole or boss" is decided by the prism hypothesis (recorded in `evidence.polarity_basis`), and a cylinder that leaves the part is a boss; one of ten such fixtures lost a hole.
- IoU is unavailable for point-cloud inputs (not a closed solid); validation then rests on the distance and coverage gates.
- Equal shape is not proof of design history: the candidate is one editable reconstruction, and alternatives are listed where the evidence allows more than one. "Top" and "bottom" are relative to the recovered frame, whose axis may point either way along the part's own.
- Strict mode is opt-in. Commands called without it still behave as before: `model.add_door` / `add_window` silently clamp an offset beyond the wall and unknown keys are silently ignored (benchmark: 9 of 9, and 10 of 10, baseline and default now). Strict mode relies on a command *reading* its parameters through the dictionary it is given; a command that copies the whole dictionary first would mark every key as read and so never report an unknown key (none of the commands in the benchmark does, but this was not audited for all of them).
- Recovery copies do not carry the provenance history; that is written beside the project on a real save.
- Tolerances (`numerics.TOLERANCES`) and the recovery gates are engineering choices with stated reasons, not standards.

## 9. GitHub sync
The work is committed locally on top of `origin/main` (`9dac4f4`), on branch `desktop-sync-20261221` of `applications/SPADRA/.git`: the first round as one commit (`45f3600`) and this round as a second. Both are fast-forwards: `origin/main...HEAD` is 0 behind. **They have not been pushed**: the sandbox this work ran in allows `git fetch` and clone but refuses `git push` (HTTP 403, "only git clone, git fetch and plain downloads from GitHub work here"), and a second route through a push-enabled repository attachment was declined. To finish, run from the SPADRA folder on your own computer:

`git push origin desktop-sync-20261221:main`

The commits have no force and rewrite no history. They also carry the desktop-only Fluff Creature game export, and `tests/routes.py` (an old copy of `routes.py` that exists only on GitHub) was restored, not deleted. The previous local branch `claude/review-gpt-dimensions-regulation-20261202` was left untouched. No `.env` or credential file is in the commits.
