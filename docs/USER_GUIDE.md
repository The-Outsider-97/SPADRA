# SPADRA User Guide

## Start and open a project

After the loading screen, choose **New Project**, **Open Project**, or **Latest Project**. Latest Project shows the saved project name. On the first launch, this action is disabled. You can dismiss the dialog and use the project menu later.

**New Project** asks for a name and drawing unit. Keep the default project location or choose **Browse** and select a parent folder. Create writes the project package at that location. If the destination already exists, choose another name or parent folder.

**Open Project** opens a folder chooser. Select the folder ending in `.spadra` and confirm. A project package contains its manifest, model and drawings. Select the whole package, including when opening a copy from another drive. For a moved project, browse to its new location. If opening fails, keep the original package intact and check that all its files are accessible. A cloud-synchronised project must be available locally.

Use **Save** to write changes. **Save As** creates a separate project. Before switching projects, the unsaved-changes dialog lets you save, discard, or cancel. The existing autosave settings control the interval for saving dirty projects. Use the project's backups and recovery controls to open an earlier revision as a separate, unsaved project.

## Select elements

- **Click** an element to select it. Shift+click adds or removes one.
- **Drag a box** in any view: plan, section, elevation, 3D or sheet. Dragged **to the right** it takes what lies completely inside; dragged **to the left** (dashed box) it takes everything it touches. **Shift** adds to what is already selected. A room is only taken when it is completely inside.
- In a plan, dragging an element still moves it. A floor, roof, foundation or room fills the drawing, so dragging from its middle draws a box; to move one, select it first or drag its edge.
- In 3D the box also takes elements that are hidden behind others.
- **The selection stays when you go to another view.** If the element is not shown there, the status bar says so, and Delete in a drawing leaves it alone. **Esc** clears the selection.
- **Delete** removes everything selected in one step; one Undo brings it all back.

In the 3D view the mouse works as in the Modeller: left selects, the **middle button turns** the model, the right button moves the view, the wheel zooms. Without a middle button, hold **Alt** and drag, or drag the view cube.

## Draw a straight reference line

1. Open a floor plan. In the **Modifier** ribbon choose **Reference Line**.
2. Pick the start and end. Both initially use the elevation of the plan. The line appears in green and has no physical volume.
3. Select the line. In **Properties**, give it a name and inspect the start and end coordinates. Coordinates and length are displayed in millimetres. Angle is measured in degrees from the positive X axis.
4. To create a one-metre rotating guide, set **Length** to **1000** and **Angle** to **90**. The start stays fixed and the end turns towards positive Y. Set **Inclination** to raise or lower the end.
5. Open the 3D view to inspect the resulting position. Save and reopen the project to keep the geometry. Undo and redo use the project command history.

**Moving an element in the 3D view.** Select one element (a shape sent from the Modeller, a wall, a floor, a roof, a column or beam, a stair, a foundation or a curtain wall) and drag the **✥** handle that appears under it. It moves along the ground and snaps to the status bar's grid; hold **Shift** to move it up or down instead. A dashed box shows where it will land, releasing is one undoable move, and **Esc** drops it. Elements that cannot move on their own (a gutter, an array, a door or window, which has its own height handle) say why.

Two coincident endpoints are rejected. A line drawn directly in a section or elevation uses that view's plane. In a 3D view, pick points on model geometry or the ground. The application shows construction geometry as an editing overlay.

In a level plan, you can also pick the start and press **Enter** to specify length, angle and inclination. For an arc, pressing **Enter** after picking the centre accepts the default one-metre radius and 90° sweep.

## Draw and move a reference polyline

Choose **Modifier → Reference Polyline** in a level plan or 3D view. Pick successive vertices, then press **Enter** or double-click to finish. **Esc** cancels the sketch. The connected segments form one model element. Select it to edit individual vertex coordinates in **Properties**.

In a level plan, drag a reference segment to move the whole line, arc or polyline. For an exact displacement, select the reference and choose **Modifier → Move Reference**. Enter X, Y and Z offsets in project units. A pinned reference must be set to **Free** first. Use the view’s **Hide references** or **Show references** control to change visibility independently for each plan.

