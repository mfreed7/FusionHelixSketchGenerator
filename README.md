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
- **Angles:** use start/end angles, a start angle plus total rotation, or **Start and End Point**. Numeric angles support negative values and values beyond 360 degrees. In point mode, select sketch points, model vertices, or construction points away from the axis. The radius changes linearly between the two points, allowing a tapered spiral. The helix travels in the positive angular direction to the end point, making one full turn when the points have the same angular position. Axial position and diameter come from the points, so their controls are disabled.
- **Angle zero:** active-sketch +X projected onto the plane perpendicular to the selected axis. Positive angles follow the right-hand rule about the positive axis.
- **Axial position:** start/end heights, offset plus total axial distance, or a shared power curve. Negative heights and distances are supported. The power mode uses `base height + total axial distance × ((angle − quadratic origin angle) / (quadratic end angle − quadratic origin angle))^exponent`; an exponent of 2 gives a quadratic ramp. The quadratic angle field follows the helix angle mode: end angle or total rotation. The helix start/end angles select a section of the full ramp. Give adjoining sections the same base height, distance, quadratic angles, and exponent so they meet exactly.
- **Diameter:** constant and positive in the numeric angle modes; derived from the points in point mode.

All numeric fields are native Fusion value inputs. They accept equations and units such as `35/2`, `3 in`, or `10 mm + 0.25 in`; values without explicit units use the document's default units.

## Preview and editing

After an axis is selected and the numeric inputs are valid, the helix is previewed directly in the active sketch. Fusion replaces the preview as inputs change, removes it on **Cancel**, and commits the displayed spline on **OK**.

The committed curve is a `SketchFixedSpline`. It cannot be dragged, reshaped through fit points, or changed by sketch dimensions. To change it, right-click the generated curve and choose **Edit Helix...**. The original input modes, expressions, and axis are restored in the dialog. If the referenced axis or a point was deleted, select a replacement before continuing. Point-based helices refresh when their referenced points or axis move.

When a referenced dimension or parameter changes, the add-in re-evaluates saved expressions and refreshes affected helices after the Fusion command completes. Keep the add-in running for automatic refresh. Older power-mode helices keep their original geometry; when edited, their saved angles initialize the quadratic origin and end/rotation fields so the existing shape is preserved.

Editing has the same live preview behavior as creation. **Cancel** restores the original curve and parameter data; **OK** commits the displayed result. The curve keeps its Fusion entity identity during an edit.

