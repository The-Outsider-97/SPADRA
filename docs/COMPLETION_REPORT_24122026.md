# Completion report, 24 December 2026

Mandate: `SLAI_SPADRA_Prompt_24_Dec_2026.md`. All changes are in SPADRA. No file of the SLAI core or `applications/tools` was changed: SLAI Communication 2.5 already settles activation and ambiguous outcomes. Nothing was committed or pushed.

**Not full readiness.** Everything that could be run passes, but three mandatory checks could not be run here; see *Open*.

## Revisions and environment

SPADRA `39fb5b1` (the desktop's uncommitted library work included and left alone); SLAI `68c920c` (`SLAI-v.2.5`, 2.5.0, still the newest on that branch) with the desktop's own `applications/tools/storage.py` and `test_core.py`.
Linux in the cloud, 2 processors, Python 3.12.13, Node 22.24.0, Chrome 159.0.8154.112. numpy 2.5.5, scipy 1.18.1, trimesh 5.2.6, manifold3d 3.5.5, shapely 2.2.0, cryptography 51.0.1, jsonschema 4.26.0, portalocker 4.5.0, fonttools 4.69.1, uharfbuzz 0.57.0, opencv 5.1.0.95, pdfplumber 0.11.11, ezdxf 1.4.5, ifcopenshell 0.9.0.post1. PyTorch was not installed.

## Checks on the finished code

| Command | Result |
|---|---|
| `npm ci`, `npm run typecheck`, `npm run build` | no errors, 0 known vulnerabilities |
| `npm test` | 466 passed |
| `python -m unittest applications.SPADRA.tests.<module>`, every module, two at a time | 3,358 run, 0 failed, 6 skipped (Windows-only checks, and "library is missing" checks where it is installed) |
| `node --test tests_e2e/<suite>`, 38 suites | 344 passed, 0 failed |
| `python -m applications.SPADRA.tests.compat_gate --pinned` / `--moving` | both passed. Pinned ran on a clean checkout of the release, moving on the desktop's SLAI content. They ran before the last client changes, which touch no Python |
| pytest on SLAI's Communication, SGEO/SDRW/SLDC, command gateway, commit reconciliation, parametric agent and `applications/tools` tests | 1,334 passed, 9 skipped |
| Windows Python 3.13.14 under Wine, 10 modules | 9 pass. `test_lifecycle` does its work, then cannot send Ctrl+Break because Wine has no console there |
| Python 3.10.20, 16 modules around the changes | 427 run, 0 failed, 1 skipped |
| From the desktop folder itself, in its Linux helper shell (Python 3.10, no scipy or mesh libraries) | SPADRA starts. 9 of 11 modules pass; `test_lifecycle` 3 of 4, because the engineering agent needs scipy; `test_save_integrity` did not finish within 60 s |
| Real Windows (the desktop, Python 3.13), `compat_gate --moving` | 13 of 14 modules passed, `test_lifecycle` with its clean stop included. `test_comm_concurrency` had 1 failure of 15, fixed since and to be run there again |

Before the changes: 463 client tests, and 35 of 36 browser suites passed (`arrays` failed under load).

## Defects found and fixed

| Cause | Now | Regression test |
|---|---|---|
| Discarding a recovery copy with project id `..` erased the whole data folder, projects included | An id must look like an id | `test_save_integrity` |
| An interrupted save could leave old and new files mixed | Written aside completely, then put in place; finished or dropped at the next open | `test_save_integrity` |
| A damaged `project.json` hid the backups in the same folder | They are offered | `test_save_integrity`, `recovery` |
| Saving in one window deleted another window's recovery copies | Each window owns its copies | `test_save_integrity` |
| Quick clicks drew walls from the wrong corner, or a second change was refused as out of date | The next start is known at the click; changes are sent in order | `autorooms` |
| Typing in Properties was lost when the panel refreshed | Text, focus and cursor are kept | `arrays`, `recovery` |
| Shift-click selected text on a sheet, so dragging a name with viewports did nothing | Fixed | `sheets` |
| Moving a name with viewports took two undo steps, and turning or locking several took one each | One step | `test_smart_arrange`, `sheets` |
| A second reconstruction in one model always failed | Parameter names per part | `test_recon_features` |
| The general Modeller route could mark a part "validated" | Only the server's own comparison can; overrides are recorded | `test_recon_features` |
| A hole outside the part was accepted; a huge number gave a server error | Refused with the reason, nothing changed | `test_recon_features` |
| A second SPADRA process closed the first one's messages in flight | Locks between processes | `test_comm_concurrency` |
| A message delivered but not recorded could be sent again | SLAI's journal is asked first | `test_comm_concurrency` |
| After a SPADRA process died, its message could stay listed as "being sent" until the next send. Found on real Windows, where the locks of an ended process are freed a moment later | Checked whenever the messages are listed | `test_comm_concurrency` |
| A report lost after a change made the outcome "unknown" | Rebuilt from the recorded outcome | `test_commits` |
| Two SPADRA copies in one browser signed each other out | A cookie per port | `test_security` |
| Two pictures with the same first 4,096 bytes were taken for one in a PDF | The whole picture is compared | `test_pdf_fonts` |
| PDFs only named their fonts; non-Western text became "?" | Fonts embedded, scripts shaped, JPEG accepted | `test_pdf_fonts` |
| Print dialog and a ribbon button cut off; "A1 Landscape Landscape"; start-up dialog over a recovered project | Fixed | `sheets`, `recovery` |
| Every impact preview searched all folders for a model file | Remembered until a folder changes | `test_impact` |

Thirty-four browser suites waited a fixed time, which made them fail at random on a busy computer (`sfb` and `autorooms` did so on the old code too). They now wait for SPADRA's answer (`tests_e2e/support/idle.mjs`). No check was removed. One PDF assertion now reads the text with pdfplumber, because embedded text is no longer stored as plain letters.

## Status per item

| Item | Status |
|---|---|
| P1 integration | Done here. Pinned and moving gate, real start/stop/restart, work without agents, Communication or optional libraries. The CI workflow has not run on GitHub |
| P1 communication and transactions | Done here. NTFS rules tested under Wine and on recorded access lists, not on a real Windows disk |
| P1 reconstruction | Done, except accuracy on real scans (below) |
| P1 interface and persistence | Done. Compared by eye with two of the four design references (plan and sheet): same structure; differences are more ribbon tabs and a plainer sheet drawing |
| P2 undo/redo, PDF, impact cache | Done |
| P2 benchmarks | Done for the cases below |
| P2 Modeller, SGEO and numerics ownership | Reviewed; nothing merged. Reasons in `SLAI_INTEGRATION.md` |

## Reconstruction on inputs not made for SPADRA

`python -m applications.SPADRA.tests.evaluate_scans --cache DIR`; numbers in `SCAN_EVALUATION_24122026.json`. Fifteen public files: figurines, a bust, a table scan, a mug scan and CAD parts.

- **None was wrongly validated**, and unsupported shapes were named with the reason.
- **None was successfully recovered either.** Two CAD parts gave a proposal, and both failed the comparison (overlap 0.85, needed 0.99). The feature handles simple plates with holes and bosses; do not expect it to rebuild a scanned part.
- Coverage ran from 7 % to 100 %, but high coverage does not mean understood: a ball is 99 % "explained" by 59 cylinders.
- Precision and recall cannot be given: these files have no list of true features. The earlier synthetic benchmark remains the only source for those.

## Benchmark, 300 walls, milliseconds

| Work | Before: cold / p50 / p95 | After: cold / p50 / p95 | Peak MB before → after |
|---|---:|---:|---:|
| Impact model check | 61.36 / 10.34 / 10.62 | 1.546 / 0.1354 / 0.1835 | 19 → 19 |
| Add a wall | 915.9 / 449.3 / 909.5 | 663.2 / 369.5 / 742.1 | 217 → 217 |
| Undo + redo | 0.2017 / 0.1209 / 0.144 | 0.2461 / 0.1644 / 0.1962 | 205 → 205 |
| Save | 488.3 / 506.7 / 931 | 376.3 / 485.7 / 885.1 | 220 → 222 |
| Open | 463.4 / 381.3 / 813.6 | 456.3 / 365.6 / 860.3 | 209 → 211 |
| A1 sheet to PDF, 12,000 lines | 655.6 / 635.3 / 641.9 | 625.8 / 637.1 / 782.9 | 87 → 95 |

Only the impact check is a real gain. The other differences are within the variation between runs on this shared computer. Adding a wall to 300 walls takes about 0.4 s: that is slow, was so before, and was not changed.

## Open

1. **The full test suites on real Windows.** Only the contract tests have run there. Wine is not Windows; manifold3d does not load there, so mesh cuts were not tested on Windows Python at all.
2. **CI on GitHub**, which needs a push. `spadra-ci.yml` was delivered separately and has to be placed in `.github/workflows` by hand, because that folder is protected against remote changes.
3. **Real scans with known dimensions**, to measure precision and recall.
4. A real Communication recipient and the operator's identity provider; both belong to the deployment.
5. The desktop's virtual environment uses Python 3.13, while SLAI declares support below 3.13.

To run the suites on Windows, in PowerShell from `G:\GAIA\AI\SLAI`, with SLAI's virtual environment active:

    python -m applications.SPADRA.tests.compat_gate --moving
    cd applications\SPADRA
    npm.cmd ci
    npx.cmd playwright install chromium
    npm.cmd run test:all

## Changed files

`dist/` was rebuilt. Of the browser suites, 34 changed only in how they wait (`autorooms` also has a new test, `sheets` and `recovery` are new).

- .github/workflows/spadra-ci.yml (new)
- README.md (changed)
- app.py (changed)
- assistant.py (changed)
- comm_authorization.py (changed)
- commits.py (changed)
- configs/slai_compat.json (new)
- configs/spadra_config.yaml (changed)
- docs/BENCHMARK_OPERATIONS_24122026.json (new)
- docs/COMPLETION_REPORT_24122026.md (new)
- docs/SCAN_EVALUATION_24122026.json (new)
- docs/SLAI_INTEGRATION.md (changed)
- docs/USER_GUIDE.md (changed)
- impact.py (changed)
- modeller/recon_apply.py (changed)
- numerics.py (changed)
- pdf_fonts.py (new)
- pdfwrite.py (changed)
- project.py (changed)
- provenance_bridge.py (changed)
- recon_features.py (changed)
- requirements-interop.txt (changed)
- requirements.txt (changed)
- routes.py (changed)
- sheet_print.py (changed)
- sheetlayout.py (changed)
- src/client/dialogs.ts (changed)
- src/client/print_ui.ts (changed)
- src/client/project_dialogs.ts (changed)
- src/client/sheet.ts (changed)
- src/client/shell.ts (changed)
- src/client/spadra.css (changed)
- src/client/store.ts (changed)
- src/client/types.ts (changed)
- src/client/view2d.ts (changed)
- src/client/view3d.ts (changed)
- startup.py (changed)
- supervised.py (changed)
- svgpdf.py (changed)
- tests/benchmark_operations.py (new)
- tests/comm_worker.py (new)
- tests/compat_gate.py (new)
- tests/evaluate_scans.py (new)
- tests/evaluate_scans.sha256.json (new)
- tests/save_worker.py (new)
- tests/test_comm_concurrency.py (new)
- tests/test_commits.py (changed)
- tests/test_impact.py (changed)
- tests/test_lifecycle.py (new)
- tests/test_numerics.py (changed)
- tests/test_pdf_fonts.py (new)
- tests/test_recon_features.py (changed)
- tests/test_save_integrity.py (new)
- tests/test_security.py (changed)
- tests/test_sheet_print.py (changed)
- tests/test_smart_arrange.py (changed)
- tests_e2e/support/idle.mjs (new)
- tests_e2e/support/session.mjs (new)
- tests_ts/project_dialogs.test.ts (changed)
- utils/config_loader.py (changed)
- utils/process_lock.py (new)
- utils/windows_acl.py (new)