## Place a wall on a rotating reference plane

1. Draw a horizontal reference line from the origin on Level 01.
2. Select **Modifier → Work Plane**, choose the line, select **Creation plane**, then choose **Wall** and Level 01.
3. In a millimetre project, enter start U/V of 0, 0 and end U/V of 2000, 0. Choose **Place**. The resulting wall is two metres long.
4. Select the parent line and set **Angle** to 90°. The wall rotates with it around the start point. Undo restores both in one operation.
5. To keep the wall independently, select it and choose **Detach from Plane**. Deleting a host with attached elements reports the dependents first. To remove the whole hosted branch, select the reference, choose **Delete with Dependents** and confirm. Undo restores the branch and its links.

The other plane choices are the perpendicular longitudinal plane and the two endpoint planes. A child reference line can use any of the four. A wall needs a horizontal baseline at its own level. When an edit would move its baseline away from that elevation, the transaction is refused.

## Draw a curved reference

In a plan choose **Modifier → Reference Arc**. Pick its centre, a start point to establish radius and bearing, then an ending direction. Placement measures the sweep counterclockwise. Properties accepts a negative sweep for clockwise rotation. For a 1.2-metre radius, enter `=1.2 m` in Radius. Use **Position → Pinned** to lock the datum and **Free** to edit it again. Mirror creates a reflected arc with the opposite sweep when copying.

A temporary snap assists a pick. For a persistent endpoint relationship between guides, place a child line on the parent's start or end plane. The straight reference also participates in the existing plan constraint solver. Reference arcs have their own geometry and do not expose the four straight-line hosting planes.

Use **View → Hide references** to hide both datum categories in the active modeling view. **Show references** restores them. Hidden datums no longer participate in viewport selection or snapping in that view. Other views retain their own setting.

## Reconstruct from a plan: connections and closing walls

**Insert → Reconstruct** reads a plan (image, PDF or a drawing of this project). After **Detect** the panel has a **Wall connections** section, switched on by default (the tick-box *Join wall ends and check rooms*). It does three things, all before anything is created:

- **Joins** wall ends that stop a little short of another wall, or run a little past it, by moving the end along the wall's own direction by at most 150 mm. Walls on the same line are merged and near-axis walls are straightened. Every change is listed under *Adjusted walls*; nothing else about a wall moves.
- **Finds the rooms the walls enclose** and marks every wall end that meets nothing with a red ring.
- **Proposes closing walls** for gaps up to 1.2 m. A proposed wall is *not* in your drawing, so it is shown dotted purple and is added only when you tick it (or press *Add the suggested closing walls*). Walls you add this way are recorded as **inferred**; the others as observed (as drawn) or adjusted.

Line patterns carry the meaning, not only colour: solid centre line = as drawn, dashed = adjusted, dotted = inferred. Untick *Join wall ends and check rooms* to generate the walls exactly as detected. The suggestion of which closing walls to add is exact up to 12 candidates; beyond that the panel says it is a rule of thumb.

The preview of a plan taken from a drawing of this project is now fitted to the whole plan. It used to start at the origin and could show only a strip of it.

## Recover construction features from a mesh or points

Turns a shape without a history into a part you can edit: extruded and turned features, added to each other and cut out of each other.

**From a body in Modeller.** Select it, press **Analyze → Recover features**, then **Accept into model**. The new part takes the place of the old one; the old one is hidden, not deleted.

**From a file.** Press **Insert → Recover features**, choose an OBJ mesh or an XYZ point list (`x y z`, optionally `nx ny nz`) and its unit, press **Analyse**, then **Accept into model**. A solid stored as a B-rep in a plain `.sgeo` file can be opened in Modeller and read from there.

What you see before you accept:

