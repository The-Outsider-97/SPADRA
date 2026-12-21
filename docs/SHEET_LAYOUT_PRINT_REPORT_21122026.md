# SPADRA — Sheet layout, hand editing and batch PDF: implementation report (21 December 2026)

Scope: `applications/SPADRA` only (SLAI untouched). Brief: "Intelligent Sheet Management, Interactive Layout and Batch Printing".

## 1. Root causes found

| Symptom | Cause |
|---|---|
| Arrange left viewports overlapping each other, the title block or labels | Arrangement worked from each viewport's *drawing rectangle* only. Titles, grid bubbles, level lines, section marks, room tags, rotation, the title block, revision table, notes and the sheet name were not part of the occupied area, and nothing checked the result. |
| Arrange could change what was shown | Fitting was done by changing scale when things did not fit. |
| No multi-sheet export, no PDF | The export pipeline offered SVG per sheet only; the interop table listed PDF as "investigated, not available". |
| Sheet name only existed inside the title block | No separate on-paper element, no style, position or visibility. |
| Sheets could only be edited through the Properties panel | No pointer interaction beyond select; no snapping, guides, marquee, rotate or align. |

## 2. What was built

**Smart Arrange** (`sheetlayout.py`, `sheetviews.py`, command `sheet.arrange`, route `/api/sheet/{id}/arrange/preview`, client `sheet_arrange.ts`)
- Occupied area per viewport is measured from the data (drawing, title, annotations, rotation) and compared with the printable area, title block, revision table, notes, sheet name and frame.
- Strategies: Automatic (moves only conflicting viewports), Grid, Compact, By view type, Selected only. Deterministic, minimal movement, configurable horizontal/vertical spacing, locked viewports are obstacles.
- Scales, rotations and contents are never changed. If it does not fit, nothing moves; the conflicting viewports are named with reasons and the choices (larger paper, smaller scale for a named view, unlock, other sheet) are offered for the user to decide. Nothing is silently resized, cropped or moved to another sheet.
- The plan is previewed on the sheet, checked for collisions before it is offered, bound to the sheet by a digest (a stale plan is refused), applied as one undoable command that writes positions only. Cancel/Esc leaves the sheet untouched.

**Batch print / export** (`pdfwrite.py`, `svgpdf.py`, `sheet_print.py`, job `export.sheets`, client `print_ui.ts`)
- Sheet list with checkboxes, drag-and-drop and arrow reordering, named reusable sheet sets, multi-select from the Project Browser (Ctrl/Shift), status per sheet and preview.
- Combined PDF or one PDF per sheet, mixed paper sizes and orientations, filename pattern with sheet/project fields, colour / greyscale / black-and-white, picture quality, optional fit-to-paper (reported), destination folder with overwrite protection (Replace needs confirmation).
- Every sheet is validated first; the result lists each sheet as written or failed with the reason; failures never discard other outputs; progress and cancel via the existing job framework.
- Vector output: a dependency-free PDF writer, an SVG→PDF converter (paths, text in Helvetica/Times/Courier with exact width tables, clipping, dashes, opacity, PNG images). The same painter (`sheet_paint.ts`) draws the screen, browser print and export, so preview and output cannot drift.

**Sheet-name element** (`sheet.set_name_element`, painter, Properties)
- One authoritative sheet name; renaming updates the Project Browser, title-block field and file names. The element has font family/size/weight/style, colour, alignment, rotation, offset, visibility, lock and reset. Hiding it does not change the name. It is separate from the title block's name field.

**Pointer editing** (`sheet_edit.ts`, `sheet.ts`)
- Click, Ctrl/Shift multi-select, window/crossing marquee, group drag, arrow nudging (1 / 0.1 / 10 mm), rotate handle (15° steps), double-click to edit name/title, context menus, align and distribute, guides, snapping to edges/centres/margins/guides/grid with Alt override, spacing indicators, overlap/frame/title-block warnings. Only sheet positions change; the BIM model, views, cameras, scales and annotations are never touched.

## 3. Modified / new modules
- New server: `pdfwrite.py`, `svgpdf.py`, `sheet_print.py`, `sheetlayout.py`, `pdf_font_metrics.py`, `data/build_pdf_font_metrics.py`.
- Changed server: `sheetviews.py`, `sheets.py`, `project.py` (sheet data now carries bounds, name element, reserved regions, problems, sets, guides; a viewport rotation row in Properties), `routes.py`, `jobs.py`, `app.py`, `interop.py` (PDF now available as native sheet export), `requirements.txt`, `README.md`, `docs/USER_GUIDE.md`.
- New client: `sheet_paint.ts`, `sheet_edit.ts`, `sheet_arrange.ts`, `print_ui.ts`. Changed: `sheet.ts`, `shell.ts`, `browser.ts`, `properties.ts`, `menus.ts`, `types.ts`, `spadra.css`.
- Architecture: all edits are commands in the existing transaction/undo system; no second state or renderer; the export reuses the job framework, and sheet SVGs are uploaded per sheet because the HTTP JSON body is capped at 8 MiB.

## 4. Test evidence
- Python: every module in `applications/SPADRA/tests` passes (166 modules run in full; `test_impact` run per class: MeasuredState, Prediction, Analysis, PreviewRoutes pass; its slow `Evaluation` class was not re-run in this session).
- New Python tests: `test_smart_arrange` (38), `test_sheet_layout`, `test_sheet_print` (35: PDF structure, multi-page and per-sheet output, filenames, overwrite protection, failure reporting, Times and Courier widths, unsupported-font warning), `test_sheet_performance` (2).
- TypeScript: `tsc` clean; 463 tests pass, including `sheet_edit` (13: hit-testing, marquee, snapping, nudge, rotation) and `sheet_paint` (7, a minimal fake DOM).
- Whole-pipeline check: the real fixture project was arranged and rotated, painted by the TS painter, converted to an A1 PDF and rasterised; viewports did not overlap, the rotated section's title turned with it, the name element came out as true `Times-BoldItalic` without warnings (`pdffonts`).
- Performance, 40 sheets × 6 viewports: reading one sheet 0.04 s cold / 0.01 s warm; planning an arrangement ≈ 1 ms on a tidy sheet and under the 2 s test bound on an overlapping pile; checking all 40 sheets 0.5 s; a 40-page combined PDF export within the 20 s test bound (measured ≈ 2.9 s for the whole performance test module).
- One existing test (`test_sheet_contents`) was updated: Properties now shows a rotation row for every viewport.

## 5. Limitations (not claimed as done)
- **No browser end-to-end test was run.** The sandbox has no browser, so the DOM code in `sheet.ts`, `sheet_arrange.ts` and `print_ui.ts` is type-checked and its logic is covered by pure-module and fake-DOM tests, but real dragging, dialogs and the browser print path were not exercised. Please try them once in the application.
- Browser **Print…** uses the browser's dialog: printer, quality and colour mode are its settings; named `@page` sizes per sheet are untested in a real browser.
- Fonts Helvetica, Times and Courier are named, not embedded; other font names fall back to Helvetica with a warning; characters outside Windows-1252 become "?" with a warning; only PNG pictures are placed.
- Fit-to-paper changes the effective drawing scale and is reported as such.
- A rotated viewport occupies its rotated bounding box. Section-mark annotations use a conservative 7.5 mm extent.
- Moving a mix of the name element and viewports is two commands (two undo steps).
- `docs/SPADRA_completion_report.md` still contains older "no PDF writer" statements; they describe that earlier report's state.
- The GitHub push was blocked by the sandbox (HTTP 403); the commit exists locally and must be pushed from your computer.
