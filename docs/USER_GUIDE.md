# SPADRA User Guide

## Start and open a project

After the loading screen, choose **New Project**, **Open Project**, or **Latest Project**. Latest Project shows the saved project name. On the first launch, this action is disabled. You can dismiss the dialog and use the project menu later.

**New Project** asks for a name and drawing unit. Keep the default project location or choose **Browse** and select a parent folder. Create writes the project package at that location. If the destination already exists, choose another name or parent folder.

**Open Project** opens a folder chooser. Select the folder ending in `.spadra` and confirm. A project package contains its manifest, model and drawings. Select the whole package, including when opening a copy from another drive. For a moved project, browse to its new location. If opening fails, keep the original package intact and check that all its files are accessible. A cloud-synchronised project must be available locally.

Use **Save** to write changes. **Save As** creates a separate project. Before switching projects, the unsaved-changes dialog lets you save, discard, or cancel. The existing autosave settings control the interval for saving dirty projects. Use the project's backups and recovery controls to open an earlier revision as a separate, unsaved project.

## Draw a straight reference line

1. Open a floor plan. In the **Modifier** ribbon choose **Reference Line**.
2. Pick the start and end. Both initially use the elevation of the plan. The line appears in green and has no physical volume.
3. Select the line. In **Properties**, give it a name and inspect the start and end coordinates. Coordinates and length are displayed in millimetres. Angle is measured in degrees from the positive X axis.
4. To create a one-metre rotating guide, set **Length** to **1000** and **Angle** to **90**. The start stays fixed and the end turns towards positive Y. Set **Inclination** to raise or lower the end.
5. Open the 3D view to inspect the resulting position. Save and reopen the project to keep the geometry. Undo and redo use the project command history.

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

## Reviewing assistant work

Ask a supported question in the assistant panel with the relevant elements selected. Spatial answers describe relationships between world-space bounding boxes. A change to a wall refreshes its changed box on the next spatial query. An undo refreshes it again.

Review the proposal against the current project revision before approving. A failed command or interrupted verification rolls back the proposal. Use **Undo** to revert an approved proposal. Design alternatives remain individually undoable when the configured undo history can hold them. Opening another project, closing a project, or reopening the same saved revision ends the previous assistant conversation and invalidates its approvals.

The conversation holds 200 messages. Pending proposals stay available for review. When all 200 slots hold pending proposals, approve, reject, or cancel one before requesting another. Recent agent activity shows at most the latest 200 recorded calls for a request. The assistant API also returns the total number recorded in `agent_call_count`.

Open **SLAI agents** to see which integrations can run in this installation. The list also includes agents discovered in the installed factory without an application adapter. History uses the application's own provenance directory. On a temporary ledger write failure, the event waits in memory for its project's ledger to become writable. Pending events can be lost if the process terminates.
