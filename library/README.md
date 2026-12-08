# SPADRA library

Parametric profiles, models and textures for doors and windows, plus a showcase project that uses all of them.
Every profile was made with the **Profiler** and every model with the **Modeller** (the same operations a person has in those apps), so each file opens there with its parameters, dimensions and constraints intact. Only the textures are images.

```
library/
  profiles/            12 Profiler sketches (.sdrw)   frames, grid bars; handles/ holds the 4 handle outlines
  models/              7 Modeller models (.sgeo)      door panels, door handles, window handles
  textures/            5 seamless PNGs + textures.json
  scene/               Library showcase.spadra, plus the sized panels/handles it uses
  screenshots/         SPADRA screenshots of every file and of the scene
  library.json         manifest: file, name, group, parameters, area / size
```

## What is in it

| Kind | Item | Parameters (name = default, mm) |
|---|---|---|
| Door panel | plank (ledged and boarded) | Width 900, Height 2100, Thickness 40, BoardW 120, Gap 3, LedgeH 120, LedgeT 22, LedgeEdge 200 |
| Door panel | four panel | Width, Height, Thickness 44, StileW 110, TopRailH 110, MidRailH 150, BottomRailH 230, MuntinW 110, Joint 1, PanelT 16, LowerFrac 0.42 |
| Door panel | glazed | Width, Height, Thickness 44, StileW 100, TopRailH 100, BottomRailH 260, GlassT 6, Rows 3, BarW 28, BarT 26 |
| Door handle | lever | RoseD 54, RoseT 8, NeckD 18, Projection 46, LeverLen 140, LeverT 18 |
| Door handle | knob (revolved) | KnobD 56 |
| Window handle | tilt and turn | PlateL 140, PlateW 36, PlateT 5, Projection 38, GripLen 110, GripT 17 |
| Window handle | cockspur | PlateL 120, PlateT 5, Rise 30, ThumbL 56, ThumbW 14 |
| Door frame | timber, rebated | Face 70, Depth 100, RebateW 16, RebateD 22 |
| Door frame | timber with architrave | Face 120, Jamb 45, Depth 100, ArchT 20, Bevel 6 |
| Door frame | pressed steel channel | Face 64, Depth 110, Sheet 2.5 |
| Window frame | timber casement | Face 68, Depth 78, GlassW 20, GlassD 30, Drip 10 |
| Window frame | aluminium, stepped | Face 60, Depth 75, Step1 24, StepW1 18, Step2 20, StepW2 14 |
| Window frame | PVC, bevelled | Face 70, Depth 80, GlassW 22, GlassD 24, Bevel 12 |
| Window grid bar | chamfered flat | Width 24, Depth 22, Chamfer 4 |
| Window grid bar | Georgian ridge | Width 28, Base 14, Rise 10 |
| Handle outlines | lever, knob section, window lever, cockspur | see `library.json` |
| Textures | wood, concrete, stucco, cement, brick | tile size in `textures/textures.json` |

All 12 profiles are **fully constrained** (Check Profile: 0 degrees of freedom, suitable for extrude). Changing a value in the Profiler's Parameters tab re-solves the sketch. All 7 models stay **closed solids** when their Width, Height or Thickness is changed.

## How to use

1. **Open a profile**: Plug-ins > Profiler > Start with "Browse" > pick a file from `library/profiles`. Change values on the Parameters tab; Send to SPADRA when done.
2. **Open a model**: Plug-ins > Modeller > Start with "Browse" > pick a file from `library/models`. Parameters tab holds the dimensions above.
3. **Frame or grid profile on a door/window**: import the `.sdrw` file into a drawing. SPADRA adds the profile as one closed polyline on layer "Profile outline", which you then pick as the frame or grid-bar profile.
4. **Door panel**: size Width/Height in the Modeller to the clear opening of the leaf, then assign it to the door (the panel must fit the leaf).
5. **Showcase**: open `scene/Library showcase.spadra` (Open Project). It has three doors (plank, four panel, glazed) and three windows (timber, aluminium, PVC), each with its own frame profile, handle and grid.

## Rebuilding

From the SLAI root (Python with the project requirements):

```
python -m applications.SPADRA.library.build_library    # profiles, models, textures, library.json
python -m applications.SPADRA.library.build_scene      # the showcase project
```

Sources: `_profile_kit.py` (outline builder with driving dimensions), `build_profiles.py`, `build_models.py`, `build_textures.py`, `build_scene.py`.
Tests: `python -m unittest applications.SPADRA.tests.test_library`.

## Limitations (honest list)

- **Textures are not shown as images in SPADRA's 3D view**: SPADRA renders flat colours. Each texture is a real seamless PNG; its average colour is in `textures.json` and is what the scene uses (for example brick `#975240`).
- Models built from a Profiler outline (handles, knob) use that outline as static geometry; the Modeller parameters scale it (for example LeverLen), but changing the outline itself means editing the `.sdrw` and rebuilding.
- In the showcase, handles and frames are placed by script; SPADRA has no "attach handle" command.
- SPADRA gives one material per door or window, so glass in a glazed door is not shown in a different colour in the 3D view (it is, in the Modeller).
- Screenshots come from SPADRA's own interface in headless Chrome with software WebGL.

## Engine fixes made on the way

- Profiler `param_add` rejected `min`/`max` (a crash that the UI never hit because it sends no bounds). Fixed in `profiler/session.py`.
- Importing an `.sdrw` Profiler file into a drawing gave loose lines only, so the profile could not be chosen as a frame or grid-bar profile. `interop.py` now also adds the closed outline as one polyline.
- Both are covered by `tests/test_library.py`.
