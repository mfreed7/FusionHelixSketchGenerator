"""FusionHelixSketchGenerator add-in for creating 3D sketch helices in Fusion."""

from __future__ import annotations

import json
import math
import traceback

import adsk.core
import adsk.fusion


CREATE_COMMAND_ID = "combot_FusionHelixSketchGenerator_createHelix"
CREATE_COMMAND_NAME = "Create Helix"
CREATE_COMMAND_DESCRIPTION = "Create a constant-diameter helix in the active sketch."
EDIT_COMMAND_ID = "combot_FusionHelixSketchGenerator_editHelix"
EDIT_COMMAND_NAME = "Edit Helix..."
EDIT_COMMAND_DESCRIPTION = "Edit this generated helix."
PANEL_ID = "SketchCreatePanel"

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
START_POINT_ID = "startPoint"
END_POINT_ID = "endPoint"
POINT_ERROR_ID = "pointError"
START_ANGLE_ID = "startAngle"
END_ANGLE_ID = "endAngle"
ROTATION_ID = "rotation"

HEIGHT_MODE_ID = "heightMode"
HEIGHT_END_ITEM = "Start and end heights"
HEIGHT_DISTANCE_ITEM = "Offset and axial distance"
HEIGHT_POWER_ITEM = "Offset, axial distance and power"
START_HEIGHT_ID = "startHeight"
END_HEIGHT_ID = "endHeight"
AXIAL_DISTANCE_ID = "axialDistance"
HEIGHT_EXPONENT_ID = "heightExponent"
POWER_ORIGIN_ID = "powerOriginAngle"
POWER_ROTATION_ID = "powerTotalRotation"
POWER_END_ID = "powerEndAngle"

AXIS_ID = "axis"
DIAMETER_ID = "diameter"

