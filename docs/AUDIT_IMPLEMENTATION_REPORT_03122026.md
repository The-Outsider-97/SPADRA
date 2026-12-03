# SLAI + SPADRA audit implementation report, 3 December 2026

## Status in short

* The changes are written to `G:\GAIA\AI\SLAI`. **Nothing is committed or pushed.** No branch, PR or branch protection was touched.
* Everything below was run on **Linux, Python 3.12, headless Chromium (software GL)** on a copy of your working tree. **Nothing was run on Windows.**
* This is not a claim that the apps are production-ready. The brief's scope is not fully covered: see "Not done or not proven".

## Needs you first: API keys

| | |
|---|---|
| ID / priority | SEC-1 (P0), SEC-2 (P1) |
| Classification | Confirmed defect |
| Evidence | `.env` is tracked in `The-Outsider-97/SLAI`, which GitHub reports as public. Commit `008ecccb` (23 Mar 2025), reachable from remote branches, holds a long OpenAI-key-like value. The committed `HEAD` and `origin/main` values are short placeholders. Your **local** `.env` is modified and holds long values for OpenAI, Groq and Gemini. No value was printed, copied or tested. |
| Risk | The old key may have been harvested. One "commit all" would publish the current keys. |
| Not done | Rotating keys (only you can). Untracking `.env` (`git rm --cached .env` plus a `.gitignore` line) needs a commit and your permission. Removing it from history needs a history rewrite. |

## Fixed