- **The picture** shows the rebuilt part: grey is the base, green was added, blue was cut away. Drag it or use the arrow keys to turn it. Move over a feature to mark it in the list; click to choose it.
- **The list** has the same features with their sizes. Change a size or take out a feature with its tick box and the part is rebuilt and compared again. **Undo my changes** goes back to what was read.
- **State.** *Candidate* is a proposal. *Validated* means the server rebuilt it and compared it with your input (distances, left-over surface, shared volume, overall size) and every check passed. *Accepted* means it is in your model, as one undo step. If your changes make the part differ from the input, SPADRA says so and asks before adding it.
- **More than one way.** A plate can be read as extruded upwards or sideways. When other readings fit just as well they are named, the button says *Accept this reading*, and you can pick another one under the feature.
- **Not modelled** lists what could not be read, with its share of the volume and the reason. **Evidence** and **Where each part came from** show what every feature was read from, down to the faces of the source when it has named faces.
- **Stop** ends a long analysis; nothing has been changed. **Reject** throws the proposal away. **Download .sgeo** gives the editable part; **Download .sdrw** gives a drawing of the sketch of every feature.

After accepting, select the part in Modeller. **Properties → Recovered features** lists its features:

- Click a size to change it. Holes that go through stay through when the part gets thicker.
- The eye switches a feature off and on.
- **Edit sketch** opens the feature's outline in Profiler as lines, arcs and circles. Change it there, then press **Update from sketch**. The outline has to stay one closed line, with holes inside it if you like.

Limits: lofts, sweeps, fillets and free-form surfaces are not read. A triangle mesh holds no true curves, so a round is read from its flat facets and a polygon with many sides looks the same as a circle. Point lists and simple drilled plates are read by the older plate reader: a flat-sided outline with round holes and bosses. The same shape is not proof of how the part was made.

## Recover unsaved work

While a project has unsaved changes, SPADRA keeps a recovery copy of it every minute (the newest two). The interval is `recovery_copy_seconds` in `configs/spadra_config.yaml`; 0 turns recovery copies off, and SPADRA then says so. When a copy cannot be written, for example because the disk is full, the status bar says so and your work stays open. If the program or the computer stops before you save, the next start offers them, and **File → Recover unsaved work…** lists them with their time and revision. A copy is checked file by file before it opens; it opens as a new, unsaved project (named "…(recovered)"), and nothing is overwritten. When you save, the recovery copies that this window made are removed; those of another open SPADRA window stay, and a copy that a running window still uses is marked as in use. A recovery copy holds the model, drawings and reports, not the provenance history.

**If a save is interrupted** (power, a crash, a full disk) the project is never left half old and half new: a save is first written completely next to the project and then put in place. The next time the project is opened or saved, SPADRA finishes a save that was complete and drops one that was not. Two SPADRA windows cannot save into the same project at the same moment; the second is told to try again.

**If a project's own file list is damaged**, opening it shows the backups that are inside its folder. Choose one to open it as a new, unsaved copy; the damaged folder is not changed.

## Strict mode for commands

Scripts and the assistant can send `strict: true` with a command (`/api/command`, `/api/exec/run`). Then a parameter the command does not use (for example a misspelt `heigth`) is refused with the closest valid name, and a door or window whose offset would leave its wall is refused instead of being moved inside it. Nothing changes when it is refused. Without `strict`, behaviour is as before: unknown keys are ignored and an opening beyond its wall is clipped.

## When a split is refused

If the kernel refuses a **Split** (typically a cutting plane that passes within about 10 nanometres of a corner, which would leave a sliver triangle), the dialog now says why in plain words. If moving the plane by at most 0.1 mm makes the cut pass every check on a copy of your model, it shows the exact size of that move and an **Apply with this repair** button. Nothing changes until you press it, and it is one undo step. If no safe repair exists the dialog says so and the project is untouched.

Face tools (**Subdivide Face**, **Extrude Face**, **Bevel Face**) also accept a persistent face reference (`face_ref`) in place of an SGEO face id, in every client; a reference that was split, merged, deleted or is ambiguous is refused with the reason, and a reference from another element is refused.

## What an export leaves out

An export's report lists what the file cannot carry. GLB, STL and OBJ now also name reconstructed elements (with how many are inferred or adjusted) and persistent geometry references. The native SGEO export names the commit record, the project's provenance record and non-default assistant settings, which stay in the SPADRA project. IFC is import only: SPADRA has no IFC writer.

