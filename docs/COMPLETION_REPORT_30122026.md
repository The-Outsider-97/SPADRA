# Completion report, 30 December 2026

Mandate: "SLAI + SPADRA implementation mandate, 30 December 2026". Pushed on 30 December after the owner agreed: SPADRA `main` (`b755bba`, `31688d4` and the commit with this text), SLAI `SLAI-v.2.5` (`ef40757`), without the unfinished work on other agents. Labels: **measured** (run in this work), **open** (not possible here).

## Revisions

| Item | Value |
|---|---|
| SPADRA, GitHub `main` | `c3340563d30107397b1800a57965c20cfcba4a0f`, the audited one |
| SPADRA, desktop | the content of that commit plus 43 newer files, found by comparing contents (the desktop branch `desktop-sync-20261221` itself is older). Two of them are fixes that GitHub does not have: `utils/config_loader.py` (the setting `recovery_copy_seconds`) and `validation_layers.py` |
| SLAI, GitHub `SLAI-v.2.5` | `a13940450300c7241837fa631117a0a014039dce`, the audited one |
| SLAI, desktop | that commit plus the user's own unfinished work of 29 December on Legal, Pedagogy, Specification and other agents: left alone |
| SLAI pinned for SPADRA | `68c920c4`, unchanged. The pin was not refreshed |

## Why CI failed

| Run | Cause | Done |
|---|---|---|
| SPADRA CI 51951272475, all four jobs | **No job ever started.** GitHub: "The job was not started because your account is locked due to a billing issue." It says nothing about the code | The lock is gone; CI ran again after the push, see "GitHub" |
| The same jobs, run here on clean checkouts | Pinned: everything passes. Moving: `test_startup` fails, because SLAI's new `applications/tools/packager` imports Pillow and PyInstaller and the test knew only `tools/build` as build tooling | Fixed. The test now also proves that nothing SPADRA starts with reaches the packager |
| SLAI CI 52318241956, language tests at lines 39 and 46 | The step for the complete suite may download LANTRA. With the real checkpoint loaded, "hello" was answered with "The development of" and nonsense was called `weather_inquiry`. Reproduced with that checkpoint. Without network the tests pass, which hid it | Fixed in the agent: the model chooses only between intents the text gave evidence for; greetings, thanks, goodbyes, emotion and support use their reviewed replies; fragments are rejected; what was not understood is asked again |
| SLAI Communication 52318241623 | The Communication Center job did not install PyYAML | Fixed. Settings that cannot be read now stop the start with the reason; they are never taken for "off" |
| Three older SPADRA workflows | They could never pass: no `environment.yml`; 116 import errors, because SPADRA only runs inside SLAI; publishing a package marked private | Removed |

`.gitignore` no longer hides new files in `dist/`.

## Defects found and fixed in SPADRA

| Defect | Effect |
|---|---|
| A NaN in a property was found only after the protected part of a Modeller change | the model stayed damaged and every later operation failed |
| Undo history of the Modeller's assistant, once 100 steps deep | a refused proposal damaged the history; an accepted one no longer was one undo |
| Not found, conflict and missing library became a general "failed" | status and details were lost |
| 14 read-only Modeller questions and 28 inputs of project commands | wrong kinds of values gave a server error instead of a clear refusal |
| `true` accepted as a size; a list accepted as a name; any text switched validation off | refused now |
| From about the 17th hole of a recovered part, sizes became plain numbers | the plate made thicker closed those holes. Same formulas now share one entry: 60 different holes all follow. What still does not fit is named in the dialog |
| Thin-walled square sections could not be recovered; some angle bars crashed the reader | recovered and validated now |
| The options bar over a drawing took every click on its whole area | with a wider font it wraps, covers the plan, and the second point of a dimension was lost. Found by GitHub, reproduced here with DejaVu Sans. Only its controls take the mouse now |
| Clean-up of the browser suites on Windows | Node 24 does not wait for a locked folder; a shared helper does |

Checked by about 16,700 malformed calls over 90 Modeller operations and 230 project commands: no crash, and no change after a refusal.

## Measurements

| Work | Before | After |
|---|---:|---:|
| Add a wall to 300 (median, same script, same machine) | 464 ms | 202 ms |
| Build 300 walls | 76.5 s | 38.5 s |
| Triangulate 3,000 test faces | 93.0 s | 11.0 s |
| Recover the part `random-53` | 9.2 s | 6.9 s |