AXIS_DEPENDENT_INPUT_IDS = (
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


def _sync_mode_visibility(inputs: adsk.core.CommandInputs) -> None:
    angle_mode = adsk.core.DropDownCommandInput.cast(inputs.itemById(ANGLE_MODE_ID))
    use_end_angle = _selected_item(angle_mode) == ANGLE_END_ITEM
    use_points = _selected_item(angle_mode) == ANGLE_POINTS_ITEM
    inputs.itemById(START_ANGLE_ID).isVisible = not use_points
    inputs.itemById(START_POINT_ID).isVisible = use_points
    inputs.itemById(END_POINT_ID).isVisible = use_points
    inputs.itemById(POINT_ERROR_ID).isVisible = use_points
    inputs.itemById(END_ANGLE_ID).isVisible = use_end_angle
    inputs.itemById(ROTATION_ID).isVisible = not use_end_angle and not use_points

    height_mode = adsk.core.DropDownCommandInput.cast(inputs.itemById(HEIGHT_MODE_ID))
    use_end_height = _selected_item(height_mode) == HEIGHT_END_ITEM
    use_power = _selected_item(height_mode) == HEIGHT_POWER_ITEM
    inputs.itemById(END_HEIGHT_ID).isVisible = use_end_height
    inputs.itemById(AXIAL_DISTANCE_ID).isVisible = not use_end_height
    inputs.itemById(HEIGHT_EXPONENT_ID).isVisible = use_power
    inputs.itemById(POWER_ORIGIN_ID).isVisible = use_power
    inputs.itemById(POWER_END_ID).isVisible = use_power and use_end_angle
    inputs.itemById(POWER_ROTATION_ID).isVisible = use_power and not use_end_angle


def _sync_axis_dependent_inputs(inputs: adsk.core.CommandInputs) -> None:
    axis_input = adsk.core.SelectionCommandInput.cast(inputs.itemById(AXIS_ID))
    enabled = axis_input.selectionCount == 1
    use_points = _selected_item(adsk.core.DropDownCommandInput.cast(inputs.itemById(ANGLE_MODE_ID))) == ANGLE_POINTS_ITEM
    for input_id in AXIS_DEPENDENT_INPUT_IDS:
        inputs.itemById(input_id).isEnabled = enabled and (not use_points or input_id == ANGLE_MODE_ID)
    for input_id in (START_POINT_ID, END_POINT_ID):
        inputs.itemById(input_id).isEnabled = enabled and use_points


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
        raise ValueError("Select both a start point and an end point.")
    entity = selection.selection(0).entity
    _point_geometry(entity)
    return entity


def _point_values(sketch, axis_entity, start_entity, end_entity):
    origin, direction = _axis_line(axis_entity)
    axis = _normalized_components(direction)
    u, v = _radial_basis(sketch, axis)
    coordinates = []
    for entity in (start_entity, end_entity):
        point = _point_geometry(entity)
        delta = (point.x - origin.x, point.y - origin.y, point.z - origin.z)
        height = sum(a * b for a, b in zip(delta, axis))
        x = sum(a * b for a, b in zip(delta, u))
        y = sum(a * b for a, b in zip(delta, v))
        coordinates.append((height, math.hypot(x, y), math.atan2(y, x)))
    (start_height, start_radius, start_angle), (end_height, end_radius, end_angle) = coordinates
    if min(start_radius, end_radius) <= GEOMETRY_TOLERANCE:
        raise ValueError("Both points must be away from the axis.")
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


def _point_signature(axis_entity, start_entity, end_entity):
    origin, direction = _axis_line(axis_entity)
    start = _point_geometry(start_entity)
    end = _point_geometry(end_entity)
    return [origin.x, origin.y, origin.z, direction.x, direction.y, direction.z,
            start.x, start.y, start.z, end.x, end.y, end.z]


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
    if _selected_item(angle_mode) == ANGLE_POINTS_ITEM:
        sketch = sketch or _active_sketch()
        if not sketch:
            raise ValueError("An active sketch is required.")
        return _point_values(sketch, _axis_entity(inputs), _point_entity(inputs, START_POINT_ID), _point_entity(inputs, END_POINT_ID))
    start_angle = _value(inputs, START_ANGLE_ID)
    if _selected_item(angle_mode) == ANGLE_END_ITEM:
        end_angle = _value(inputs, END_ANGLE_ID)
    else:
        end_angle = start_angle + _value(inputs, ROTATION_ID)

    start_height = _value(inputs, START_HEIGHT_ID)
    height_mode = adsk.core.DropDownCommandInput.cast(inputs.itemById(HEIGHT_MODE_ID))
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
            "points" if _selected_item(angle_mode) == ANGLE_POINTS_ITEM else "rotation"
        ),
        "heightMode": (
            "end" if _selected_item(height_mode) == HEIGHT_END_ITEM else
            "power" if _selected_item(height_mode) == HEIGHT_POWER_ITEM else "distance"
        ),
        "expressions": {input_id: _expression(inputs, input_id) for input_id in value_ids},
        "values": {input_id: _value(inputs, input_id) for input_id in value_ids},
    }
    if data["angleMode"] == "points":
        start = _point_entity(inputs, START_POINT_ID)
        end = _point_entity(inputs, END_POINT_ID)
        start_token = getattr(start, "entityToken", "")
        end_token = getattr(end, "entityToken", "")
        if not start_token or not end_token:
            raise ValueError("Fusion could not save a reference to the selected points.")
        data.update(startPointToken=start_token, endPointToken=end_token,
                    pointSignature=_point_signature(axis, start, end))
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
        fitted.deleteMe()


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
    nurbs = _helix_nurbs(sketch, points)

    if existing:
        if not existing.replaceGeometry(nurbs):
            raise RuntimeError("Fusion could not update the fixed helix geometry.")
        spline = existing
    else:
        spline = sketch.sketchCurves.sketchFixedSplines.addByNurbsCurve(nurbs)
        if not spline:
            raise RuntimeError("Fusion did not create the fixed helix spline.")

    metadata = _metadata_from_inputs(inputs)
    encoded = json.dumps(metadata, separators=(",", ":"), sort_keys=True)
    if not spline.attributes.add(ATTRIBUTE_GROUP, ATTRIBUTE_NAME, encoded):
        raise RuntimeError("Fusion could not save the helix parameters.")
    return spline


