# FusionHelixSketchGenerator

A Fusion 360 Python add-in that creates a helix as a non-planar, locked spline in the sketch currently being edited.

## Install

1. In Fusion, open **Utilities > Add-Ins > Scripts and Add-Ins**.
2. On the **Add-Ins** tab, click the green **+** button beside **My Add-Ins**.
3. Select the `FusionHelixSketchGenerator` directory, then run **FusionHelixSketchGenerator**.
4. Optionally enable **Run on Startup** in Fusion's add-in manager.

While editing a sketch, use **Sketch > Create > Create Helix**. The command is intentionally placed only in the contextual Sketch toolbar.

## Definitions

- **Axis:** a construction axis, straight sketch line, or straight model edge. Heights are signed distances from its origin along its positive direction. A finite line or edge uses its start point as the origin.
- **Angles:** use start/end angles, a start angle plus total rotation, **Start and End Point**, or **Start point**. Numeric angles support negative values and values beyond 360 degrees. In point mode, select sketch points, model vertices, or construction points away from the axis. The radius changes linearly between the two points, allowing a tapered spiral. The helix travels in the positive angular direction to the end point, making one full turn when the points have the same angular position. Axial position and diameter come from the points, so their controls are disabled.
- **Start point** (formerly **Start Point and Rotation**) uses the selected point’s angle, height and diameter. Choose an axial definition.
  - **Rotation and axial distance** keeps the original linear behavior. Existing helices open with this option.
  - **Rotation, axial distance and power** anchors the ramp at the selected point. Set **Height exponent** to 2 for a quadratic. **Total rotation** sets the section length in degrees. **Total axial distance** applies to the full ramp defined by **Quadratic origin angle** and **Quadratic total rotation**. **Quadratic origin angle** is relative to the selected point. At 0° the ramp starts at the point. With positive rotation, −90° starts the ramp 90° before the point. For example, with a −90° origin, 180° quadratic rotation and 8 mm rise, a 90° section climbs 6 mm. Earlier point-based power curves retain their absolute origin until edited. The editor converts it to the equivalent offset when opened.
- **Angle zero:** active-sketch +X projected onto the plane perpendicular to the selected axis. Positive angles follow the right-hand rule about the positive axis.
- **Axial position:** start/end heights, offset plus total axial distance, a shared power curve, or **Start point and height**. The last option takes only the selected point’s position along the axis as the starting height, plus a signed total axial distance; the point does not need to lie on the spiral. This axial option is available with numeric angle definitions. Negative heights and distances are supported. The power mode uses `base height + total axial distance × ((angle − quadratic origin angle) / (quadratic end angle − quadratic origin angle))^exponent`; an exponent of 2 gives a quadratic ramp. The quadratic angle field follows the helix angle mode: end angle or total rotation. The helix start/end angles select a section of the full ramp. Give adjoining sections the same base height, distance, quadratic angles, and exponent so they meet exactly.
- **Diameter:** constant and positive in the numeric angle modes; derived from the points in point mode.

All numeric fields are native Fusion value inputs. They accept equations and units such as `35/2`, `3 in`, or `10 mm + 0.25 in`; values without explicit units use the document's default units.

## Preview and editing

After an axis is selected and the numeric inputs are valid, the helix is previewed directly in the active sketch. Fusion replaces the preview as inputs change, removes it on **Cancel**, and commits the displayed spline on **OK**.

The committed curve is a `SketchFixedSpline`. It cannot be dragged, reshaped through fit points, or changed by sketch dimensions. To change it, right-click the generated curve and choose **Edit Helix...**. The original input modes, expressions, and axis are restored in the dialog. If the referenced axis or a point was deleted, select a replacement before continuing. Point-based helices refresh when their referenced points or axis move. Start point helices also refresh when any active rotation, distance or power expression changes. Helices using an axial start point refresh when that point, the axis, or an active expression changes.

When a referenced point, dimension or parameter changes, the add-in checks affected helices after a Fusion command completes and Fusion returns to the Select command. Keep the add-in running for automatic refresh. After **Compute All**, changed helices update in a dialog-free **Refresh Helices** command when Fusion returns to Select. The add-in processes sketches in timeline order, resolves each group immediately before updating it, and rescans for changed dependents until stable. A bounded retry limit stops circular updates. Numeric helices are checked at their endpoints and interior interpolation points even when the input values have not changed. Unresolved parameter expressions produce a warning and must be corrected before editing or retrying with **Compute All**. The editor preserves the saved expressions. Edit Helix also includes pending updates in the same sketch. If Fusion rejects the exact solve, linear **Start point** curves can temporarily extend by 0.5 mm before retrying the exact targets. Automatic refresh is a separate undo step. If this command fails, automatic updates pause for that design to prevent repeated solver alerts. Manual edits remain available. After correcting the problem, run **Compute All** or restart the add-in to retry. A point dragged while the Select command remains active may not be checked until that command ends; pressing Escape ends it. The add-in also checks when it starts. If a preview fails, select and copy the error text from the dialog; full details are also logged to Fusion’s text commands log. Point-defined modes interpolate the curve without creating a temporary fitted spline in the sketch. Older power-mode helices keep their original geometry; when edited, their saved angles initialize the quadratic origin and end/rotation fields so the existing shape is preserved.

Editing has the same live preview behavior as creation. **Cancel** restores the original curve and parameter data; **OK** commits the displayed result. Edits and automatic refresh preserve the spline’s identity.

### Refresh troubleshooting

During automatic updates in the design timeline, the add-in advances from the first affected sketch through later helix sketches before restoring the original marker. This lets a projected point move and its rail update before a downstream loft runs. If a projected point has been replaced with another point at the same location, use **Edit Helix** to select the intended point. A coincident position alone does not establish a link.

Version 2.0.12 writes a bounded local trace to `FusionHelixSketchGenerator-refresh.jsonl` in the system temporary directory. It records refresh stages, sketch names, curve counts, endpoints and point references in sketch millimeters, and any failures. Run **Compute All** to capture a snapshot even when no update is pending.