## Assistance modes and learning

The assistant panel has an **Assistance** selector. It belongs to the project and is saved with it. Changing it is a setting, not an edit: the revision does not move, **Undo** leaves it alone and waiting proposals stay valid.

| Mode | What you get |
|---|---|
| Disabled | Optional assistance is off: no assistant requests, no assistant- or agent-made proposals, no suggestions. Waiting proposals are withdrawn. Command validation, the model check, geometry validation and the integrity checks on save and open stay active. A script you run yourself can still be proposed for review. |
| Manual (default) | The assistant answers when you ask a question or run an analysis. Nothing is offered unasked. |
| Assisted | Also suggestions for what you have selected: the findings of the model check and the connection check on those elements. |
| Proactive | Also findings that appeared since your last look, even on elements you have not selected, for example an approaching regulation threshold when regulation screening is on. |

In every mode a suggestion is only text, and a change to geometry or parameters is a proposal that needs your approval. Reading suggestions never changes the project. **Dismiss** hides a suggestion until its wording changes. **Show** selects the element.

**Learning** is off until you turn it on for the project (the *Learning* button). While on, your own decisions in this project are counted per kind of finding or proposal: approved, rejected, dismissed, acted on. Only counts are kept, in the project file; nothing is shared with other projects or agents and no model is trained. A kind you have dismissed at least three times and never acted on is listed last and is no longer raised unasked in Proactive mode; an error is never held back. You can read the counts, forget one kind, reset everything or set how long counts are kept (default 365 days). The report says when there are too few decisions to say anything and makes no claim that suggestions have improved. Save As keeps the mode but starts with no counts.

## Reviewing assistant work

Ask a supported question in the assistant panel with the relevant elements selected. Spatial answers describe relationships between world-space bounding boxes. A change to a wall refreshes its changed box on the next spatial query. An undo refreshes it again.

Review the proposal against the current project revision before approving. A failed command or interrupted verification rolls back the proposal. Use **Undo** to revert an approved proposal. Design alternatives remain individually undoable when the configured undo history can hold them. Opening another project, closing a project, or reopening the same saved revision ends the previous assistant conversation and invalidates its approvals.

The conversation holds 200 messages. Pending proposals stay available for review. When all 200 slots hold pending proposals, approve, reject, or cancel one before requesting another. Recent agent activity shows at most the latest 200 recorded calls for a request. The assistant API also returns the total number recorded in `agent_call_count`.

Open **SLAI agents** to see which integrations can run in this installation. The list also includes agents discovered in the installed factory without an application adapter. History uses the application's own provenance directory. On a temporary ledger write failure, the event waits in memory for its project's ledger to become writable. Pending events can be lost if the process terminates.

## Dimensions that follow the model

1. Annotate › Dimension. Click the first point, click the second, click where the line should go. Press **Tab** before a click to try another reference under the cursor.
2. A filled dot at an end means it follows the model (a wall face, axis, end or corner); a hollow dot means it is just a point.
3. To change the value, double-click the figure, type the new value and press Enter. The line under the box says what will move; if it cannot, it says why and nothing changes.
4. Select a dimension and open Properties › Associations to lock it, make it Reference only, choose which reference stays still, or (in a chain) show the overall dimension or hold the segments equal (EQ).
5. Choose **Chain** in the bar above the drawing to place a run of dimensions that share points; press Enter or double-click to finish.

If a command would break a lock, it is refused as a whole and the message names the dimension.

## Windows and doors

**Choose how a window opens.** Select the window. In Properties › Operation press one of the seven pictures (fixed, casement, tilt-and-turn, awning, hopper, horizontal sliding, vertical sliding). Set *Shown in 3D* to Open to see it move; plan, section and elevation show the same motion, and the view option Annotation › **Opening indications** hides the symbols.

**Use your own 3D panel.** Select the window or door. In Properties › Panel / Leaf press **Browse…**, pick a `.sgeo` file, check the preview and press **Use this panel**. Cancel changes nothing; Undo takes it back. If the panel does not fit, the message says by how much and nothing is changed; choose *Fit inside the leaf* to scale it.