def _refresh_helix(spline: adsk.fusion.SketchFixedSpline, metadata: dict[str, object], design: adsk.fusion.Design) -> None:
    if metadata.get("angleMode") == "points":
        axis = _axis_by_token(metadata.get("axisToken", ""))
        start = _point_by_token(metadata.get("startPointToken", ""))
        end = _point_by_token(metadata.get("endPointToken", ""))
        if not axis or not start or not end:
            return
        signature = _point_signature(axis, start, end)
        if signature == metadata.get("pointSignature"):
            return
        try:
            values = _point_values(spline.parentSketch, axis, start, end)
        except ValueError:
            return
        origin, direction = _axis_line(axis)
        points = _helix_points(spline.parentSketch, origin, direction, values[4] / 2,
                               values[0], values[1], values[2], values[3],
                               end_radius=_point_radius(axis, end))
        if not spline.replaceGeometry(_helix_nurbs(spline.parentSketch, points)):
            raise RuntimeError("Fusion could not refresh the fixed helix geometry.")
        metadata["pointSignature"] = signature
        spline.attributes.add(ATTRIBUTE_GROUP, ATTRIBUTE_NAME, json.dumps(metadata, separators=(",", ":"), sort_keys=True))
        return
    expressions = metadata.get("expressions", {})
    old_values = metadata.get("values", {})
    if not isinstance(expressions, dict) or not isinstance(old_values, dict):
        return
    angle_mode = metadata.get("angleMode")
    height_mode = metadata.get("heightMode")
    active_ids = [START_ANGLE_ID, END_ANGLE_ID if angle_mode == "end" else ROTATION_ID,
                  START_HEIGHT_ID, END_HEIGHT_ID if height_mode == "end" else AXIAL_DISTANCE_ID,
                  DIAMETER_ID]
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
        expression = expressions.get(input_id)
        unit = "deg" if input_id in (START_ANGLE_ID, END_ANGLE_ID, ROTATION_ID, POWER_ORIGIN_ID, POWER_ROTATION_ID, POWER_END_ID) else "" if input_id == HEIGHT_EXPONENT_ID else units.defaultLengthUnits
        if not isinstance(expression, str) or not units.isValidExpression(expression, unit):
            return
        values[input_id] = units.evaluateExpression(expression, unit)
    if all(isinstance(old_values.get(input_id), (int, float)) and
           math.isclose(values[input_id], old_values[input_id], rel_tol=1e-10, abs_tol=1e-10)
           for input_id in active_ids):
        return
    start_angle = values[START_ANGLE_ID]
    end_angle = values[END_ANGLE_ID] if angle_mode == "end" else start_angle + values[ROTATION_ID]
    start_height = values[START_HEIGHT_ID]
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
    nurbs = _helix_nurbs(spline.parentSketch, points)
    if not spline.replaceGeometry(nurbs):
        raise RuntimeError("Fusion could not refresh the fixed helix geometry.")
    metadata["values"] = values
    spline.attributes.add(ATTRIBUTE_GROUP, ATTRIBUTE_NAME, json.dumps(metadata, separators=(",", ":"), sort_keys=True))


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
    angle_mode = inputs.addDropDownCommandInput(
        ANGLE_MODE_ID,
        "Angle definition",
        adsk.core.DropDownStyles.TextListDropDownStyle,
    )
    angle_mode.listItems.add(ANGLE_END_ITEM, angle_end_mode)
    angle_mode.listItems.add(ANGLE_ROTATION_ITEM, not angle_end_mode and not angle_points_mode)
    angle_mode.listItems.add(ANGLE_POINTS_ITEM, angle_points_mode)

    for point_id, label in ((START_POINT_ID, "Start point"), (END_POINT_ID, "End point")):
        point_input = inputs.addSelectionInput(point_id, label, "Select a point")
        for selection_filter in ("SketchPoints", "Vertices", "ConstructionPoints"):
            point_input.addSelectionFilter(selection_filter)
        point_input.setSelectionLimits(0, 1)
    inputs.addTextBoxCommandInput(POINT_ERROR_ID, "", "", 2, True)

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
    height_mode = inputs.addDropDownCommandInput(
        HEIGHT_MODE_ID,
        "Axial definition",
        adsk.core.DropDownStyles.TextListDropDownStyle,
    )
    height_mode.listItems.add(HEIGHT_END_ITEM, height_end_mode)
    height_mode.listItems.add(HEIGHT_DISTANCE_ITEM, not height_end_mode and not (metadata and metadata.get("heightMode") == "power"))
    height_mode.listItems.add(HEIGHT_POWER_ITEM, bool(metadata and metadata.get("heightMode") == "power"))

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
        for input_id, key in ((START_POINT_ID, "startPointToken"), (END_POINT_ID, "endPointToken")):
            selection = adsk.core.SelectionCommandInput.cast(args.command.commandInputs.itemById(input_id))
            token = self._metadata.get(key, "")
            point = _point_by_token(token) if isinstance(token, str) and token else None
            if point and not selection.selectionCount:
                selection.addSelection(point)
        _sync_axis_dependent_inputs(args.command.commandInputs)