Room detection gives the same result on 4,000 random layouts, triangulation the same triangles in the same order on 3,000 faces. Other work was running on the machine, so compare the columns, not the absolute times. The 16.3 s for the slowest 5 % of reconstructions and the memory peak were not measured again.

### Reconstruction of parts nobody here made

`evaluate_scans --library`: parts from the public FreeCAD library, drawn by lot. SPADRA gets the mesh; the radii in the maker's own STEP file are the truth. No validation limit was changed.

| | First draw, before | First draw, after | Second draw, not looked at before |
|---|---:|---:|---:|
| Parts | 40 | 40 | 40 |
| Validated | 26 | 30 | 29 |
| Validated but not the input | 0 | 0 | 0 |
| Validated parts: precision / recall of radii | 0.98 / 1.00 | 0.98 / 1.00 | 1.00 / 1.00 |
| All parts: precision / recall of radii | 0.88 / 0.53 | 0.88 / 0.59 | 0.83 / 0.54 |

All rows of the second draw: `LIBRARY_EVALUATION_30122026.json`; `--seed 20261230` repeats the first. These are CAD meshes, not scans. Threads, springs, free-form shapes and files with several solids are not recovered, and are reported so. Only round features are scored.

## Tests

| Check | Result |
|---|---|
| Merged tests against GitHub `main` | 3,433 test functions became 3,042; all 11,118 assertions are the same |
| Linux, Python 3.12, final code: SPADRA Python | 3,058 run, 0 failed, 8 skipped |
| Linux: client; browser | 480 passed; 40 suites, 361 passed, 0 skipped |
| Linux: compatibility gate | pinned and moving both passed |
| Linux: SLAI complete suite, before the fixes, without network | 4,496 passed, 71 skipped, 1 failed: `test_memory_limit_is_enforced_in_the_worker_process`, because this sandbox stops a process that runs out of memory. The release suite: 810 passed |
| Linux: SLAI language and LANTRA tests after the fix | 112 passed, 9 skipped; with the real LANTRA 17 passed, 6 skipped |
| Linux: SLAI Communication, five suites and the Center with a browser | passed |
| Linux: SLAI release, governance, shared tools and four Communication suites, after the fixes | 1,453 passed, 2 skipped, 0 failed |
| **Real Windows**, Python 3.13.14, final code | gate passed; client passed; Python 3,058 run, 0 failed, 23 skipped, the autosave, saving and recovery tests included; browser 359 passed, 0 failed, 2 skipped |
| Real Windows: SLAI Communication and SLDC | 328 passed, 13 skipped, 6 failed, none in the product: four tests did not close Governance's database before removing its folder, two read the libraries inside CADCon's own Python environment. Fixed; the two files were run again on the same PC: 33 passed, 0 failed |
| Linux, after the options bar fix: client; browser | 480 passed; 362 passed, and 362 passed again with DejaVu Sans in 35 of the 40 suites. The browser suite was not run again on the PC after this fix |

## GitHub

| Check | Result |
|---|---|
| SLAI `ef40757`: Communication, Foundation CI, agent audit, governance on Windows and Linux | passed |
| SLAI `ef40757`: LSTP integration | failed, as it did since at least 1 December: the job does not install `hypothesis`. Not changed |
| SPADRA `31688d4`: moving on Windows and Ubuntu, pinned on Ubuntu with the Python and browser suites | passed |
| SPADRA `31688d4`: pinned on Windows | gate passed; Python 3,058 run, 1 failed: `test_reference_datum` compared two spellings of one folder (`runneradmin`, `RUNNER~1`). Corrected in the commit with this text. The browser suite after it did not start |

## Open

1. GitHub: the pinned Windows job has to pass with the last correction, its browser suite included.
2. SLAI's LSTP job needs `hypothesis`.
3. Real 3D scans with known dimensions. The new measurement uses CAD meshes.
4. Python 3.13 works on Windows here, but SLAI declares support below 3.13. That line was not changed.
5. A disk that is really full was not tested on Windows; that test needs a small real file system and runs on Linux.

**No claim of production readiness**: point 1 is mandatory.