**Add glazing bars.** Select the window. In Properties › Glazing grid set it to On and enter the number of horizontal and vertical bars (the window then has one more row and one more column of panes). For a custom panel the bars need a glazing rectangle: use the one in the file, or enter left, bottom, right and top once.

More: [Windows and doors reference](WINDOWS_AND_DOORS.md).

## View depth on or off

Select a plan view, then Properties › View › **View depth**. On looks down to the depth you set; off looks no deeper than the bottom of the view range. Your depth value is kept, so switching it back on restores it.

## Moving a dimension line

Select a dimension (a single one, or any dimension in a chain) and drag the square handle on its line. The line only slides sideways, at right angles to what it measures, so the measured points and the value never change. A dashed preview shows where it will land; release to place it, or press Esc to cancel. In a chain, all the dimensions move together so the run stays in one straight line, and undo puts them back in one step.

Not available yet: dragging a witness (extension) line on its own, and resetting it. That needs a change to the shared SLAI drawing format, which has no place to store it; it was not done here. Driving dimensions and dimensions in 3D are also not verified.

## Building-regulation screening and correction

Open **Analyze → Regulations**. Enable assistance, choose jurisdiction, construction status, building/use function and reference date, then save. The warning margin marks proximity to a limit; it does not change the legal limit. Disable assistance to remove regulation alerts. Current dataset coverage is restricted to the installed Dutch new-build door-passage checks. The clear-opening facts are estimates from opening and frame parameters; door hardware, floor thresholds and detailed room/route applicability are not fully represented. Aruba and US entries are source references, not operational rule datasets.

Yellow translucent regions in plans/sections/elevations and boxes in 3D mark rule-checked non-compliant findings. Amber denotes an unverified screening finding. Overlays use the same 25% fill opacity in 2D and 3D, do not create model objects and are excluded from clean 3D captures. Click an alert to inspect the element's rule, source, value, limit, headroom, assumptions and context; hold Shift, Ctrl or Alt while clicking to select the element as usual. Approaching limits and insufficient evidence remain in the findings list and are not rendered as confirmed violations. Reports refresh after project changes and manual checks; stale revision highlights are suppressed. A finding is not a compliance certificate.

For supported door width/height corrections, inspect the finding, choose **Preview a correction**, review the changes and side effects, then explicitly press **Apply** or cancel. Unverified datasets require the existing explicit opt-in; a failed verification or truncated report blocks corrections regardless of opt-in. The preview runs on a scratch copy; a missing or unresolved target, worsening of other findings or new model-check errors refuses the proposal. Approval is bound to the preview's exact rule evidence and model errors. SPADRA reevaluates inside the undoable command group and requires a durable validation record before retaining the change. A successful correction can be reverted with one Undo. The history shows system-proposed rule evidence and human approval, validation before commit, and the final applied/failed outcome. If history is unavailable, correction is blocked; inspect **Analyze → History**. These checks cover only installed rules and available model facts, not all engineering or legal obligations.

Use **Check again** to record a fresh check and **Export JSON/CSV** for the report. An incomplete report explicitly says so. Verify the source and applicability independently before making a design or permit decision. Full browser, persistence and dependency-backed regression verification remains required before release.

## Modeller

Open **Plug-ins → Modeller**. Choose **New** and a starting point (blank, tower, column, slab, façade, shell or space frame), or **Open** a `.sgeo` file.

1. **Create** a shape from the Create tab, or pick a starting point. Give a size as a number, a unit (`2 m`) or a formula such as `Width / 2`.
2. **Parameter** defines a named value or formula. Change it later and everything that uses it updates. A formula that loops back on itself, or a value outside its limits, is refused with the reason.
3. **Modify** a body: choose a category and a modifier (bend, twist, array, subdivision, panelize, …). Modifiers are listed in the **Stack** tab, where you can change, reorder, disable or remove them. Click a value to edit it.
4. **Make editable** turns a body into a mesh whose faces you can select and extrude, inset, subdivide, flip or delete. This applies its modifiers and clears them.
5. **Move** what you have selected with the pointer: whole objects, or vertices, edges and faces (pick the level at the bottom; **W** arms the Move tool). **Ctrl** or **X/Y/Z** lock one axis, **Esc** cancels. The viewport is dark by default; the **Dark world / Light world** button switches.
6. **Check** lists problems (open edges, self-intersections, panels wider than a limit). An edit that would add a new error is refused; the reason is shown.
7. **Undo/Redo** step through operations. A refused or failed operation leaves the model exactly as it was.

