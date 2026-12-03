# Modeller stress test: a parametric sunflower (01-12-2026)

## What was built
A realistic sunflower, total height **1 m**, made only from Modeller operations run through its Python session (the app itself was not run). One parameter, `Height`, drives everything. It is a **New model → Sunflower** starting point; the source is `applications/SPADRA/modeller/examples/sunflower.py` and the file is `modeller/examples/sunflower.sgeo`.

| Part | How it is built | Grows with Height |
|---|---|---|
| Stem | cylinder, tapered, curved neck (one `bend`) | radius = Height/45 (22 mm at 1 m, 44 mm at 2 m) |
| Seed disc | flattened sphere + two Fibonacci log-spirals (21 and 34 arms) as a `displacement` formula | radius 0.052 Height |
| Petals | two staggered rows; each petal is a unit plane shaped by a `displacement`, stretched, curled, solidified, then `array_radial` | 4·round(Height/220 mm) per row (40 petals at 1 m, 16 at 0.5 m, 72 at 2 m); width is limited by the gap to the neighbour, so more petals are narrower |
| Sepals | green bracts behind the petals, turned back | same count as one petal row |
| Leaves | pairs of broad pointed leaves, `array_radial`(2) → `array_linear` → `taper` → `twist` | max(2, round(Height/330 mm)) pairs |

Colours are materials (`define_material`: stem, leaf and sepal green, disc brown, petal yellow) plus three colour parameters.

## Verified (Python, in the VM)
* Highest point = Height: 1000.000 mm at 1000, 500.000 at 500, 2000.000 at 2000. Setting `Height` to 1500 on a reopened model gives 1500.0 mm.
* All six bodies are closed solids with no open or non-manifold edges and **zero self-intersections, actually checked** (see issue 2 below).
* Nothing floats: every petal, sepal and leaf has vertices inside the stem or disc solid, at 0.5, 1 and 2 m (`attachment_report`).
* The template builds in mm, cm, in, m and ft (1.0 m and 3.2808 ft).
* 192 modeller Python tests, 355 TypeScript tests, and `tsc` all pass. Not run: the app and any browser session.

## Issues found while building it, and their fixes
1. **Stacked arrays lost copies.** An array of an array reused vertex and face ids, so the second overwrote the first's copies (one leaf vanished). `deform._copy_into` now widens the id suffix until it is free; a single array keeps its ids. Test: `test_modeller_array_stacking.py`.
2. **Self-intersection check skipped large meshes, hiding real overlaps.** Over 6000 triangles the check was skipped, and the front petal row had 1400 crossing face pairs, the back row 520. The limit is now 40,000 triangles (about 0.5 s per 10,000), and the petals no longer cross (petal and sepal width are limited by the gap to their neighbours).
3. **Metre and foot models reported false crossings.** The crossing test compared an area with the tolerance, so near misses read as hits the larger the unit was. It now measures a distance. Test: `test_modeller_validate_units.py` (fails on the old code).
4. **Slow formula evaluation.** A formula was parsed and checked again at every vertex (about 9 s of a 32 s profiled build). `parameters._checked_expression` is now cached; a build takes about 12 s instead of 15 s.
5. **The viewer ignored material colours.** There was no material model. Added the `define_material` operation, a `colour` on each scene object, and the viewer paints a body in its object's material colour (falls back to its own palette). Tests: `test_modeller_materials.py` and `tests_ts/modeller_colour.test.ts`. Not seen in the running app.
6. **The `.sgeo` could not be saved in the VM** (jsonschema 3.2, no `referencing`, no installs). I used jsonschema 4.26 and `referencing` from the repo's Windows venv plus a pure-Python stand-in for the compiled `rpds` module, in `/tmp` only. The real schema check passed and the file reopens as a Modeller model.

## Techniques the model relies on
* Object transforms are numbers, so parts are positioned by modifiers whose arguments are formulas. A parametric translation is two reflections (about 0 and about d/2 moves a body by d).
* The neck is one `bend` with the same explicit start/end on every part of the head; what lies beyond `end` turns rigidly, so the head tilts and stays attached at any height.
* Outlines are drawn on a 1000 mm unit plane, so the formula only sees ratios and is scale free; real sizes come from `stretch` with parameters.
* The petal count is a multiple of 4 so the highest tip lies on the bend plane, which keeps the height exact.
* Formula limits (left as they are, by design): 128 AST nodes per expression, no fractional powers (use `exp(a*ln(x))`), `atan2(0,0)` undefined, trig needs angles.

## Still open
* Not opened in the SPADRA app, so the material colours and the New → Sunflower starting point are untested there.
* The sunflower tests take about 2 minutes (eight builds plus the attachment checks).
* A full rebuild takes about 12 s because every edit re-validates the body.
* Object transforms still cannot be formulas; the model works around it with reflections.
* Nothing is committed or pushed.