class _InputChangedHandler(adsk.core.InputChangedEventHandler):
    def notify(self, args: adsk.core.InputChangedEventArgs) -> None:
        if args.input.id in (ANGLE_MODE_ID, HEIGHT_MODE_ID):
            _sync_mode_visibility(args.inputs)
            _sync_axis_dependent_inputs(args.inputs)
        elif args.input.id == AXIS_ID:
            _sync_axis_dependent_inputs(args.inputs)


class _ValidateInputsHandler(adsk.core.ValidateInputsEventHandler):
    def __init__(self, edit_token: str = "") -> None:
        super().__init__()
        self._edit_token = edit_token

    def notify(self, args: adsk.core.ValidateInputsEventArgs) -> None:
        try:
            inputs = args.inputs
            error_input = adsk.core.TextBoxCommandInput.cast(inputs.itemById(POINT_ERROR_ID))
            error_input.text = ""
            axis_input = adsk.core.SelectionCommandInput.cast(inputs.itemById(AXIS_ID))
            if axis_input.selectionCount != 1:
                args.areInputsValid = False
                return

            _axis_line(axis_input.selection(0).entity)
            existing = _fixed_spline_by_token(self._edit_token) if self._edit_token else None
            sketch = existing.parentSketch if existing else _active_sketch()
            start_angle, end_angle, start_height, end_height, diameter, exponent, power_origin, power_rotation = _resolved_values(inputs, sketch)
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
            if _selected_item(adsk.core.DropDownCommandInput.cast(args.inputs.itemById(ANGLE_MODE_ID))) == ANGLE_POINTS_ITEM:
                adsk.core.TextBoxCommandInput.cast(args.inputs.itemById(POINT_ERROR_ID)).text = str(exc)
            args.areInputsValid = False


class _ExecutePreviewHandler(adsk.core.CommandEventHandler):
    def __init__(self, edit_token: str = "") -> None:
        super().__init__()
        self._edit_token = edit_token

    def notify(self, args: adsk.core.CommandEventArgs) -> None:
        try:
            _create_or_update_helix(args.command.commandInputs, self._edit_token)
            # The preview is the complete final geometry. Fusion can commit its
            # transaction directly when OK is clicked instead of creating it twice.
            args.isValidResult = True
        except Exception:
            # Invalid or incomplete inputs simply suppress the preview. Fusion
            # automatically rolls back the preceding preview transaction.
            args.isValidResult = False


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


class _CommandTerminatedHandler(adsk.core.ApplicationCommandEventHandler):
    def notify(self, args: adsk.core.ApplicationCommandEventArgs) -> None:
        global _refreshing
        if _refreshing or args.commandId in (CREATE_COMMAND_ID, EDIT_COMMAND_ID):
            return
        design = _active_design()
        if not design:
            return
        _refreshing = True
        try:
            for attribute in design.findAttributes(ATTRIBUTE_GROUP, ATTRIBUTE_NAME):
                spline = adsk.fusion.SketchFixedSpline.cast(attribute.parent)
                if not spline:
                    continue
                metadata = _load_metadata(spline)
                if metadata:
                    try:
                        _refresh_helix(spline, metadata, design)
                    except Exception:
                        adsk.core.Application.get().log(
                            "FusionHelixSketchGenerator refresh failed:\n" + traceback.format_exc()
                        )
        finally:
            _refreshing = False


def run(context: object) -> None:
    global _marking_menu_handler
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

        refresh_handler = _CommandTerminatedHandler()
        ui.commandTerminated.add(refresh_handler)
        _handlers.append(refresh_handler)

    except Exception:
        ui.messageBox(
            f"Failed to start FusionHelixSketchGenerator:\n{traceback.format_exc()}"
        )


def stop(context: object) -> None:
    global _marking_menu_handler, _pending_edit_token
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

        for command_id in (CREATE_COMMAND_ID, EDIT_COMMAND_ID):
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
        _handlers.clear()