| ID | P | Class | Problem and root cause | Change | Proof |
|---|---|---|---|---|---|
| REG-1 | P1 | Confirmed defect | Approval was not bound to what was previewed. | `assistant.py` `BOUND_FIELDS`, `proposal_digest`, `_require_unaltered`; consent and run re-check the SHA-256; `routes.py:949`, `regulations/api.py:127` require `proposal_sha256`; the ledger records it. | New cases in `test_proposal_lifecycle.py`, `test_regulation.py`; HTTP without it: 400, wrong: 409. |
| REG-2 | P1 | Confirmed defect | A change could reach elements the preview did not show. | The preview records a footprint and lists "also reaches"; execution rolls back if the real footprint differs. | `test_assistant.py`, `test_proposal_lifecycle.py`. |
| REG-3 | P1 | Confirmed defect (code reading) | After the commit host refused, the card stayed pending while the same key kept returning the refusal. | `commits.py:85` closes the proposal. | `test_regulation.py`. |
| REG-4 | P1 | Confirmed defect | Unverified rule data could read as "Complies". | `statusKey` (`regulation_ui.ts:37`) and `engine.py:207` label it unverified screening; dashed badge. | `regulation_ui.test.ts`. |
| REG-5 | P1 | Confirmed defect | `palette.ts` could not parse hex colours, so alert colours rendered as dark ink; a flagged door's outline was hidden inside its wall. | Hex parsing; an extra see-through outline pass in `view3d.ts:1396`. | 2 colour tests failed before, pass after; e2e measures fill and outline pixels. |
| DIM-1 | P1 | Confirmed defect | A double-click could place a dimension twice; weak snap feedback; no snapping to faces or axes; the 3D "+" button swallowed drags. | `view2d.ts` guard and snap feedback, `geom2d.ts:290` `edgeSnap`, `view3d.ts`. | New `dimensions.e2e.test.mjs` (10), `dimension_ui.test.ts`. |
| UI-1 | P2 | Confirmed defect | Modifier ribbon ungrouped; narrow menu bar. | Titled groups; narrow-width fix (`shell.ts`, `spadra.css`). | TS tests, e2e. |
| SGEO-1 | P1 | Confirmed defect | Solid cut/join results passed through 32-bit floats (trimesh's manifold adapter): error 5.5e-8 m at the origin, 3.0e-5 m at 1 km, 3.1 mm at 100 km; 20 of 408 valid bevels on a slanted solid failed. | `modifier_ops.py:38` `manifold_boolean` (64-bit), used by Booleans, face modifiers and `cutting.py:323`. | Before: 9 failures and 2 errors in the new tests. After: 0 m measured error, 408/408 bevels. |
| SGEO-2 | P1 | Confirmed defect | A cut very close to a corner gave an unactionable error; NaN or infinite plane input silently kept or dropped the box; huge normals overflowed. | `box_split.py`. The old leading phrase is kept because SPADRA classifies by it. | `test_box_split.py` (9 failures and 2 errors before). |
| SGEO-3 | | Already fixed | The historical "6 of 30 oblique cuts refused". | Stale doc bullet corrected. | `evaluate_impact`: 129 operations, 122 measured all within tolerance, 30/30 oblique, 7 refusals all predicted empty, oracle 40/40. |
| PERF-1 | P2 | Confirmed limitation, reduced | Repeated work per object: family geometry regenerated for each identical instance, and element-by-element lookups (quadratic). | `scene.py:138`, `transactions.py:131` (per-pass memo, nothing cached across calls); `elements.py` `select_meta`/`peek`; `forms.py:407`, `autorooms.py:287`, `families.py` (batch 1000). | Table below; 3 new SGEO tests prove a wrong instance is still rejected and nothing is shared. Existing batch-rollback tests pass. |
| TEST-1 | P1 | Confirmed defect | Baseline: 2 of 2916 Python tests and 18 of 300 browser tests failed. | Missing build requirement (`requirements-build.txt`), CADCon-dependent state, and browser tests out of step with the UI (moved Mirror tool, new close confirmations, duplicate tab names, ambiguous text matches, overlapping test geometry, the intended regulation re-read). | Final counts below. |
| TEST-2 | P2 | Confirmed defect (flaky, also on unchanged code: 2 of 5 runs) | The door/window browser test computed a click position before the view shrank (399 to 330 px) when the new door's timeline panel loaded. | The test waits for the panel. Assertions unchanged. | 8 of 8 repeats pass. |

## Performance (same 2-core Linux VM; milliseconds, p50 / p95)

| Elements | Place one: before → after | Move one | Change a shared type | Read 3D scene (after) | Serialize (after) |
|---|---|---|---|---|---|
| 100 | 28/34 → 11/17 | 45/60 → 15/27 | 93/96 → 21/26 | 18/21 | 93/114 |
| 300 | 92/136 → 32/57 | 147/231 → 53/70 | 211/289 → 61/81 | 54/80 | 249/394 |
| 1,000 | 333/451 → 112/222 | 502/577 → 173/395 | 930/1164 → 217/465 | 190/253 | 828/993 |
| 5,000 | not measured → 581/665 | → 1130/1588 | → 3285/4231 | 2283/3454 | 4751/5566 |

* Placing 300 doors one command at a time: 17.3 s → 6.1 s (an earlier repeat: 5.2 s). 100: 1.56 s → 0.68 s.
* Peak memory: 104 MB at 5,000. Undo: about 0.1 ms. Count and widths were checked after each type edit and undo: no failures.
* Timings on this VM vary noticeably between runs. Read-scene was not a target; its before/after differences are noise.
* Still slow at 5,000. Each command validates the whole scene about three times. **Browser frame time was not measured.**
* Re-run: `python -m applications.SPADRA.tests.benchmark_scale --place 100,300 --json scale.json`

## Tests deleted (your request)

| Deleted | Reason |
|---|---|
| `applications/SPADRA/tests/routes.py` | Not a test: an old copy of `routes.py` that nothing imports; it had no route the real file lacks. |
| `test_lazy_package_export` in `tests/agents/test_experimentation_agent.py` | Identical to the same test in `test_experimentation_architecture.py`. |

Replaced, not deleted: the browser test "requires Enter to commit a dimension" checked behaviour that commit `742b468` intentionally changed; it now checks that the third click places exactly one dimension. A scan for identical or shadowed tests found no others. Tests that skip because of installed or missing optional libraries were kept.

## VQC removed (later request: "I don't need vqc anymore")

* Deleted: `src/agents/qnn/variational_classifier.py`, `src/agents/qnn/models/vqc/` (3 files), `tests/test_vqc.py`, `tests/test_vqc_trainer.py`.
* Edited: `src/agents/qnn_agent.py` (the classifier capability, three methods and the `classify` mode), `quantum_config.yaml` (`vqc` section), the QNN `README.md`.
* Kept: the "UCI Wine Quality" entry in `data/approved_datasets.json`, a general dataset approval.
* Checked: on the Linux copy with identical files, the QNN agent was created and its infer, evaluate and train modes each returned success. No VQC references were found in `src`, `tests` or `data` there. There is no QNN agent test file in `tests/`, so no wider QNN suite was run.
* Backup: `applications\spadra_sync\audit_20261203\vqc_removed.tgz`. Not committed.

## Test results

| Suite | Before | After |
|---|---|---|
| SPADRA Python (`unittest discover`) | 2916, 2 failures, 7 skipped | 2926 OK, 7 skipped |
| SGEO + experimentation (`pytest`) | not baselined | 783 passed, 1 skipped, 141 subtests |
| TypeScript unit | 418/418 | 427/427; typecheck and build OK |
| Browser end-to-end | 300: 282 pass, 18 fail | 312: 312 pass, 0 fail (final full run) |

Line-ending restoration happened after the full Python run; afterwards 270 key SPADRA tests, the 783, typecheck and the 427 were run again on the delivered bytes. On your computer's Linux workspace only a compile check of the Python files was meaningful (its libraries are too old or missing for the tests).

## Not done or not proven

1. **Windows**: not run. Run the commands below.
2. **GitHub is behind your computer**: your SLAI branch is 71 commits ahead of `origin/main`, and `origin/main` lacks `sgeo/box_split.py`. A fresh SPADRA + SLAI checkout from GitHub `main` is not equivalent to what was tested.
3. **CI gates (P1, confirmed by reading the files, not changed, no Actions run)**: SPADRA's workflows cannot work on the standalone repository (`environment.yml` is missing; the build needs `../tools` and the tests need SLAI; the publish job targets a `private` package; Python 3.9 is below SLAI's 3.10). SLAI's full `ci.yml` does not trigger for `main`, and `spatial-formats.yml` triggers only for `SLAI-v.2.4`. Fixing this depends on item 2 and on which branch you consider current.
4. **Full SLAI Python suite**: not run. Collecting `tests/` on the Linux copy (before the VQC removal below) found 2528 tests, and 11 files failed to load. Eight need libraries not installed there (3 torch, 2 websocket, 2 sklearn, 1 phonenumbers). `test_splanner.py` and `test_train_slailm_recovery.py` failed because my copy lacked files that exist on your computer. The eleventh, `test_vqc_trainer.py`, has since been removed with VQC.
5. **Geometry audit**: face operations on upright and slanted solids were probed directly; layered walls, openings, roof attachments, voids, materials and host relationships rely on existing tests. SLAI PR #108 (public page) describes the face-modifier work present in this tree; its diff was not reviewed.
6. **Modeller and accessibility (brief section 5)**: no new dedicated audit of cursor creation, sub-element modes, six views, keyboard parity or high DPI beyond the existing tests.
7. **Communication security (section 6)**: SPADRA's side fails closed without an operator policy (code reading and existing tests); signing, replay and rotation were not exercised end to end.
8. **Dimensioning limits**: door and window jambs are not snap targets; no dimensions in elevations, sections, 3D, sketch, Profiler or Modeller; deleting a middle chain segment leaves a gap.
9. **View jump (P3)**: the 3D view shrinks about 69 px when the first selected element loads its timeline panel; a fast second click can miss.
10. **Intermittent**: the curtain-wall double-click browser test failed once in an earlier full run, then passed 6 of 6 alone and in the final full run; cause not established.

## Your files

* Originals of everything replaced: `applications\spadra_sync\audit_20261203\originals_before_apply.tgz`. State before this task: `baseline_tree.tgz` in the same folder.
* Your earlier uncommitted Modeller work was preserved; the shipped `dist` is rebuilt from it plus these changes.

## Check on Windows (PowerShell)

```powershell
cd G:\GAIA\AI\SLAI
python -m pip install -r applications\SPADRA\requirements.txt
python -m unittest discover -s applications/SPADRA/tests -t .
python -m pip install pytest
python -m pytest tests/spatial_formats -q
cd applications\SPADRA
npm test
npm run build
cd ..\..
python -m applications.SPADRA
```
