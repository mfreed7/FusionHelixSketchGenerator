"""FusionHelixSketchGenerator add-in for creating 3D sketch helices in Fusion."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import tempfile
from pathlib import Path
import math
import traceback
from typing import NamedTuple, Callable

import adsk.core
import adsk.fusion


CREATE_COMMAND_ID = "combot_FusionHelixSketchGenerator_createHelix"
CREATE_COMMAND_NAME = "Create Helix"
CREATE_COMMAND_DESCRIPTION = "Create a constant-diameter helix in the active sketch."
EDIT_COMMAND_ID = "combot_FusionHelixSketchGenerator_editHelix"
EDIT_COMMAND_NAME = "Edit Helix..."
EDIT_COMMAND_DESCRIPTION = "Edit this generated helix."
PANEL_ID = "SketchCreatePanel"
REFRESH_COMMAND_ID = "combot_FusionHelixSketchGenerator_refreshCurves"
REFRESH_EVENT_ID = "combot_FusionHelixSketchGenerator_refresh"

# Keep the original attribute group so helices created by older versions remain editable.
ATTRIBUTE_GROUP = "combot_myHelixGenerator"
ATTRIBUTE_NAME = "helixData"
METADATA_SCHEMA = 1

POINTS_PER_TURN = 32
MAX_FIT_POINTS = 5000
GEOMETRY_TOLERANCE = 1.0e-9

ANGLE_MODE_ID = "angleMode"
ANGLE_END_ITEM = "Start and end angles"
ANGLE_ROTATION_ITEM = "Start angle and rotation"
ANGLE_POINTS_ITEM = "Start and End Point"
ANGLE_POINT_ROTATION_ITEM = "Start point"
START_POINT_ID = "startPoint"
END_POINT_ID = "endPoint"
POINT_ERROR_ID = "pointError"
PREVIEW_ERROR_ID = "previewError"
START_ANGLE_ID = "startAngle"
END_ANGLE_ID = "endAngle"
ROTATION_ID = "rotation"

POINT_HEIGHT_MODE_ID = "pointHeightMode"
POINT_DISTANCE_ITEM = "Rotation and axial distance"
POINT_POWER_ITEM = "Rotation, axial distance and power"
HEIGHT_MODE_ID = "heightMode"
HEIGHT_END_ITEM = "Start and end heights"
HEIGHT_DISTANCE_ITEM = "Offset and axial distance"
HEIGHT_POWER_ITEM = "Offset, axial distance and power"
HEIGHT_POINT_ITEM = "Start point and height"
HEIGHT_POINT_ID = "heightPoint"
START_HEIGHT_ID = "startHeight"
END_HEIGHT_ID = "endHeight"
AXIAL_DISTANCE_ID = "axialDistance"
HEIGHT_EXPONENT_ID = "heightExponent"
POWER_ORIGIN_ID = "powerOriginAngle"
POINT_ORIGIN_ID = "pointOriginAngle"
POWER_ROTATION_ID = "powerTotalRotation"
POWER_END_ID = "powerEndAngle"

AXIS_ID = "axis"
DIAMETER_ID = "diameter"

POINT_POWER_IDS = (HEIGHT_EXPONENT_ID, POINT_ORIGIN_ID, POWER_ROTATION_ID)

AXIS_DEPENDENT_INPUT_IDS = (
    POINT_HEIGHT_MODE_ID,
    POINT_ORIGIN_ID,
    ANGLE_MODE_ID,
    START_ANGLE_ID,
    END_ANGLE_ID,
    ROTATION_ID,
    HEIGHT_MODE_ID,
    START_HEIGHT_ID,
    END_HEIGHT_ID,
    AXIAL_DISTANCE_ID,
    HEIGHT_EXPONENT_ID,
    POWER_ORIGIN_ID,
    POWER_ROTATION_ID,
    POWER_END_ID,
    DIAMETER_ID,
)

# Fusion event handlers must remain referenced for as long as their events live.
_handlers: list[object] = []
_marking_menu_handler: object | None = None
_pending_edit_token = ""
_refreshing = False
_command_active = False
_refresh_event = None
_refresh_pending = False
_inventory_requested = False
_paused_designs = []


def _ui() -> adsk.core.UserInterface | None:
    app = adsk.core.Application.get()
    return app.userInterface if app else None


def _active_design() -> adsk.fusion.Design | None:
    app = adsk.core.Application.get()
    return adsk.fusion.Design.cast(app.activeProduct) if app else None


def _active_sketch() -> adsk.fusion.Sketch | None:
    design = _active_design()
    if not design:
        return None
    return adsk.fusion.Sketch.cast(design.activeEditObject)


def _find_by_token(token: str) -> list[adsk.core.Base]:
    design = _active_design()
    if not design or not token:
        return []
    return list(design.findEntityByToken(token))


def _fixed_spline_by_token(token: str) -> adsk.fusion.SketchFixedSpline | None:
    for entity in _find_by_token(token):
        spline = adsk.fusion.SketchFixedSpline.cast(entity)
        if spline:
            return spline
    return None


def _axis_by_token(token: str) -> adsk.core.Base | None:
    for entity in _find_by_token(token):
        try:
            _axis_line(entity)
            return entity
        except ValueError:
            continue
    return None


def _metadata_attribute(
    spline: adsk.fusion.SketchFixedSpline,
) -> adsk.core.Attribute | None:
    return spline.attributes.itemByName(ATTRIBUTE_GROUP, ATTRIBUTE_NAME)


def _load_metadata(spline: adsk.fusion.SketchFixedSpline) -> dict[str, object] | None:
    attribute = _metadata_attribute(spline)
    if not attribute:
        return None
    try:
        data = json.loads(attribute.value)
        if not isinstance(data, dict) or data.get("schema") != METADATA_SCHEMA:
            return None
        return data
    except (TypeError, ValueError):
        return None


def _is_managed_helix(entity: adsk.core.Base) -> adsk.fusion.SketchFixedSpline | None:
    spline = adsk.fusion.SketchFixedSpline.cast(entity)
    return spline if spline and _load_metadata(spline) else None


def _selected_item(drop_down: adsk.core.DropDownCommandInput) -> str:
    selected = drop_down.selectedItem
    return selected.name if selected else ""


def _point_power_selected(inputs):
    return _selected_item(adsk.core.DropDownCommandInput.cast(inputs.itemById(POINT_HEIGHT_MODE_ID))) == POINT_POWER_ITEM


def _sync_mode_visibility(inputs: adsk.core.CommandInputs) -> None:
    angle_mode = adsk.core.DropDownCommandInput.cast(inputs.itemById(ANGLE_MODE_ID))
    use_end_angle = _selected_item(angle_mode) == ANGLE_END_ITEM
    use_points = _selected_item(angle_mode) == ANGLE_POINTS_ITEM
    use_point_rotation = _selected_item(angle_mode) == ANGLE_POINT_ROTATION_ITEM
    use_start_point = use_points or use_point_rotation
    inputs.itemById(START_ANGLE_ID).isVisible = not use_start_point
    inputs.itemById(START_POINT_ID).isVisible = use_start_point
    inputs.itemById(END_POINT_ID).isVisible = use_points
    height_mode = adsk.core.DropDownCommandInput.cast(inputs.itemById(HEIGHT_MODE_ID))
    use_height_point = _selected_item(height_mode) == HEIGHT_POINT_ITEM and not use_start_point
    inputs.itemById(POINT_ERROR_ID).isVisible = use_start_point or use_height_point
    inputs.itemById(END_ANGLE_ID).isVisible = use_end_angle
    inputs.itemById(ROTATION_ID).isVisible = not use_end_angle and not use_points

    height_mode.isVisible = not use_point_rotation
    inputs.itemById(POINT_HEIGHT_MODE_ID).isVisible = use_point_rotation
    use_end_height = _selected_item(height_mode) == HEIGHT_END_ITEM
    use_power = _point_power_selected(inputs) if use_point_rotation else _selected_item(height_mode) == HEIGHT_POWER_ITEM
    inputs.itemById(HEIGHT_POINT_ID).isVisible = use_height_point
    inputs.itemById(START_HEIGHT_ID).isVisible = not use_point_rotation and not use_height_point
    inputs.itemById(END_HEIGHT_ID).isVisible = use_end_height and not use_point_rotation
    inputs.itemById(AXIAL_DISTANCE_ID).isVisible = not use_end_height or use_point_rotation
    inputs.itemById(HEIGHT_EXPONENT_ID).isVisible = use_power
    inputs.itemById(POWER_ORIGIN_ID).isVisible = use_power and not use_point_rotation
    inputs.itemById(POINT_ORIGIN_ID).isVisible = use_power and use_point_rotation
    inputs.itemById(POWER_END_ID).isVisible = use_power and use_end_angle
    inputs.itemById(POWER_ROTATION_ID).isVisible = use_power and not use_end_angle


def _sync_axis_dependent_inputs(inputs: adsk.core.CommandInputs) -> None:
    axis_input = adsk.core.SelectionCommandInput.cast(inputs.itemById(AXIS_ID))
    enabled = axis_input.selectionCount == 1
    mode = _selected_item(adsk.core.DropDownCommandInput.cast(inputs.itemById(ANGLE_MODE_ID)))
    use_points = mode == ANGLE_POINTS_ITEM
    use_point_rotation = mode == ANGLE_POINT_ROTATION_ITEM
    for input_id in AXIS_DEPENDENT_INPUT_IDS:
        inputs.itemById(input_id).isEnabled = enabled and (
            not (use_points or use_point_rotation) or input_id == ANGLE_MODE_ID
            or (use_point_rotation and input_id in (
                POINT_HEIGHT_MODE_ID, ROTATION_ID, AXIAL_DISTANCE_ID, *POINT_POWER_IDS)))
    inputs.itemById(START_POINT_ID).isEnabled = enabled and (use_points or use_point_rotation)
    inputs.itemById(END_POINT_ID).isEnabled = enabled and use_points
    height_mode = adsk.core.DropDownCommandInput.cast(inputs.itemById(HEIGHT_MODE_ID))
    inputs.itemById(HEIGHT_POINT_ID).isEnabled = enabled and not (use_points or use_point_rotation) and _selected_item(height_mode) == HEIGHT_POINT_ITEM

    # Fusion treats isEnabled on selection inputs as focus, so choose the
    # next pick only after all of the selection inputs have been configured.
    if enabled and use_points:
        _focus_next_point(inputs)


def _focus_next_point(inputs):
    for input_id in (START_POINT_ID, END_POINT_ID):
        point = adsk.core.SelectionCommandInput.cast(inputs.itemById(input_id))
        if point.isVisible and not point.selectionCount:
            point.hasFocus = True
            return


def _axis_line(entity: adsk.core.Base) -> tuple[adsk.core.Point3D, adsk.core.Vector3D]:
    """Return a stable origin and positive direction for a supported axis entity."""
    construction_axis = adsk.fusion.ConstructionAxis.cast(entity)
    if construction_axis:
        geometry = construction_axis.geometry
        return geometry.origin.copy(), geometry.direction.copy()

    sketch_line = adsk.fusion.SketchLine.cast(entity)
    if sketch_line:
        geometry = sketch_line.worldGeometry
        origin = geometry.startPoint.copy()
        direction = geometry.startPoint.vectorTo(geometry.endPoint)
        return origin, direction

    edge = adsk.fusion.BRepEdge.cast(entity)
    if edge:
        geometry = edge.geometry
        line = adsk.core.Line3D.cast(geometry)
        if line:
            origin = line.startPoint.copy()
            direction = line.startPoint.vectorTo(line.endPoint)
            return origin, direction

    raise ValueError("Select a construction axis, straight sketch line, or straight model edge.")


def _normalized_components(vector: adsk.core.Vector3D) -> tuple[float, float, float]:
    length = math.sqrt(vector.x * vector.x + vector.y * vector.y + vector.z * vector.z)
    if length <= GEOMETRY_TOLERANCE:
        raise ValueError("The selected axis has no usable direction.")
    return vector.x / length, vector.y / length, vector.z / length


def _radial_basis(
    sketch: adsk.fusion.Sketch,
    axis: tuple[float, float, float],
) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
    """Create u/v unit vectors perpendicular to axis; u defines angle zero."""
    ax, ay, az = axis

    # Prefer sketch +X so the angular convention is visible and repeatable.
    candidates = (sketch.xDirection, sketch.yDirection)
    u = None
    for candidate in candidates:
        dot = candidate.x * ax + candidate.y * ay + candidate.z * az
        px = candidate.x - dot * ax
        py = candidate.y - dot * ay
        pz = candidate.z - dot * az
        length = math.sqrt(px * px + py * py + pz * pz)
        if length > GEOMETRY_TOLERANCE:
            u = (px / length, py / length, pz / length)
            break

    if u is None:
        # This is only a fallback for malformed sketch coordinate systems.
        fallback = (1.0, 0.0, 0.0) if abs(ax) < 0.9 else (0.0, 1.0, 0.0)
        dot = fallback[0] * ax + fallback[1] * ay + fallback[2] * az
        px = fallback[0] - dot * ax
        py = fallback[1] - dot * ay
        pz = fallback[2] - dot * az
        length = math.sqrt(px * px + py * py + pz * pz)
        u = (px / length, py / length, pz / length)

    ux, uy, uz = u
    # axis cross u makes positive angles follow the right-hand rule about +axis.
    v = (ay * uz - az * uy, az * ux - ax * uz, ax * uy - ay * ux)
    return u, v


def _point_geometry(entity: adsk.core.Base) -> adsk.core.Point3D:
    sketch_point = adsk.fusion.SketchPoint.cast(entity)
    if sketch_point:
        return sketch_point.worldGeometry
    vertex = adsk.fusion.BRepVertex.cast(entity)
    if vertex:
        return vertex.geometry
    construction_point = adsk.fusion.ConstructionPoint.cast(entity)
    if construction_point:
        return construction_point.geometry
    raise ValueError("Select a sketch point, model vertex, or construction point.")


def _point_entity(inputs: adsk.core.CommandInputs, input_id: str) -> adsk.core.Base:
    selection = adsk.core.SelectionCommandInput.cast(inputs.itemById(input_id))
    if selection.selectionCount != 1:
        label = "axial start point" if input_id == HEIGHT_POINT_ID else "start point" if input_id == START_POINT_ID else "end point"
        raise ValueError(f"Select an {label}." if input_id == HEIGHT_POINT_ID else f"Select a {label}.")
    entity = selection.selection(0).entity
    _point_geometry(entity)
    return entity


def _point_height(axis_entity, point_entity):
    origin, direction = _axis_line(axis_entity)
    axis = _normalized_components(direction)
    point = _point_geometry(point_entity)
    return sum((coordinate - base) * component for coordinate, base, component in zip(
        (point.x, point.y, point.z), (origin.x, origin.y, origin.z), axis))


def _point_coordinates(sketch, axis_entity, point_entity):
    origin, direction = _axis_line(axis_entity)
    axis = _normalized_components(direction)
    u, v = _radial_basis(sketch, axis)
    point = _point_geometry(point_entity)
    delta = (point.x - origin.x, point.y - origin.y, point.z - origin.z)
    height = sum(a * b for a, b in zip(delta, axis))
    x = sum(a * b for a, b in zip(delta, u))
    y = sum(a * b for a, b in zip(delta, v))
    radius = math.hypot(x, y)
    if radius <= GEOMETRY_TOLERANCE:
        raise ValueError("The selected point must be away from the axis.")
    return height, radius, math.atan2(y, x)


def _point_rotation_values(sketch, axis, start, rotation, distance, power=None, *, relative_origin=True):
    height, radius, angle = _point_coordinates(sketch, axis, start)
    if power is not None:
        exponent, origin, span = power
        # The shared sampler uses sketch angles. Convert only the point-mode offset.
        if relative_origin:
            origin += angle
        if not math.isfinite(exponent) or exponent <= 0:
            raise ValueError("Height exponent must be greater than zero.")
        if not math.isfinite(origin) or not math.isfinite(span) or abs(span) <= GEOMETRY_TOLERANCE:
            raise ValueError("Quadratic total rotation must be nonzero.")
        if abs(rotation) <= GEOMETRY_TOLERANCE:
            raise ValueError("Total rotation must be nonzero for a power curve.")
        progress = (angle - origin) / span
        if min(progress, (angle + rotation - origin) / span) < 0 and not exponent.is_integer():
            raise ValueError("Angles before the quadratic origin require an integer exponent.")
        # Translate the full ramp so its value at the start angle lands on the point.
        start_factor = progress ** exponent
        base = height - distance * start_factor
        top = base + distance
        actual_start = base + (top - base) * start_factor
        if not math.isfinite(actual_start) or abs(actual_start - height) > GEOMETRY_TOLERANCE:
            raise ValueError("The quadratic offset is too large to preserve the start point.")
        return angle, angle + rotation, base, top, 2 * radius, exponent, origin, span
    return angle, angle + rotation, height, height + distance, 2 * radius, 1.0, None, None


def _point_values(sketch, axis_entity, start_entity, end_entity):
    start_height, start_radius, start_angle = _point_coordinates(sketch, axis_entity, start_entity)
    end_height, end_radius, end_angle = _point_coordinates(sketch, axis_entity, end_entity)
    sweep = (end_angle - start_angle) % (2 * math.pi)
    if sweep == 0:
        sweep = 2 * math.pi
    if (abs(end_height - start_height) <= GEOMETRY_TOLERANCE
            and abs(end_radius - start_radius) <= GEOMETRY_TOLERANCE
            and abs(sweep - 2 * math.pi) <= GEOMETRY_TOLERANCE):
        raise ValueError("The helix start and end cannot be the same point.")
    return (start_angle, start_angle + sweep, start_height, end_height,
            2 * start_radius, 1.0, None, None)


def _point_radius(axis_entity, point_entity):
    origin, direction = _axis_line(axis_entity)
    axis = _normalized_components(direction)
    point = _point_geometry(point_entity)
    delta = (point.x - origin.x, point.y - origin.y, point.z - origin.z)
    height = sum(a * b for a, b in zip(delta, axis))
    return math.sqrt(sum((d - height * a) ** 2 for d, a in zip(delta, axis)))


def _point_signature(axis_entity, start_entity, end_entity=None):
    origin, direction = _axis_line(axis_entity)
    start = _point_geometry(start_entity)
    signature = [origin.x, origin.y, origin.z, direction.x, direction.y, direction.z,
                 start.x, start.y, start.z]
    if end_entity:
        end = _point_geometry(end_entity)
        signature.extend((end.x, end.y, end.z))
    return signature


def _point_by_token(token):
    for entity in _find_by_token(token):
        try:
            _point_geometry(entity)
            return entity
        except ValueError:
            continue
    return None


def _helix_points(
    sketch: adsk.fusion.Sketch,
    axis_origin: adsk.core.Point3D,
    axis_direction: adsk.core.Vector3D,
    radius: float,
    start_angle: float,
    end_angle: float,
    start_height: float,
    end_height: float,
    exponent: float = 1.0,
    power_origin: float | None = None,
    power_rotation: float | None = None,
    end_radius: float | None = None,
) -> adsk.core.ObjectCollection:
    axis = _normalized_components(axis_direction)
    u, v = _radial_basis(sketch, axis)
    angle_span = end_angle - start_angle
    turns = abs(angle_span) / (2.0 * math.pi)
    segment_count = max(3, int(math.ceil(turns * POINTS_PER_TURN)))
    point_count = segment_count + 1
    if point_count > MAX_FIT_POINTS:
        raise ValueError(
            f"This helix needs {point_count:,} fit points. Reduce the rotation to "
            f"about {MAX_FIT_POINTS // POINTS_PER_TURN} turns or fewer."
        )

    ax, ay, az = axis
    ux, uy, uz = u
    vx, vy, vz = v
    points = adsk.core.ObjectCollection.create()

    for index in range(point_count):
        fraction = index / segment_count
        angle = start_angle + angle_span * fraction
        progress = fraction if power_origin is None else (angle - power_origin) / power_rotation
        if progress < 0 and not exponent.is_integer():
            raise ValueError("Angles before the quadratic origin require an integer exponent.")
        height = start_height + (end_height - start_height) * progress ** exponent
        current_radius = radius if end_radius is None else radius + (end_radius - radius) * fraction
        cosine = math.cos(angle)
        sine = math.sin(angle)
        model_point = adsk.core.Point3D.create(
            axis_origin.x + ax * height + current_radius * (ux * cosine + vx * sine),
            axis_origin.y + ay * height + current_radius * (uy * cosine + vy * sine),
            axis_origin.z + az * height + current_radius * (uz * cosine + vz * sine),
        )
        points.add(sketch.modelToSketchSpace(model_point))

    return points


def _value(inputs: adsk.core.CommandInputs, input_id: str) -> float:
    return adsk.core.ValueCommandInput.cast(inputs.itemById(input_id)).value


def _expression(inputs: adsk.core.CommandInputs, input_id: str) -> str:
    return adsk.core.ValueCommandInput.cast(inputs.itemById(input_id)).expression


def _resolved_values(inputs: adsk.core.CommandInputs, sketch=None) -> tuple[float, float, float, float, float, float, float | None, float | None]:
    angle_mode = adsk.core.DropDownCommandInput.cast(inputs.itemById(ANGLE_MODE_ID))
    if _selected_item(angle_mode) in (ANGLE_POINTS_ITEM, ANGLE_POINT_ROTATION_ITEM):
        sketch = sketch or _active_sketch()
        if not sketch:
            raise ValueError("An active sketch is required.")
        axis = _axis_entity(inputs)
        start = _point_entity(inputs, START_POINT_ID)
        if _selected_item(angle_mode) == ANGLE_POINT_ROTATION_ITEM:
            power = tuple(_value(inputs, i) for i in POINT_POWER_IDS) if _point_power_selected(inputs) else None
            return _point_rotation_values(sketch, axis, start, _value(inputs, ROTATION_ID),
                                          _value(inputs, AXIAL_DISTANCE_ID), power)
        return _point_values(sketch, axis, start, _point_entity(inputs, END_POINT_ID))
    start_angle = _value(inputs, START_ANGLE_ID)
    if _selected_item(angle_mode) == ANGLE_END_ITEM:
        end_angle = _value(inputs, END_ANGLE_ID)
    else:
        end_angle = start_angle + _value(inputs, ROTATION_ID)

    height_mode = adsk.core.DropDownCommandInput.cast(inputs.itemById(HEIGHT_MODE_ID))
    start_height = (_point_height(_axis_entity(inputs), _point_entity(inputs, HEIGHT_POINT_ID))
                    if _selected_item(height_mode) == HEIGHT_POINT_ITEM else _value(inputs, START_HEIGHT_ID))
    if _selected_item(height_mode) == HEIGHT_END_ITEM:
        end_height = _value(inputs, END_HEIGHT_ID)
    else:
        end_height = start_height + _value(inputs, AXIAL_DISTANCE_ID)

    diameter = _value(inputs, DIAMETER_ID)
    exponent = _value(inputs, HEIGHT_EXPONENT_ID) if _selected_item(height_mode) == HEIGHT_POWER_ITEM else 1.0
    power_origin = _value(inputs, POWER_ORIGIN_ID) if _selected_item(height_mode) == HEIGHT_POWER_ITEM else None
    power_rotation = (
        (_value(inputs, POWER_END_ID) - power_origin)
        if _selected_item(angle_mode) == ANGLE_END_ITEM else _value(inputs, POWER_ROTATION_ID)
    ) if power_origin is not None else None
    return start_angle, end_angle, start_height, end_height, diameter, exponent, power_origin, power_rotation


def _axis_entity(inputs: adsk.core.CommandInputs) -> adsk.core.Base:
    axis_input = adsk.core.SelectionCommandInput.cast(inputs.itemById(AXIS_ID))
    if axis_input.selectionCount != 1:
        raise ValueError("Select one axis.")
    entity = axis_input.selection(0).entity
    _axis_line(entity)
    return entity


def _metadata_from_inputs(inputs: adsk.core.CommandInputs) -> dict[str, object]:
    axis = _axis_entity(inputs)
    axis_token = getattr(axis, "entityToken", "")
    if not axis_token:
        raise ValueError("Fusion could not create a persistent reference to the selected axis.")

    angle_mode = adsk.core.DropDownCommandInput.cast(inputs.itemById(ANGLE_MODE_ID))
    height_mode = adsk.core.DropDownCommandInput.cast(inputs.itemById(HEIGHT_MODE_ID))
    value_ids = (
        START_ANGLE_ID,
        END_ANGLE_ID,
        ROTATION_ID,
        START_HEIGHT_ID,
        END_HEIGHT_ID,
        AXIAL_DISTANCE_ID,
        HEIGHT_EXPONENT_ID,
        POWER_ORIGIN_ID,
        POWER_ROTATION_ID,
        POWER_END_ID,
        DIAMETER_ID,
    )
    data = {
        "schema": METADATA_SCHEMA,
        "axisToken": axis_token,
        "angleMode": (
            "end" if _selected_item(angle_mode) == ANGLE_END_ITEM else
            "points" if _selected_item(angle_mode) == ANGLE_POINTS_ITEM else
            "pointRotation" if _selected_item(angle_mode) == ANGLE_POINT_ROTATION_ITEM else "rotation"
        ),
        "heightMode": (
            "end" if _selected_item(height_mode) == HEIGHT_END_ITEM else
            "power" if _selected_item(height_mode) == HEIGHT_POWER_ITEM else
            "point" if _selected_item(height_mode) == HEIGHT_POINT_ITEM else "distance"
        ),
        "expressions": {input_id: _expression(inputs, input_id) for input_id in value_ids},
        "values": {input_id: _value(inputs, input_id) for input_id in value_ids},
    }
    if data["angleMode"] == "pointRotation":
        # Older files can carry any inactive heightMode, including "power".
        data["heightMode"] = "pointPower" if _point_power_selected(inputs) else "distance"
        if data["heightMode"] == "pointPower":
            data["expressions"][POINT_ORIGIN_ID] = _expression(inputs, POINT_ORIGIN_ID)
            data["values"][POINT_ORIGIN_ID] = _value(inputs, POINT_ORIGIN_ID)
    if data["angleMode"] in ("points", "pointRotation"):
        start = _point_entity(inputs, START_POINT_ID)
        start_token = getattr(start, "entityToken", "")
        end = _point_entity(inputs, END_POINT_ID) if data["angleMode"] == "points" else None
        end_token = getattr(end, "entityToken", "") if end else ""
        if not start_token or (end and not end_token):
            raise ValueError("Fusion could not save a reference to the selected points.")
        data.update(startPointToken=start_token, pointSignature=_point_signature(axis, start, end))
        if end:
            data["endPointToken"] = end_token
    if data["heightMode"] == "point" and data["angleMode"] not in ("points", "pointRotation"):
        point = _point_entity(inputs, HEIGHT_POINT_ID)
        token = getattr(point, "entityToken", "")
        if not token:
            raise ValueError("Fusion could not save a reference to the axial start point.")
        data["heightPointToken"] = token
        data["heightPointSignature"] = _point_signature(axis, point)
    return data


def _helix_nurbs(
    sketch: adsk.fusion.Sketch,
    fit_points: adsk.core.ObjectCollection,
) -> adsk.core.NurbsCurve3D:
    """Interpolate the points, copy the resulting NURBS, then remove fit points."""
    fitted = sketch.sketchCurves.sketchFittedSplines.add(fit_points)
    if not fitted:
        raise RuntimeError("Fusion could not interpolate the helix points.")
    try:
        nurbs = fitted.geometry.copy()
        if not nurbs:
            raise RuntimeError("Fusion could not extract the helix curve geometry.")
        return nurbs
    finally:
        if not fitted.deleteMe():
            raise RuntimeError("Fusion could not remove the temporary interpolation spline.")



def _interpolated_nurbs(fit_points: adsk.core.ObjectCollection) -> adsk.core.NurbsCurve3D:
    """Interpolate the sampled points without adding temporary sketch geometry.

    A natural cubic interpolant is expressed as connected cubic Bezier pieces.
    The pieces share first and second derivatives at their joins.
    """
    points = [fit_points.item(index) for index in range(fit_points.count)]
    count = len(points)
    if count < 2:
        raise ValueError("At least two points are required to create a helix.")
    coordinates = [(point.x, point.y, point.z) for point in points]
    # Solve the tridiagonal natural-cubic system independently in each dimension.
    second = [[0.0, 0.0, 0.0] for _ in points]
    upper = [0.0] * count
    rhs = [[0.0, 0.0, 0.0] for _ in points]
    for index in range(1, count - 1):
        denominator = 4.0 - upper[index - 1]
        upper[index] = 1.0 / denominator
        for dimension in range(3):
            difference = (coordinates[index + 1][dimension] - 2 * coordinates[index][dimension]
                          + coordinates[index - 1][dimension])
            rhs[index][dimension] = (6 * difference - rhs[index - 1][dimension]) / denominator
    for index in range(count - 2, 0, -1):
        for dimension in range(3):
            second[index][dimension] = rhs[index][dimension] - upper[index] * second[index + 1][dimension]

    controls = [points[0]]
    for index in range(count - 1):
        a, b = coordinates[index], coordinates[index + 1]
        left, right = second[index], second[index + 1]
        first = [a[d] + ((b[d] - a[d]) - (2 * left[d] + right[d]) / 6) / 3 for d in range(3)]
        last = [b[d] - ((b[d] - a[d]) + (left[d] + 2 * right[d]) / 6) / 3 for d in range(3)]
        controls.extend((adsk.core.Point3D.create(*first), adsk.core.Point3D.create(*last), points[index + 1]))
    knots = [0.0] * 4
    for index in range(1, count - 1):
        knots.extend([index / (count - 1)] * 3)
    knots.extend([1.0] * 4)
    curve = adsk.core.NurbsCurve3D.createNonRational(controls, 3, knots, False)
    if not curve:
        raise RuntimeError("Fusion could not create the interpolated helix curve.")
    return curve


def _curve_for_metadata(sketch, points, metadata):
    # Keep the previous interpolation path for existing numeric-only helices.
    if metadata.get("angleMode") in ("points", "pointRotation") or metadata.get("heightMode") == "point":
        return _interpolated_nurbs(points)
    return _helix_nurbs(sketch, points)


class _ReplacementError(RuntimeError):
    """The curve is valid but Fusion refused to update the sketch entity."""


def _replace_helix(spline, curve):
    """Keep the entity and its references, including on automatic refresh."""
    try:
        if spline.replaceGeometry(curve):
            return
        raise RuntimeError("Fusion refused the geometry replacement.")
    except Exception as exc:
        sketch = spline.parentSketch
        # Only defer in the sketch Fusion is already editing, where the
        # timeline is rolled back. Never change another caller's defer state.
        if ("VCS_SKETCH_SOLVING_FAILED" not in str(exc)
                or sketch != _active_sketch() or sketch.isComputeDeferred):
            raise _ReplacementError(f"Could not update the existing helix: {exc}") from exc

    try:
        sketch.isComputeDeferred = True
        try:
            if not spline.replaceGeometry(curve):
                raise RuntimeError("Fusion refused the geometry replacement.")
        finally:
            sketch.isComputeDeferred = False
        if sketch.healthState == adsk.fusion.FeatureHealthStates.ErrorFeatureHealthState:
            raise RuntimeError(sketch.errorOrWarningMessage or "Sketch solve failed.")
    except Exception as exc:
        raise _ReplacementError(f"Could not update the existing helix after retry: {exc}") from exc


class _EndpointMismatch(_ReplacementError):
    """Fusion reported success without moving the endpoints."""


def _matches_endpoints(spline, start, end=None):
    ok, actual_start, actual_end = spline.geometry.evaluator.getEndPoints()
    return ok and actual_start.isEqualTo(start) and (end is None or actual_end.isEqualTo(end))


def _verify_update(spline, target):
    ok, start, end = target.evaluator.getEndPoints()
    if not ok or not _matches_endpoints(spline, start, end):
        raise _EndpointMismatch("Fusion left the helix endpoints out of position.")


def _axial_extension(sketch, origin, direction, start_angle, end_angle, start_height, end_height, diameter):
    # Fusion uses cm. Extend 0.5 mm in the direction of travel.
    extended = end_height + math.copysign(0.05, end_height - start_height)
    return _interpolated_nurbs(_helix_points(
        sketch, origin, direction, diameter / 2, start_angle, end_angle, start_height, extended))


def _edit_helix_geometry(spline, target, axial_retry=None):
    try:
        _replace_helix(spline, target)
    except _ReplacementError as exc:
        if axial_retry is None or "VCS_SKETCH_SOLVING_FAILED" not in str(exc):
            raise
        # Move the constrained end axially first, then require the exact target.
        intermediate = axial_retry()
        if not spline.replaceGeometry(intermediate):
            raise _ReplacementError("Fusion refused the axial extension.")
        _verify_update(spline, intermediate)
        if not spline.replaceGeometry(target):
            raise _ReplacementError("Fusion refused the requested axial distance.")
    _verify_update(spline, target)


def _create_or_update_helix(
    inputs: adsk.core.CommandInputs,
    edit_token: str = "",
) -> adsk.fusion.SketchFixedSpline:
    """Create a new managed helix or update one in the command transaction."""
    existing = _fixed_spline_by_token(edit_token) if edit_token else None
    sketch = existing.parentSketch if existing else _active_sketch()
    if not sketch:
        raise RuntimeError("A sketch must be active to create a helix.")
    if edit_token and not existing:
        raise RuntimeError("The helix being edited is no longer available.")

    axis = _axis_entity(inputs)
    axis_origin, axis_direction = _axis_line(axis)
    start_angle, end_angle, start_height, end_height, diameter, exponent, power_origin, power_rotation = _resolved_values(inputs, sketch)
    # Capture references before creating or replacing sketch geometry.
    metadata = _metadata_from_inputs(inputs)
    if diameter <= GEOMETRY_TOLERANCE:
        raise ValueError("Diameter must be greater than zero.")
    if not math.isfinite(exponent) or exponent <= 0:
        raise ValueError("Height exponent must be greater than zero.")
    if power_origin is not None and (
        not math.isfinite(power_origin) or not math.isfinite(power_rotation)
        or abs(power_rotation) <= GEOMETRY_TOLERANCE
    ):
        raise ValueError("Quadratic total rotation must be nonzero.")
    if (
        abs(end_angle - start_angle) <= GEOMETRY_TOLERANCE
        and abs(end_height - start_height) <= GEOMETRY_TOLERANCE
    ):
        raise ValueError("The helix start and end cannot be the same point.")

    points = _helix_points(
        sketch,
        axis_origin,
        axis_direction,
        diameter / 2.0,
        start_angle,
        end_angle,
        start_height,
        end_height,
        exponent,
        power_origin,
        power_rotation,
        end_radius=_point_radius(axis, _point_entity(inputs, END_POINT_ID))
        if _selected_item(adsk.core.DropDownCommandInput.cast(inputs.itemById(ANGLE_MODE_ID))) == ANGLE_POINTS_ITEM else None,
    )
    try:
        nurbs = _curve_for_metadata(sketch, points, metadata)
    except Exception as exc:
        raise RuntimeError(f"Could not generate the helix curve: {exc}") from exc

    if existing:
        def axial_retry():
            return _axial_extension(sketch, axis_origin, axis_direction, start_angle,
                                    end_angle, start_height, end_height, diameter)

        design = _active_design()
        updates = [_Update(existing, nurbs, metadata,
                           axial_retry if metadata["angleMode"] == "pointRotation" and power_origin is None else None)]
        for peer in sketch.sketchCurves.sketchFixedSplines:
            if peer == existing:
                continue
            data = _load_metadata(peer)
            if data:
                update = _prepare_refresh(peer, data, design)
                if update:
                    updates.append(update)
        _apply_updates(design, updates)
        return existing
    else:
        try:
            spline = sketch.sketchCurves.sketchFixedSplines.addByNurbsCurve(nurbs)
        except Exception as exc:
            raise RuntimeError(f"Could not add the helix to the sketch: {exc}") from exc
        if not spline:
            raise RuntimeError("Fusion did not create the fixed helix spline.")

    encoded = json.dumps(metadata, separators=(",", ":"), sort_keys=True)
    if not spline.attributes.add(ATTRIBUTE_GROUP, ATTRIBUTE_NAME, encoded):
        raise RuntimeError("Fusion could not save the helix parameters.")
    return spline


class _Update(NamedTuple):
    spline: adsk.fusion.SketchFixedSpline
    target: adsk.core.NurbsCurve3D
    metadata: dict
    retry: Callable | None = None


def _solve_group(sketch, updates, extend=False):
    curves = [(u.spline, u.retry() if extend and u.retry else u.target) for u in updates]
    sketch.isComputeDeferred = True
    try:
        for spline, curve in curves:
            if not spline.replaceGeometry(curve):
                raise _ReplacementError("Fusion refused a grouped helix update.")
    finally:
        sketch.isComputeDeferred = False
    if sketch.healthState == adsk.fusion.FeatureHealthStates.ErrorFeatureHealthState:
        raise _ReplacementError(sketch.errorOrWarningMessage or "Sketch solve failed.")
    for spline, curve in curves:
        _verify_update(spline, curve)


def _apply_updates(design, updates, *, positioned=False):
    """All targets in this sketch are prepared before any spline is replaced."""
    if not updates:
        return
    first = updates[0]
    sketch = first.spline.parentSketch
    if any(u.spline.parentSketch != sketch for u in updates):
        raise _ReplacementError("A helix resolved to a different sketch during refresh.")
    if len(updates) == 1:
        _edit_helix_geometry(first.spline, first.target, first.retry)
    else:
        if sketch.isComputeDeferred:
            raise _ReplacementError("The sketch is already deferring computation.")
        # With downstream features Fusion requires the timeline immediately
        # after the sketch while deferred edits are made.
        marker = None
        if not positioned and sketch != _active_sketch() and sketch.timelineObject:
            timeline = design.timeline
            marker = timeline.markerPosition
            if not sketch.timelineObject.rollTo(False):
                raise _ReplacementError("Could not position the timeline for grouped editing.")
        try:
            try:
                _solve_group(sketch, updates)
            except Exception as exc:
                if "VCS_SKETCH_SOLVING_FAILED" not in str(exc) or not any(u.retry for u in updates):
                    raise
                _solve_group(sketch, updates, extend=True)
                _solve_group(sketch, updates)
        finally:
            if marker is not None:
                timeline.markerPosition = marker
        if marker is not None:
            for update in updates:
                _verify_update(update.spline, update.target)
    for update in updates:
        encoded = json.dumps(update.metadata, separators=(",", ":"), sort_keys=True)
        if not update.spline.attributes.add(ATTRIBUTE_GROUP, ATTRIBUTE_NAME, encoded):
            raise RuntimeError("Fusion could not save the refreshed helix parameters.")


class _InvalidExpression(ValueError):
    pass


def _evaluate(units, expressions, key, unit):
    expression = expressions.get(key)
    if isinstance(expression, str) and units.isValidExpression(expression, unit):
        value = units.evaluateExpression(expression, unit)
        if math.isfinite(value):
            return value
    raise _InvalidExpression(f"Cannot resolve {key} = {expression!r}. Check the referenced parameters.")


def _matches_fit_points(spline, points):
    """Check the original interpolation sites without creating temporary sketch entities."""
    if not _matches_endpoints(spline, points.item(0), points.item(points.count - 1)):
        return False
    interior = [points.item(i) for i in range(1, points.count - 1)]
    evaluator = spline.geometry.evaluator
    ok, parameters = evaluator.getParametersAtPoints(interior)
    if not ok or len(parameters) != len(interior):
        raise _ReplacementError("Could not locate helix fit points on the spline.")
    ok, actual = evaluator.getPointsAtParameters(parameters)
    if not ok or len(actual) != len(interior):
        raise _ReplacementError("Could not evaluate the helix spline.")
    return all(p.isEqualTo(q) for p, q in zip(interior, actual))


def _prepare_refresh(spline, metadata, design, pending_edits=None):
    """The idle check collects tokens only. Build curves inside the command."""
    metadata = dict(metadata)
    if metadata.get("angleMode") in ("points", "pointRotation"):
        axis = _axis_by_token(metadata.get("axisToken", ""))
        start = _point_by_token(metadata.get("startPointToken", ""))
        point_rotation = metadata.get("angleMode") == "pointRotation"
        end = None if point_rotation else _point_by_token(metadata.get("endPointToken", ""))
        if not axis or not start or (not point_rotation and not end):
            return
        signature = _point_signature(axis, start, end)
        expressions = metadata.get("expressions", {})
        old_values = metadata.get("values", {})
        values = dict(old_values) if isinstance(old_values, dict) else {}
        point_power = point_rotation and metadata.get("heightMode") == "pointPower"
        # Earlier pointPower curves stored an absolute sketch angle.
        origin_id = POWER_ORIGIN_ID
        active_units = {}
        if point_rotation:
            if not isinstance(expressions, dict):
                return
            active_units = {ROTATION_ID: "deg", AXIAL_DISTANCE_ID: design.unitsManager.defaultLengthUnits}
            if point_power:
                if POINT_ORIGIN_ID in expressions or POINT_ORIGIN_ID in values:
                    origin_id = POINT_ORIGIN_ID
                active_units.update({HEIGHT_EXPONENT_ID: "", origin_id: "deg", POWER_ROTATION_ID: "deg"})
            for input_id, unit in active_units.items():
                values[input_id] = _evaluate(design.unitsManager, expressions, input_id, unit)
        unchanged = signature == metadata.get("pointSignature") and all(
            isinstance(old_values.get(i), (int, float)) and math.isclose(values[i], old_values[i], rel_tol=1e-10, abs_tol=1e-10)
            for i in active_units
        )
        power = (values[HEIGHT_EXPONENT_ID], values[origin_id], values[POWER_ROTATION_ID]) if point_power else None
        resolved = (_point_rotation_values(spline.parentSketch, axis, start, values[ROTATION_ID],
                                           values[AXIAL_DISTANCE_ID], power, relative_origin=origin_id == POINT_ORIGIN_ID)
                    if point_rotation else _point_values(spline.parentSketch, axis, start, end))
        if abs(resolved[1] - resolved[0]) <= GEOMETRY_TOLERANCE and abs(resolved[3] - resolved[2]) <= GEOMETRY_TOLERANCE:
            raise ValueError("The helix start and end cannot be the same point.")
        origin, direction = _axis_line(axis)
        points = _helix_points(spline.parentSketch, origin, direction, resolved[4] / 2,
                               *resolved[:4], *resolved[5:],
                               end_radius=None if point_rotation else _point_radius(axis, end))
        if unchanged and _matches_endpoints(spline, points.item(0), points.item(points.count - 1)):
            return
        if pending_edits is not None:
            pending_edits.append(spline.entityToken)
            return
        target = _curve_for_metadata(spline.parentSketch, points, metadata)
        metadata["pointSignature"] = signature
        if point_rotation:
            metadata["values"] = values
            if point_power:
                # The linear extension retry would temporarily flatten the power curve.
                return _Update(spline, target, metadata)
            def axial_retry():
                return _axial_extension(spline.parentSketch, origin, direction, *resolved[:5])
            return _Update(spline, target, metadata, axial_retry)
        return _Update(spline, target, metadata)
    expressions = metadata.get("expressions", {})
    old_values = metadata.get("values", {})
    if not isinstance(expressions, dict) or not isinstance(old_values, dict):
        return
    angle_mode = metadata.get("angleMode")
    height_mode = metadata.get("heightMode")
    active_ids = [START_ANGLE_ID, END_ANGLE_ID if angle_mode == "end" else ROTATION_ID,
                  END_HEIGHT_ID if height_mode == "end" else AXIAL_DISTANCE_ID, DIAMETER_ID]
    if height_mode != "point":
        active_ids.append(START_HEIGHT_ID)
    height_axis = None
    height_point = None
    height_signature = None
    if height_mode == "point":
        height_axis = _axis_by_token(metadata.get("axisToken", ""))
        height_point = _point_by_token(metadata.get("heightPointToken", ""))
        if not height_axis or not height_point:
            return
        height_signature = _point_signature(height_axis, height_point)
    if height_mode == "power":
        active_ids.append(HEIGHT_EXPONENT_ID)
        if POWER_ORIGIN_ID in expressions:
            if angle_mode == "end" and POWER_END_ID in expressions:
                active_ids.extend((POWER_ORIGIN_ID, POWER_END_ID))
            elif POWER_ROTATION_ID in expressions:
                active_ids.extend((POWER_ORIGIN_ID, POWER_ROTATION_ID))
    units = design.unitsManager
    values = dict(old_values)
    for input_id in active_ids:
        unit = "deg" if input_id in (START_ANGLE_ID, END_ANGLE_ID, ROTATION_ID, POWER_ORIGIN_ID, POWER_ROTATION_ID, POWER_END_ID) else "" if input_id == HEIGHT_EXPONENT_ID else units.defaultLengthUnits
        values[input_id] = _evaluate(units, expressions, input_id, unit)
    unchanged = (height_mode != "point" or height_signature == metadata.get("heightPointSignature")) and all(
           isinstance(old_values.get(input_id), (int, float)) and
           math.isclose(values[input_id], old_values[input_id], rel_tol=1e-10, abs_tol=1e-10)
           for input_id in active_ids)
    start_angle = values[START_ANGLE_ID]
    end_angle = values[END_ANGLE_ID] if angle_mode == "end" else start_angle + values[ROTATION_ID]
    start_height = _point_height(height_axis, height_point) if height_mode == "point" else values[START_HEIGHT_ID]
    end_height = values[END_HEIGHT_ID] if height_mode == "end" else start_height + values[AXIAL_DISTANCE_ID]
    diameter = values[DIAMETER_ID]
    exponent = values[HEIGHT_EXPONENT_ID] if height_mode == "power" else 1.0
    power_origin = values.get(POWER_ORIGIN_ID) if POWER_ORIGIN_ID in active_ids else None
    power_rotation = (
        values[POWER_END_ID] - power_origin if POWER_END_ID in active_ids
        else values.get(POWER_ROTATION_ID) if POWER_ROTATION_ID in active_ids else None
    )
    if not all(math.isfinite(value) for value in (start_angle, end_angle, start_height, end_height, diameter, exponent)):
        return
    if diameter <= GEOMETRY_TOLERANCE or exponent <= 0:
        return
    if power_origin is not None and (
        not math.isfinite(power_origin) or not math.isfinite(power_rotation)
        or abs(power_rotation) <= GEOMETRY_TOLERANCE
    ):
        return
    if abs(end_angle - start_angle) <= GEOMETRY_TOLERANCE and abs(end_height - start_height) <= GEOMETRY_TOLERANCE:
        return
    axis_token = metadata.get("axisToken")
    axis = _axis_by_token(axis_token) if isinstance(axis_token, str) else None
    if not axis:
        return
    origin, direction = _axis_line(axis)
    points = _helix_points(spline.parentSketch, origin, direction, diameter / 2,
                           start_angle, end_angle, start_height, end_height, exponent,
                           power_origin, power_rotation)
    if unchanged and _matches_fit_points(spline, points):
        return
    if pending_edits is not None:
        pending_edits.append(spline.entityToken)
        return
    nurbs = _curve_for_metadata(spline.parentSketch, points, metadata)
    metadata["values"] = values
    if height_mode == "point":
        metadata["heightPointSignature"] = height_signature
    return _Update(spline, nurbs, metadata)


def _initial_value(
    metadata: dict[str, object] | None,
    input_id: str,
    unit_type: str,
    default_expression: str,
) -> adsk.core.ValueInput:
    if metadata:
        expressions = metadata.get("expressions", {})
        expression = expressions.get(input_id) if isinstance(expressions, dict) else None
        design = _active_design()
        if (
            isinstance(expression, str)
            and design
            and design.unitsManager.isValidExpression(expression, unit_type)
        ):
            return adsk.core.ValueInput.createByString(expression)
        if expression:
            raise _InvalidExpression(
                f"Cannot resolve {input_id} = {expression!r}. Restore the referenced "
                "parameter before editing. The saved expression has been preserved.")

        values = metadata.get("values", {})
        value = values.get(input_id) if isinstance(values, dict) else None
        if isinstance(value, (int, float)):
            return adsk.core.ValueInput.createByReal(float(value))

    return adsk.core.ValueInput.createByString(default_expression)


def _power_angle_value(metadata: dict[str, object] | None, end: bool) -> adsk.core.ValueInput:
    """Map local and rotation-based power curves to origin/end inputs."""
    if not metadata:
        return adsk.core.ValueInput.createByString("360 deg" if end else "0 deg")
    expressions = metadata.get("expressions", {})
    values = metadata.get("values", {})
    if not isinstance(expressions, dict):
        expressions = {}
    if not isinstance(values, dict):
        values = {}
    if not end:
        if POWER_ORIGIN_ID in expressions:
            return _initial_value(metadata, POWER_ORIGIN_ID, "deg", "0 deg")
        return _initial_value(metadata, START_ANGLE_ID, "deg", "0 deg")
    if POWER_END_ID in expressions:
        return _initial_value(metadata, POWER_END_ID, "deg", "360 deg")
    if POWER_ROTATION_ID not in expressions and metadata.get("angleMode") == "end":
        return _initial_value(metadata, END_ANGLE_ID, "deg", "360 deg")
    origin_id = POWER_ORIGIN_ID if POWER_ORIGIN_ID in expressions else START_ANGLE_ID
    rotation_id = POWER_ROTATION_ID if POWER_ROTATION_ID in expressions else ROTATION_ID
    origin = expressions.get(origin_id)
    rotation = expressions.get(rotation_id)
    design = _active_design()
    if isinstance(origin, str) and isinstance(rotation, str) and design:
        expression = f"({origin}) + ({rotation})"
        if design.unitsManager.isValidExpression(expression, "deg"):
            return adsk.core.ValueInput.createByString(expression)
    return adsk.core.ValueInput.createByReal(
        float(values.get(origin_id, 0)) + float(values.get(rotation_id, 2 * math.pi))
    )


def _power_rotation_value(metadata: dict[str, object] | None) -> adsk.core.ValueInput:
    if not metadata:
        return adsk.core.ValueInput.createByString("360 deg")
    expressions = metadata.get("expressions", {})
    values = metadata.get("values", {})
    if not isinstance(expressions, dict):
        expressions = {}
    if not isinstance(values, dict):
        values = {}
    if POWER_ROTATION_ID in expressions:
        return _initial_value(metadata, POWER_ROTATION_ID, "deg", "360 deg")
    if metadata.get("angleMode") != "end" and POWER_END_ID not in expressions:
        return _initial_value(metadata, ROTATION_ID, "deg", "360 deg")
    origin_id = POWER_ORIGIN_ID if POWER_ORIGIN_ID in expressions else START_ANGLE_ID
    end_id = POWER_END_ID if POWER_END_ID in expressions else END_ANGLE_ID
    origin = expressions.get(origin_id)
    end = expressions.get(end_id)
    design = _active_design()
    if isinstance(origin, str) and isinstance(end, str) and design:
        expression = f"({end}) - ({origin})"
        if design.unitsManager.isValidExpression(expression, "deg"):
            return adsk.core.ValueInput.createByString(expression)
    return adsk.core.ValueInput.createByReal(
        float(values.get(end_id, 2 * math.pi)) - float(values.get(origin_id, 0))
    )


def _point_origin_value(metadata, edit_token):
    if (not metadata or metadata.get("heightMode") != "pointPower"
            or POINT_ORIGIN_ID in metadata.get("expressions", {}) or POINT_ORIGIN_ID in metadata.get("values", {})):
        return _initial_value(metadata, POINT_ORIGIN_ID, "deg", "0 deg")

    # Convert an absolute origin only in the edit dialog. Keep parameter references.
    spline = _fixed_spline_by_token(edit_token)
    axis = _axis_by_token(metadata.get("axisToken", ""))
    start = _point_by_token(metadata.get("startPointToken", ""))
    if not spline or not axis or not start:
        raise _InvalidExpression("Restore the original axis and start point to convert the quadratic origin.")
    angle = _point_coordinates(spline.parentSketch, axis, start)[2]
    expression = metadata["expressions"][POWER_ORIGIN_ID]
    return adsk.core.ValueInput.createByString(f"({expression}) - ({math.degrees(angle):.17f} deg)")


def _configure_command(
    command: adsk.core.Command,
    metadata: dict[str, object] | None = None,
    edit_token: str = "",
) -> None:
    design = _active_design()
    if not design:
        raise RuntimeError("No Fusion design is active.")
    if not edit_token and not _active_sketch():
        raise RuntimeError("Create Helix is available only while editing a sketch.")

    length_units = design.unitsManager.defaultLengthUnits
    command.isExecutedWhenPreEmpted = False
    command.setDialogInitialSize(430, 520)
    inputs = command.commandInputs

    axis_input = inputs.addSelectionInput(
        AXIS_ID,
        "Axis",
        "Select a construction axis, straight sketch line, or straight edge",
    )
    axis_input.addSelectionFilter("ConstructionLines")
    axis_input.addSelectionFilter("SketchLines")
    axis_input.addSelectionFilter("LinearEdges")
    axis_input.setSelectionLimits(1, 1)
    axis_input.tooltip = (
        "Heights are measured from the axis origin in its positive direction. "
        "For a finite line or edge, its start point is the origin."
    )

    angle_end_mode = bool(metadata and metadata.get("angleMode") == "end")
    angle_points_mode = bool(metadata and metadata.get("angleMode") == "points")
    angle_point_rotation_mode = bool(metadata and metadata.get("angleMode") == "pointRotation")
    angle_mode = inputs.addDropDownCommandInput(
        ANGLE_MODE_ID,
        "Angle definition",
        adsk.core.DropDownStyles.TextListDropDownStyle,
    )
    angle_mode.listItems.add(ANGLE_END_ITEM, angle_end_mode)
    angle_mode.listItems.add(ANGLE_ROTATION_ITEM, not angle_end_mode and not angle_points_mode and not angle_point_rotation_mode)
    angle_mode.listItems.add(ANGLE_POINTS_ITEM, angle_points_mode)
    angle_mode.listItems.add(ANGLE_POINT_ROTATION_ITEM, angle_point_rotation_mode)

    for point_id, label in ((START_POINT_ID, "Start point"), (END_POINT_ID, "End point")):
        point_input = inputs.addSelectionInput(point_id, label, "Select a point")
        for selection_filter in ("SketchPoints", "Vertices", "ConstructionPoints"):
            point_input.addSelectionFilter(selection_filter)
        point_input.setSelectionLimits(0, 1)
    inputs.addTextBoxCommandInput(POINT_ERROR_ID, "", "", 2, True)
    preview_error = inputs.addTextBoxCommandInput(PREVIEW_ERROR_ID, "Preview error (select to copy)", "", 4, False)
    preview_error.tooltip = "Select the error text and copy it with your usual keyboard shortcut."
    preview_error.isVisible = False
    start_angle = inputs.addValueInput(
        START_ANGLE_ID,
        "Start angle",
        "deg",
        _initial_value(metadata, START_ANGLE_ID, "deg", "0 deg"),
    )
    start_angle.tooltip = (
        "Zero is the sketch +X direction projected perpendicular to the axis. "
        "Positive angles follow the right-hand rule about the positive axis."
    )
    inputs.addValueInput(
        END_ANGLE_ID,
        "End angle",
        "deg",
        _initial_value(metadata, END_ANGLE_ID, "deg", "360 deg"),
    )
    inputs.addValueInput(
        ROTATION_ID,
        "Total rotation",
        "deg",
        _initial_value(metadata, ROTATION_ID, "deg", "360 deg"),
    )

    height_end_mode = bool(metadata and metadata.get("heightMode") == "end")
    height_point_mode = bool(metadata and metadata.get("heightMode") == "point")
    height_mode = inputs.addDropDownCommandInput(
        HEIGHT_MODE_ID,
        "Axial definition",
        adsk.core.DropDownStyles.TextListDropDownStyle,
    )
    height_mode.listItems.add(HEIGHT_END_ITEM, height_end_mode)
    height_mode.listItems.add(HEIGHT_DISTANCE_ITEM, not height_end_mode and not height_point_mode and not (metadata and metadata.get("heightMode") == "power"))
    height_mode.listItems.add(HEIGHT_POWER_ITEM, bool(metadata and metadata.get("heightMode") == "power"))
    height_mode.listItems.add(HEIGHT_POINT_ITEM, height_point_mode)

    point_power = bool(metadata and metadata.get("heightMode") == "pointPower")
    point_height_mode = inputs.addDropDownCommandInput(
        POINT_HEIGHT_MODE_ID, "Axial definition", adsk.core.DropDownStyles.TextListDropDownStyle)
    point_height_mode.listItems.add(POINT_DISTANCE_ITEM, not point_power)
    point_height_mode.listItems.add(POINT_POWER_ITEM, point_power)
    point_height_mode.tooltip = (
        "Power anchors the curve at the selected point. Total axial distance applies "
        "to the full quadratic rotation. Use a height exponent of 2 for a quadratic."
    )

    height_point = inputs.addSelectionInput(HEIGHT_POINT_ID, "Axial start point", "Select a point for the starting height")
    for selection_filter in ("SketchPoints", "Vertices", "ConstructionPoints"):
        height_point.addSelectionFilter(selection_filter)
    height_point.setSelectionLimits(0, 1)
    height_point.tooltip = "Only the point's position along the axis is used."


    inputs.addValueInput(
        START_HEIGHT_ID,
        "Base height / offset",
        length_units,
        _initial_value(metadata, START_HEIGHT_ID, length_units, "0"),
    )
    inputs.addValueInput(
        END_HEIGHT_ID,
        "End height",
        length_units,
        _initial_value(metadata, END_HEIGHT_ID, length_units, "10 mm"),
    )
    inputs.addValueInput(
        AXIAL_DISTANCE_ID,
        "Total axial distance",
        length_units,
        _initial_value(metadata, AXIAL_DISTANCE_ID, length_units, "10 mm"),
    )
    inputs.addValueInput(
        HEIGHT_EXPONENT_ID,
        "Height exponent",
        "",
        _initial_value(metadata, HEIGHT_EXPONENT_ID, "", "2"),
    )
    inputs.addValueInput(
        POWER_ORIGIN_ID,
        "Quadratic origin angle",
        "deg",
        _power_angle_value(metadata, False),
    )
    point_origin = inputs.addValueInput(
        POINT_ORIGIN_ID,
        "Quadratic origin angle",
        "deg",
        _point_origin_value(metadata, edit_token),
    )
    point_origin.tooltip = (
        "Measured from the selected start point. Zero starts the ramp at the point. "
        "For positive rotation, -90 deg starts the ramp 90 degrees before the point."
    )
    inputs.addValueInput(
        POWER_END_ID,
        "Quadratic end angle",
        "deg",
        _power_angle_value(metadata, True),
    )
    inputs.addValueInput(
        POWER_ROTATION_ID,
        "Quadratic total rotation",
        "deg",
        _power_rotation_value(metadata),
    )
    inputs.itemById(POWER_ORIGIN_ID).tooltip = (
        "Angle where the shared quadratic is at its base height. "
        "Use the same origin in adjoining helix sections."
    )
    inputs.itemById(POWER_END_ID).tooltip = (
        "Angle where the entire quadratic reaches its total axial distance. "
        "Use the same end angle in adjoining helix sections."
    )
    inputs.itemById(POWER_ROTATION_ID).tooltip = (
        "Total angular span of the entire quadratic. "
        "Use the same rotation in adjoining helix sections."
    )
    inputs.addValueInput(
        DIAMETER_ID,
        "Diameter",
        length_units,
        _initial_value(metadata, DIAMETER_ID, length_units, "10 mm"),
    )

    _sync_mode_visibility(inputs)
    _sync_axis_dependent_inputs(inputs)

    global _command_active
    _command_active = True
    destroy = _CommandDestroyHandler()
    command.destroy.add(destroy)
    _handlers.append(destroy)

    input_changed = _InputChangedHandler()
    command.inputChanged.add(input_changed)
    _handlers.append(input_changed)

    validate = _ValidateInputsHandler(edit_token)
    command.validateInputs.add(validate)
    _handlers.append(validate)

    preview = _ExecutePreviewHandler(edit_token)
    command.executePreview.add(preview)
    _handlers.append(preview)

    execute = _ExecuteHandler(edit_token)
    command.execute.add(execute)
    _handlers.append(execute)

    if metadata:
        axis_token = metadata.get("axisToken", "")
        activate = _ActivateAxisHandler(axis_token if isinstance(axis_token, str) else "", metadata)
        command.activate.add(activate)
        _handlers.append(activate)


class _CommandDestroyHandler(adsk.core.CommandEventHandler):
    def notify(self, args: adsk.core.CommandEventArgs) -> None:
        global _command_active
        _command_active = False
        _queue_refresh()


class _CreateCommandCreatedHandler(adsk.core.CommandCreatedEventHandler):
    def notify(self, args: adsk.core.CommandCreatedEventArgs) -> None:
        try:
            _configure_command(args.command)
        except Exception:
            ui = _ui()
            if ui:
                ui.messageBox(f"Failed to open Create Helix:\n{traceback.format_exc()}")


class _EditCommandCreatedHandler(adsk.core.CommandCreatedEventHandler):
    def notify(self, args: adsk.core.CommandCreatedEventArgs) -> None:
        global _pending_edit_token
        try:
            edit_token = _pending_edit_token
            _pending_edit_token = ""
            spline = _fixed_spline_by_token(edit_token)
            if not spline:
                raise RuntimeError("The selected helix is no longer available.")
            metadata = _load_metadata(spline)
            if not metadata:
                raise RuntimeError("The selected curve does not contain editable helix data.")
            _configure_command(args.command, metadata, edit_token)
        except _InvalidExpression as exc:
            _ui().messageBox(str(exc))
        except Exception:
            ui = _ui()
            if ui:
                ui.messageBox(f"Failed to open Edit Helix:\n{traceback.format_exc()}")


class _ActivateAxisHandler(adsk.core.CommandEventHandler):
    def __init__(self, axis_token: str, metadata: dict[str, object]) -> None:
        super().__init__()
        self._axis_token = axis_token
        self._metadata = metadata

    def notify(self, args: adsk.core.CommandEventArgs) -> None:
        axis_input = adsk.core.SelectionCommandInput.cast(
            args.command.commandInputs.itemById(AXIS_ID)
        )
        if not axis_input.selectionCount:
            axis = _axis_by_token(self._axis_token)
            if axis:
                axis_input.addSelection(axis)
        _sync_axis_dependent_inputs(args.command.commandInputs)
        for input_id, key in ((START_POINT_ID, "startPointToken"), (END_POINT_ID, "endPointToken"), (HEIGHT_POINT_ID, "heightPointToken")):
            selection = adsk.core.SelectionCommandInput.cast(args.command.commandInputs.itemById(input_id))
            token = self._metadata.get(key, "")
            point = _point_by_token(token) if isinstance(token, str) and token else None
            if point and not selection.selectionCount:
                selection.addSelection(point)
        _sync_axis_dependent_inputs(args.command.commandInputs)


class _InputChangedHandler(adsk.core.InputChangedEventHandler):
    def notify(self, args: adsk.core.InputChangedEventArgs) -> None:
        if args.input.id in (ANGLE_MODE_ID, HEIGHT_MODE_ID, POINT_HEIGHT_MODE_ID):
            _sync_mode_visibility(args.inputs)
            _sync_axis_dependent_inputs(args.inputs)
        elif args.input.id == AXIS_ID:
            _sync_axis_dependent_inputs(args.inputs)
        elif args.input.id == START_POINT_ID:
            mode = adsk.core.DropDownCommandInput.cast(args.inputs.itemById(ANGLE_MODE_ID))
            axis = adsk.core.SelectionCommandInput.cast(args.inputs.itemById(AXIS_ID))
            if _selected_item(mode) == ANGLE_POINTS_ITEM and axis.selectionCount == 1:
                _focus_next_point(args.inputs)


class _ValidateInputsHandler(adsk.core.ValidateInputsEventHandler):
    def __init__(self, edit_token: str = "") -> None:
        super().__init__()
        self._edit_token = edit_token

    def notify(self, args: adsk.core.ValidateInputsEventArgs) -> None:
        try:
            inputs = args.inputs
            error_input = adsk.core.TextBoxCommandInput.cast(inputs.itemById(POINT_ERROR_ID))
            axis_input = adsk.core.SelectionCommandInput.cast(inputs.itemById(AXIS_ID))
            if axis_input.selectionCount != 1:
                if error_input.text:
                    error_input.text = ""
                args.areInputsValid = False
                return

            _axis_line(axis_input.selection(0).entity)
            existing = _fixed_spline_by_token(self._edit_token) if self._edit_token else None
            sketch = existing.parentSketch if existing else _active_sketch()
            start_angle, end_angle, start_height, end_height, diameter, exponent, power_origin, power_rotation = _resolved_values(inputs, sketch)
            if error_input.text:
                error_input.text = ""
            if diameter <= GEOMETRY_TOLERANCE or not math.isfinite(exponent) or exponent <= 0:
                args.areInputsValid = False
                return
            if power_origin is not None and (
                not math.isfinite(power_origin) or not math.isfinite(power_rotation)
                or abs(power_rotation) <= GEOMETRY_TOLERANCE
            ):
                args.areInputsValid = False
                return
            if power_origin is not None and not exponent.is_integer() and min(
                (start_angle - power_origin) / power_rotation,
                (end_angle - power_origin) / power_rotation,
            ) < 0:
                args.areInputsValid = False
                return
            if (
                abs(end_angle - start_angle) <= GEOMETRY_TOLERANCE
                and abs(end_height - start_height) <= GEOMETRY_TOLERANCE
            ):
                args.areInputsValid = False
                return
            args.areInputsValid = True
        except Exception as exc:
            if (_selected_item(adsk.core.DropDownCommandInput.cast(args.inputs.itemById(ANGLE_MODE_ID))) in (ANGLE_POINTS_ITEM, ANGLE_POINT_ROTATION_ITEM)
                    or _selected_item(adsk.core.DropDownCommandInput.cast(args.inputs.itemById(HEIGHT_MODE_ID))) == HEIGHT_POINT_ITEM):
                error_input = adsk.core.TextBoxCommandInput.cast(args.inputs.itemById(POINT_ERROR_ID))
                if error_input.text != str(exc):
                    error_input.text = str(exc)
            args.areInputsValid = False


class _ExecutePreviewHandler(adsk.core.CommandEventHandler):
    def __init__(self, edit_token: str = "") -> None:
        super().__init__()
        self._edit_token = edit_token

    def notify(self, args: adsk.core.CommandEventArgs) -> None:
        inputs = args.command.commandInputs
        error = adsk.core.TextBoxCommandInput.cast(inputs.itemById(PREVIEW_ERROR_ID))
        try:
            _create_or_update_helix(inputs, self._edit_token)
            if error.isVisible:
                error.isVisible = False
            if error.text:
                error.text = ""
            # Fusion can commit the successful preview transaction directly.
            args.isValidResult = True
        except Exception as exc:
            args.isValidResult = False
            message = f"Helix preview failed: {exc}"
            if error.text != message:
                error.text = message
                adsk.core.Application.get().log(
                    "FusionHelixSketchGenerator preview failed:\n" + traceback.format_exc()
                )
            if not error.isVisible:
                error.isVisible = True


class _ExecuteHandler(adsk.core.CommandEventHandler):
    def __init__(self, edit_token: str = "") -> None:
        super().__init__()
        self._edit_token = edit_token

    def notify(self, args: adsk.core.CommandEventArgs) -> None:
        try:
            _create_or_update_helix(args.command.commandInputs, self._edit_token)

        except Exception as exc:
            args.executeFailed = True
            args.executeFailedMessage = str(exc)


class _MarkingMenuHandler(adsk.core.MarkingMenuEventHandler):
    def notify(self, args: adsk.core.MarkingMenuEventArgs) -> None:
        global _pending_edit_token
        try:
            _pending_edit_token = ""
            selected = args.selectedEntities
            if len(selected) != 1:
                return
            spline = _is_managed_helix(selected[0])
            if not spline:
                return

            ui = _ui()
            if not ui:
                return
            command_definition = ui.commandDefinitions.itemById(EDIT_COMMAND_ID)
            if not command_definition:
                return

            _pending_edit_token = spline.entityToken
            controls = args.linearMarkingMenu.controls
            if not controls.itemById(EDIT_COMMAND_ID):
                controls.addCommand(command_definition)
        except Exception:
            # A context-menu failure should never interrupt Fusion's own menu.
            app = adsk.core.Application.get()
            if app:
                app.log(
                    "FusionHelixSketchGenerator context menu failed:\n"
                    f"{traceback.format_exc()}"
                )


def _refresh_paused(design):
    # A failed transaction leaves all its old signatures in place. Command
    # termination (including Select) must not restart that failed transaction.
    _paused_designs[:] = [item for item in _paused_designs if item.isValid]
    return design in _paused_designs


def _queue_refresh() -> None:
    """Schedule the refresh after Fusion has finished processing a command."""
    global _refresh_pending
    if _refresh_pending or _command_active or not _refresh_event:
        return
    _refresh_pending = True
    try:
        if not adsk.core.Application.get().fireCustomEvent(REFRESH_EVENT_ID):
            _refresh_pending = False
    except Exception:
        _refresh_pending = False
        raise


class _CommandTerminatedHandler(adsk.core.ApplicationCommandEventHandler):
    def notify(self, args: adsk.core.ApplicationCommandEventArgs) -> None:
        if _refreshing or _command_active or args.commandId in (CREATE_COMMAND_ID, EDIT_COMMAND_ID, REFRESH_COMMAND_ID):
            return
        try:
            if args.commandId == "FusionComputeAllCommand":
                global _inventory_requested
                _inventory_requested = True
            if _paused_designs:
                design = _active_design()
                if design and _refresh_paused(design):
                    if args.commandId != "FusionComputeAllCommand":
                        return
                    _paused_designs.remove(design)
            _queue_refresh()
        except Exception:
            adsk.core.Application.get().log(
                "FusionHelixSketchGenerator could not schedule refresh:\n" + traceback.format_exc()
            )


def _pending_tokens(design):
    tokens = []
    for attribute in design.findAttributes(ATTRIBUTE_GROUP, ATTRIBUTE_NAME):
        spline = adsk.fusion.SketchFixedSpline.cast(attribute.parent)
        if spline:
            data = _load_metadata(spline)
            if data:
                try:
                    _prepare_refresh(spline, data, design, tokens)
                except _InvalidExpression as exc:
                    raise _InvalidExpression(f"{spline.parentSketch.name}: {exc}") from exc
    return tokens


def _refresh_log(event, **details):
    """Record command stages locally, without recording persistent entity tokens."""
    try:
        path = Path(tempfile.gettempdir()) / "FusionHelixSketchGenerator-refresh.jsonl"
        if path.is_symlink():
            return
        mode = "w" if path.exists() and path.stat().st_size > 1_000_000 else "a"
        with path.open(mode, encoding="utf-8") as log:
            log.write(json.dumps(dict(details, event=event, utc=datetime.now(timezone.utc).isoformat())) + "\n")
    except Exception:
        pass


def _trace_inventory(event, design):
    """Read-only snapshot, including unchanged point references and nearby non-helix curves."""
    try:
        seen = []
        for attribute in design.findAttributes(ATTRIBUTE_GROUP, ATTRIBUTE_NAME):
            spline = adsk.fusion.SketchFixedSpline.cast(attribute.parent)
            if not spline:
                continue
            sketch = spline.parentSketch
            if sketch in seen:
                continue
            seen.append(sketch)
            curves = sketch.sketchCurves
            members = []
            for curve in curves.sketchFixedSplines:
                data = _load_metadata(curve) or {}
                item = {"mode": data.get("angleMode"), "linked": curve.isLinked,
                        "reference": curve.isReference}
                ok, start, end = curve.geometry.evaluator.getEndPoints()
                if ok:
                    item["actualMM"] = [[round(v * 10, 5) for v in p.asArray()] for p in (start, end)]
                for key in ("startPointToken", "endPointToken", "heightPointToken"):
                    if data.get(key):
                        point = _point_by_token(data[key])
                        if point:
                            local = sketch.modelToSketchSpace(_point_geometry(point))
                            item[key[:-5]] = dict(mm=[round(v * 10, 5) for v in local.asArray()],
                                                 reference=getattr(point, "isReference", None))
                        else:
                            item[key[:-5]] = "unresolved"
                members.append(item)
            _refresh_log(event, sketch=sketch.name, total=curves.count,
                         fitted=curves.sketchFittedSplines.count, fixed=members)
    except Exception as exc:
        _refresh_log("inventory_failed", error=str(exc))


def _trace_group(sketch, updates, stage):
    try:
        curves = sketch.sketchCurves
        def endpoints(curve):
            ok, start, end = curve.evaluator.getEndPoints()
            return [[round(v*10, 5) for v in p.asArray()] for p in (start, end)] if ok else None
        _refresh_log(stage, sketch=sketch.name, fixed=curves.sketchFixedSplines.count,
                     fitted=curves.sketchFittedSplines.count, total=curves.count,
                     changes=[dict(mode=u.metadata.get("angleMode"), actual=endpoints(u.spline.geometry),
                                   target=endpoints(u.target)) for u in updates])
    except Exception as exc:
        _refresh_log("inspection_failed", error=str(exc))


def _timeline_sweep(design, groups):
    """Do not roll through dependent lofts between the driving and driven sketches."""
    timeline = getattr(design, "timeline", None)
    marker = getattr(timeline, "markerPosition", None)
    if not groups or not isinstance(marker, int) or _active_sketch() is not None:
        return False
    indices = [getattr(getattr(owner, "timelineObject", None), "index", -1) for owner, _ in groups]
    if not all(0 <= index < marker for index in indices):
        return False

    # Capture timeline objects before rollback. A clean downstream sketch can
    # become dirty only after the upstream geometry and its projections solve.
    stages = {}
    for attribute in design.findAttributes(ATTRIBUTE_GROUP, ATTRIBUTE_NAME):
        spline = adsk.fusion.SketchFixedSpline.cast(attribute.parent)
        if not spline or not _load_metadata(spline):
            continue
        feature = spline.parentSketch.timelineObject
        if feature and indices[0] <= feature.index < marker:
            stages.setdefault(feature.index, (feature, []))[1].append(spline.entityToken)
    if any(index not in stages for index in indices):
        raise _ReplacementError("A pending helix sketch disappeared before refresh.")

    try:
        for index, (feature, members) in sorted(stages.items()):
            _refresh_log("position", index=index, originalMarker=marker, members=len(members))
            if not feature.rollTo(False):
                raise _ReplacementError(f"Could not roll to sketch at timeline index {index}.")
            # Keep assembly context. Native sketch entities may not expose the
            # attributes attached to their occurrence proxies.
            for _ in range(len(members) + 1):
                updates = []
                for token in members:
                    spline = _fixed_spline_by_token(token)
                    if not spline or spline.parentSketch.timelineObject.index != index:
                        raise _ReplacementError(f"Helix owner changed at timeline index {index}.")
                    data = _load_metadata(spline)
                    if not data:
                        raise _ReplacementError(f"Helix settings unavailable at timeline index {index}.")
                    update = _prepare_refresh(spline, data, design)
                    if update:
                        updates.append(update)
                if not updates:
                    break
                sketch = updates[0].spline.parentSketch
                _trace_group(sketch, updates, "before_solve")
                _apply_updates(design, updates, positioned=True)
                _trace_group(sketch, updates, "after_solve")
            else:
                raise _ReplacementError(f"Helices at timeline index {index} did not stabilize.")
    finally:
        if timeline.markerPosition != marker:
            _refresh_log("restore", marker=marker)
            timeline.markerPosition = marker
            if timeline.markerPosition != marker:
                raise _ReplacementError("Fusion did not restore the original timeline position.")
    return True


def _refresh_dependencies(design, tokens):
    """Re-read references after each sketch solve, including newly dirty dependents."""
    passes = 0
    limit = None
    while tokens:
        groups = []
        for token in tokens:
            spline = _fixed_spline_by_token(token)
            if not spline:
                continue
            sketch = spline.parentSketch
            for owner, group in groups:
                if owner == sketch:
                    group.append(token)
                    break
            else:
                groups.append((sketch, [token]))
        def timeline_index(pair):
            feature = getattr(pair[0], "timelineObject", None)
            return feature.index if feature else -1

        groups.sort(key=timeline_index)
        if _timeline_sweep(design, groups):
            groups = []
        for owner, group in groups:
            updates = []
            for token in group:
                spline = _fixed_spline_by_token(token)
                data = _load_metadata(spline) if spline else None
                if data:
                    if spline.parentSketch != owner:
                        raise _ReplacementError("Helix owner changed during refresh.")
                    update = _prepare_refresh(spline, data, design)
                    if update:
                        updates.append(update)
            if updates:
                _trace_group(owner, updates, "before_solve")
                _apply_updates(design, updates)
                _trace_group(owner, updates, "after_solve")
        passes += 1
        tokens = _pending_tokens(design)
        if tokens and limit is None:
            limit = max(4, len(design.findAttributes(ATTRIBUTE_GROUP, ATTRIBUTE_NAME)) + 1)
        if tokens and passes >= limit:
            raise _ReplacementError("Helices did not stabilize. Check for circular references.")


class _RefreshExecuteHandler(adsk.core.CommandEventHandler):
    def __init__(self):
        super().__init__()
        self.pending = None

    def notify(self, args):
        global _refreshing
        pending, self.pending = self.pending, None
        if not pending:
            return
        design, tokens = pending
        if design != _active_design():
            return
        _refreshing = True
        try:
            _refresh_log("start", pending=len(tokens))
            _refresh_dependencies(design, tokens)
            _refresh_log("stable")
            _trace_inventory("after_refresh", design)
        except Exception as exc:
            _refresh_log("failure", error=traceback.format_exc())
            # Latch before Fusion rolls the command back or fires more events.
            if design not in _paused_designs:
                _paused_designs.append(design)
            args.executeFailed = True
            args.executeFailedMessage = (
                "Automatic helix refresh paused for this design. Resolve the sketch "
                "error, then run Compute All or restart the add-in to retry.\n"
                f"Could not refresh linked helices: {exc}"
            )
            adsk.core.Application.get().log(traceback.format_exc())
        finally:
            _refreshing = False


class _RefreshCreatedHandler(adsk.core.CommandCreatedEventHandler):
    def __init__(self, execute):
        super().__init__()
        self.execute = execute

    def notify(self, args):
        # No command inputs: Fusion immediately executes without a dialog.
        args.command.execute.add(self.execute)


class _RefreshHandler(adsk.core.CustomEventHandler):
    def __init__(self, execute):
        super().__init__()
        self.execute = execute

    def notify(self, args: adsk.core.CustomEventArgs) -> None:
        global _refreshing, _refresh_pending, _inventory_requested
        _refresh_pending = False
        ui = _ui()
        # Never interrupt another command or change its transaction. A later
        # command termination will schedule another check.
        if _refreshing or _command_active or not ui or ui.activeCommand != "SelectCommand":
            return
        design = _active_design()
        if not design:
            return
        if _refresh_paused(design) or self.execute.pending is not None:
            return
        _refreshing = True
        try:
            try:
                if _inventory_requested:
                    _inventory_requested = False
                    _trace_inventory("compute_all", design)
                pending_edits = _pending_tokens(design)
            except Exception as exc:
                _refresh_log("scan_failure", error=traceback.format_exc())
                _paused_designs.append(design)
                adsk.core.Application.get().log(traceback.format_exc())
                ui.messageBox(f"Automatic helix refresh paused. {exc}\n"
                              "Correct the problem and run Compute All to retry.")
                return
            if pending_edits:
                definition = ui.commandDefinitions.itemById(REFRESH_COMMAND_ID)
                self.execute.pending = (design, pending_edits)
                try:
                    if not definition.execute():
                        self.execute.pending = None
                except Exception:
                    self.execute.pending = None
                    raise
        finally:
            _refreshing = False


def run(context: object) -> None:
    global _marking_menu_handler, _refresh_event
    ui = _ui()
    if not ui:
        return

    try:
        create_definition = ui.commandDefinitions.itemById(CREATE_COMMAND_ID)
        if not create_definition:
            create_definition = ui.commandDefinitions.addButtonDefinition(
                CREATE_COMMAND_ID,
                CREATE_COMMAND_NAME,
                CREATE_COMMAND_DESCRIPTION,
            )

        create_handler = _CreateCommandCreatedHandler()
        create_definition.commandCreated.add(create_handler)
        _handlers.append(create_handler)

        edit_definition = ui.commandDefinitions.itemById(EDIT_COMMAND_ID)
        if not edit_definition:
            edit_definition = ui.commandDefinitions.addButtonDefinition(
                EDIT_COMMAND_ID,
                EDIT_COMMAND_NAME,
                EDIT_COMMAND_DESCRIPTION,
            )

        edit_handler = _EditCommandCreatedHandler()
        edit_definition.commandCreated.add(edit_handler)
        _handlers.append(edit_handler)

        panel = ui.allToolbarPanels.itemById(PANEL_ID)
        if not panel:
            raise RuntimeError(f"Fusion toolbar panel '{PANEL_ID}' was not found.")

        control = panel.controls.itemById(CREATE_COMMAND_ID)
        if not control:
            control = panel.controls.addCommand(create_definition)
        control.isPromoted = True

        _marking_menu_handler = _MarkingMenuHandler()
        ui.markingMenuDisplaying.add(_marking_menu_handler)
        _handlers.append(_marking_menu_handler)

        app = adsk.core.Application.get()
        _refresh_event = app.registerCustomEvent(REFRESH_EVENT_ID)
        if not _refresh_event:
            raise RuntimeError("Fusion could not register the helix refresh event.")
        refresh_definition = ui.commandDefinitions.itemById(REFRESH_COMMAND_ID)
        if not refresh_definition:
            refresh_definition = ui.commandDefinitions.addButtonDefinition(
                REFRESH_COMMAND_ID, "Refresh Helices", "Update point-driven helix geometry.")
        refresh_execute = _RefreshExecuteHandler()
        refresh_created = _RefreshCreatedHandler(refresh_execute)
        refresh_definition.commandCreated.add(refresh_created)
        _handlers.extend((refresh_created, refresh_execute))
        deferred_handler = _RefreshHandler(refresh_execute)
        _refresh_event.add(deferred_handler)
        _handlers.append(deferred_handler)

        refresh_handler = _CommandTerminatedHandler()
        ui.commandTerminated.add(refresh_handler)
        _handlers.append(refresh_handler)
        _refresh_log("loaded", version="2.0.12")
        _queue_refresh()

    except Exception:
        ui.messageBox(
            f"Failed to start FusionHelixSketchGenerator:\n{traceback.format_exc()}"
        )


def stop(context: object) -> None:
    global _marking_menu_handler, _pending_edit_token, _refresh_event, _refresh_pending, _command_active
    ui = _ui()
    if not ui:
        return

    try:
        panel = ui.allToolbarPanels.itemById(PANEL_ID)
        if panel:
            control = panel.controls.itemById(CREATE_COMMAND_ID)
            if control:
                control.deleteMe()

        if _marking_menu_handler:
            ui.markingMenuDisplaying.remove(_marking_menu_handler)

        for handler in _handlers:
            if isinstance(handler, _CommandTerminatedHandler):
                ui.commandTerminated.remove(handler)

        if _refresh_event:
            for handler in _handlers:
                if isinstance(handler, _RefreshHandler):
                    _refresh_event.remove(handler)
            adsk.core.Application.get().unregisterCustomEvent(REFRESH_EVENT_ID)
            _refresh_event = None
            _refresh_pending = False

        for command_id in (CREATE_COMMAND_ID, EDIT_COMMAND_ID, REFRESH_COMMAND_ID):
            command_definition = ui.commandDefinitions.itemById(command_id)
            if command_definition:
                command_definition.deleteMe()
    except Exception:
        ui.messageBox(
            f"Failed to stop FusionHelixSketchGenerator:\n{traceback.format_exc()}"
        )
    finally:
        _marking_menu_handler = None
        _pending_edit_token = ""
        _command_active = False
        _paused_designs.clear()
        _handlers.clear()