**Profiler.** *From Profiler* extrudes or revolves a region of an open Profiler drawing. *Refresh profile* updates that body after you change the drawing. *Section to Profiler* cuts the selected body with a plane and opens the outline in Profiler.

**Project.** *Send to SPADRA* creates or updates an object in the open project (static copy, embedded model, or a link to the saved file); *Check upload* shows what it would do. Select an embedded object in the project and use **Edit in Modeller** to change it, then send it back.

**Assistant.** Type a request such as "Create a curved facade with 24 vertical divisions and a maximum panel size of 1,500 mm", "Set Twist to 120 degrees" or "Check the model". It is a fixed set of patterns, not a language model; anything else is answered with what it can do. The result is a proposal you can review (with its check) and approve or reject. If the model changed since the proposal was made, approval is refused and you ask again. An approved proposal is one undo step.

**Before a simulation.** **Analyze → Simulation check** goes through the steps an analysis needs and says for each whether it passed: the units and values, the modelling steps, a closed valid solid, a surface a mesher can use, and supports and loads. To add those, choose *Face* at the bottom, select faces and press **Faces are a support** or **Faces carry a load**. *Element size* is optional; it points out edges shorter than your elements. SPADRA has no finite-element solver, so *Simulation* always says **not assessed**. "Ready for a mesher" is about the geometry only, never about strength or safety.

**Clashes.** **Analyze → Clashes** compares the visible bodies: which overlap and how much volume they share, which only touch, and which are closer than the *Clearance* you give. A pair that could not be measured is listed as such.

**Labelled mesh.** **Analyze → Labelled mesh** saves the body as triangles (`.json`) that say which face, body and step each one came from, with the sharp edges, for a mesher or another program.

**Library.** *Save to library* keeps the model by category for reuse.

**Constraints.** The **Constraints** tab on the right lists constraints and dimensions; choose a kind, the objects and a value, and the solver reports the degrees of freedom left.

**Rounding edges.** On a mesh: **Mesh → Bevel edges** (chamfer, several-step bevel or fillet; select faces to limit it to their edges) or **Modify → Edges**. On a **B-rep** solid: select the two faces that meet at an edge (click, then shift-click) and choose **Bevel edges**; the result is an exact flat or cylindrical face.

**NURBS and B-rep.** **Create → NURBS shape** or **NURBS through points** makes a smooth surface; **Mesh → Move NURBS point** and **Refine NURBS** edit it. **Create → B-rep shape**, **B-rep extrude** and **B-rep revolve** make exact solids. If an action does nothing, the status line says why (for example, a round that is too wide for the face).

Limits: no NURBS trimming; B-rep fillet only on straight edges between flat faces; Boolean needs optional packages and reports when they are missing. See [docs/MODELLER.md](MODELLER.md).

## Sheets: arrange, edit by hand, print and export

**What you are editing.** On a sheet you edit *where things sit on the paper*. Moving or turning a viewport never changes the view it shows, its camera, its scale, its annotations or the model; to change the view itself, right-click the viewport and choose **Open the view**. A note at the bottom of the sheet says which kind of editing you are in.

