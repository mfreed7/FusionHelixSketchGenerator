# FusionHelixSketchGenerator

A Fusion 360 Python add-in that creates a constant-diameter helix as a non-planar, locked spline in the sketch currently being edited.

## Install

1. In Fusion, open **Utilities > Add-Ins > Scripts and Add-Ins**.
2. On the **Add-Ins** tab, click the green **+** button beside **My Add-Ins**.
3. Select the `FusionHelixSketchGenerator` directory, then run **FusionHelixSketchGenerator**.
4. Optionally enable **Run on Startup** in Fusion's add-in manager.

While editing a sketch, use **Sketch > Create > Create Helix**. The command is intentionally placed only in the contextual Sketch toolbar.

## Definitions

- **Axis:** a construction axis, straight sketch line, or straight model edge. Heights are signed distances from its origin along its positive direction. A finite line or edge uses its start point as the origin.
- **Angles:** either start/end angles, or a start angle plus total rotation. Negative values and values beyond 360 degrees are supported.
- **Angle zero:** active-sketch +X projected onto the plane perpendicular to the selected axis. Positive angles follow the right-hand rule about the positive axis.
- **Axial position:** either start/end heights, or an offset plus total axial distance. Negative values are supported.
- **Diameter:** constant for the entire helix and must be positive.

All numeric fields are native Fusion value inputs. They accept equations and units such as `35/2`, `3 in`, or `10 mm + 0.25 in`; values without explicit units use the document's default units.

## Preview and editing

After an axis is selected and the numeric inputs are valid, the helix is previewed directly in the active sketch. Fusion replaces the preview as inputs change, removes it on **Cancel**, and commits the displayed spline on **OK**.

The committed curve is a `SketchFixedSpline`. It cannot be dragged, reshaped through fit points, or changed by sketch dimensions. To change it, right-click the generated curve and choose **Edit Helix...**. The original input modes, expressions, and axis are restored in the dialog. If the referenced axis was deleted, select a replacement axis before continuing.

Editing has the same live preview behavior as creation. **Cancel** restores the original curve and parameter data; **OK** commits the displayed result. The curve keeps its Fusion entity identity during an edit.

