# Associative and parametric dimensioning, view depth switch — report (02 Dec 2026)

Scope: SPADRA plans. The existing Dimension tool and `dimension_links.py` were extended; no second system was added. SLAI was not changed.

## What was built

| Area | Result |
|---|---|
| References | A picked point resolves exactly onto a wall face, wall axis, end, centre or corner and is stored as an anchor (`spadra:anchors`). A point on nothing is stored as an **independent point** and is shown as such. |
| Placing | Click, click, place. A live preview shows the value, the associative/independent state of each end and the candidate under the cursor; **Tab** cycles candidates. |
| Associative | Any model command that moves a reference moves the dimension in the same transaction; one Undo restores both. |
| Bidirectional | Typing a new value (double-click the figure, or Value in Properties › Associations) changes the model through the owning element's own operations: move, stretch or thickness. The preview says what will move and why a change is refused. |
| Stays still | "Stays still" picks which reference is held; Automatic keeps the first. |
| Lock | A locked dimension holds its distance; other edits that would break it are refused, or move the free side. Lock is separate from pinning an element. |
| Behaviour | Editable (changes the model) or Reference (only reports). |
| Chains | Continuous chains share references, can have an overall dimension, EQ, and add / remove / extend / re-associate / move. |
| Conflicts | Under-, over-, conflicting, redundant, circular, invalid and independent are reported by `GET /api/dimension/analyze`. A command that cannot satisfy the locks is rolled back whole, with the reason. Nothing is overridden silently. |
| Persistence | Stored in the SDRW file; undo, redo, autosave and save/load keep it; dimensions made before this change open as before. |
| No AI | The whole path is plain geometry. |
| View depth | Properties › View › **View depth: on / off** (and a switch beside the range fields). Off looks no deeper than the bottom of the view range. The stored depth is kept, so switching back on restores it. Older projects default to on. |

## Where to click

- **Make a dimension:** Annotate › Dimension; click the first point, click the second, click where the line goes. Press Tab to try another reference at the first two clicks. Choose Direction (Aligned/Horizontal/Vertical) and Chain / Overall in the bar above the drawing.
- **Change a value:** double-click the figure, type, Enter.
- **Lock, behaviour, stays still, EQ, overall:** select the dimension › Properties › Associations.
- **View depth:** select the plan view › Properties › View › View depth.

Markers: filled dot = follows the model; hollow = independent; red cross = lost reference; padlock = locked.

## Tests

- `tests/test_dimensions_associative.py` 40 tests (real walls and drawings through `Project.execute`): references, follow, bidirectional edits, locks (including a row of 10), stationary side, EQ, chains, conflicts with rollback, undo/redo/save/load, Properties and routes.
- `tests_ts/dimension_ui.test.ts` 13 tests; `view_range.test.ts`, `test_viewrange.py`, `test_view_range_plan.py` for the depth switch.
- Run on the Linux VM: touched suites 114 passed (dimension, undo chains, fault injection, view range); `tsc --noEmit` clean; 70 TS tests pass.
- The spec's M01–M35 list was not available to me when the tests were named, so tests map to those requirements **by behaviour, not 1:1 by number**.

## Performance (measured on the VM, one `model.move`, median ms)

| Walls / dimensions | Without following (old module wrote 0 dimensions) | With following (this work) |
|---|---|---|
| 20 / 200 | 16 | 66 |
| 30 / 500 | 36 | 170 |

Every dimension that really moves is written, all of a drawing's in **one** SDRW revision (first version wrote one revision per dimension: 282 ms and 1276 ms for the same cases). The remaining cost is the whole-drawing validation SDRW does on each revision plus reading each dimension. Only dimensions whose references moved are written. Ten chained locks follow in about 85 ms per command (re-measured after batching).

## Not done / limits (honest)

- **Not integrated** into elevations, sections, 3D, sketch, Profiler or Modeller; those keep their own dimensions.
- Opening-width and boundary references are not offered as snap candidates.
- Deleting a middle chain segment leaves a gap; reconnect it with re-associate.
- The new interface (inline editor, markers, Tab cycling, chain tool, Properties rows) is covered by unit tests of its logic but **was not run in a browser**. `dist/` was not rebuilt.
- "View depth off" semantics are my reading of the request: depth is the bottom of the range, and geometry from other levels that does not rise into this plan's level is hidden.
- Full Python suite on the VM shows only environmental failures (numpy/trimesh missing, jsonschema 3.2); run it on Windows.