### Selecting and moving
- Click a viewport (or the sheet name) to select it; **Ctrl** or **Shift**-click adds or removes one. Drag on empty paper to draw a selection rectangle: dragging to the right selects what is wholly inside, dragging to the left what the rectangle touches. **Ctrl+A** selects everything, **Esc** clears the selection.
- Drag to move the selection (several move together and keep their arrangement). Locked viewports do not move; the pointer shows it.
- **Arrow keys** nudge the selection by 1 mm (Shift: 0.1 mm, Ctrl: 10 mm). With nothing selected the arrow keys pan the sheet. Pan with the middle mouse button, or hold Space and drag; the wheel zooms.
- **Snapping**: while you drag, edges, middles, the margin, the title block, other viewports and your own guides pull the selection in; the line it landed on is shown, with the clear distance to the neighbours. Overlaps, the title block and the frame are marked in red. Hold **Alt** to switch snapping off for that drag. Right-click empty paper for the snap settings (edges, centres, guides, a grid of 1 to 25 mm). Right-click empty paper to add a vertical or horizontal **guide** at that point; drag a guide to move it, drop it off the paper to remove it.
- **Rotate**: select one viewport and drag the round handle above it (15° steps, Alt for free), or use Rotate in the ribbon or the context menu. The viewport turns about the middle of what it occupies; its title and annotations turn with it.
- Right-click a viewport for: open the view, title, lock, rotate, bring to front, align and distribute (align lines up with the first viewport you selected), arrange, remove from the sheet. The Properties panel (with the sheet selected) is the place for exact numbers.
- Double-click a viewport to change its title, the sheet name to rename the sheet.

### The sheet name on the paper
The sheet name is one value: renaming the sheet (double-click the name, or Properties) updates the Project Browser, the title block's name field and the exported file names. The **sheet-name element** is the printed copy of it: select it and drag it, lock it, change font, size, weight, style, colour, alignment, rotation and offset in Properties, hide it (the name itself stays) or **Reset position and look**. New sheets show it; sheets made before this feature keep it hidden.

### Arrange
**Arrange** (ribbon, or right-click) opens a panel and previews the result on the sheet itself before anything moves. It knows what each viewport really occupies (the drawing, its title, grid bubbles, level lines and labels, section marks, room tags, rotation) and the title block, revision table, notes, sheet name and the frame; viewports never overlap any of them and keep the spacing you set (horizontal and vertical, 0 to 100 mm).
- **Automatic** moves only what is in conflict; **Grid**, **Compact** and **By view type** lay everything out; **Selected viewports only** arranges just the ones you selected.
- Locked viewports stay. Scales, rotations and contents never change, and nothing is moved to another sheet.
- If it does not fit, nothing moves; the panel names the viewports that do not fit and why, and offers choices you decide on: a larger paper, a smaller scale for a named view, unlocking, or placing views on another sheet.
- **Apply** is one undo step (Ctrl+Z puts everything back, Ctrl+Y repeats it); **Cancel** or **Esc** leaves the sheet untouched.

### Print and export several sheets
**Print sheets** (Sheet ribbon, or right-click a sheet in the Project Browser; Ctrl/Shift-click sheets there to pick several) lists every sheet with number, name, paper, orientation and whether it can be exported.
- Tick sheets, drag them (or use the arrows) into the order to print, use **This sheet**, **All sheets** or a **saved set** (Save as set… keeps the selection and order with the project).
- **Export PDF** writes one PDF with every sheet, or one PDF per sheet (a zip when downloaded), each page at its sheet's own paper size and orientation, or all placed on one paper (the scale factor is reported, since printed drawing scales then no longer hold). File names come from a pattern (`{number} {name} {revision} {project} {project_number} {paper} {index} {date}`); existing files are never overwritten unless you choose Replace and confirm. Colour, greyscale or black-and-white, and the quality of pictures (drawings stay vectors) are options.
- The export reports each sheet: written, or why it was not. A failed sheet never discards the others (or choose to stop at the first failure), and no sheet is skipped or written twice without being listed. The export can be cancelled while it runs.
- **Print…** sends the selected sheets, in order, each on a page of its own paper size, through the browser's print dialog (the printer, its quality and colour are that dialog's).
- Fonts are put inside the PDF, only the characters that are used, so it looks the same on every computer, also with Greek, Cyrillic, Arabic, Hebrew or Asian text. The characters come from fonts installed on the computer that exports. A character that none of them has is replaced by "?" with a warning that names it. Without the `fonttools` library the older behaviour applies: fonts are named, not embedded, and only Western European characters are written.
- PNG and JPEG pictures can be placed. Other picture types are refused by name.
