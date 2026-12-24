"""Regression checks for point-reference refresh without a running Fusion session."""
import importlib.util
import json
import math
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import Mock, patch


adsk = types.ModuleType("adsk")
core = types.ModuleType("adsk.core")
fusion = types.ModuleType("adsk.fusion")
for name in ("CommandCreatedEventHandler", "CommandEventHandler", "InputChangedEventHandler",
             "ValidateInputsEventHandler", "ApplicationCommandEventHandler",
             "MarkingMenuEventHandler", "CustomEventHandler"):
    setattr(core, name, type(name, (), {}))
adsk.core, adsk.fusion = core, fusion
sys.modules.update({"adsk": adsk, "adsk.core": core, "adsk.fusion": fusion})
spec = importlib.util.spec_from_file_location(
    "helix", Path(__file__).resolve().parents[1] / "FusionHelixSketchGenerator.py")
helix = importlib.util.module_from_spec(spec)
spec.loader.exec_module(helix)


class Point:
    def __init__(self, x, y, z):
        self.x, self.y, self.z = x, y, z


class Collection(list):
    @staticmethod
    def create():
        return Collection()

    def add(self, point):
        self.append(point)

    @property
    def count(self):
        return len(self)

    def item(self, index):
        return self[index]


class Spline:
    def __init__(self, sketch):
        self.parentSketch = sketch
        self.attributes = types.SimpleNamespace(add=lambda *args: True)
        self.replacements = []

    def replaceGeometry(self, curve):
        self.replacements.append(curve)
        return True


class EndpointTests(unittest.TestCase):
    def test_stale_replacement_fails_without_committing_a_different_shape(self):
        spline, target = Mock(), Mock()
        start, end, stale = Mock(), Mock(), Mock()
        stale.isEqualTo.return_value = False
        target.evaluator.getEndPoints.return_value = True, start, end
        spline.geometry.evaluator.getEndPoints.return_value = True, stale, end
        with self.assertRaisesRegex(helix._EndpointMismatch, "out of position"):
            helix._edit_helix_geometry(spline, target)
        spline.replaceGeometry.assert_called_once_with(target)


class RefreshSafetyTests(unittest.TestCase):
    def test_temporary_curve_deletion_failure_aborts_interpolation(self):
        sketch = Mock()
        fitted = sketch.sketchCurves.sketchFittedSplines.add.return_value
        fitted.deleteMe.return_value = False
        with self.assertRaisesRegex(RuntimeError, "temporary interpolation"):
            helix._helix_nurbs(sketch, [])
        fitted.deleteMe.assert_called_once()

    def test_trace_reports_unresolved_point_without_editing(self):
        spline = Mock(isReference=False, isLinked=True)
        sketch = spline.parentSketch
        sketch.name = "Transition"
        sketch.sketchCurves.sketchFixedSplines = [spline]
        sketch.sketchCurves.count = 2
        sketch.sketchCurves.sketchFittedSplines.count = 0
        start = Mock(asArray=lambda: [14.8, 0, 0])
        end = Mock(asArray=lambda: [12, 4, 1])
        spline.geometry.evaluator.getEndPoints.return_value = True, start, end
        design = Mock()
        design.findAttributes.return_value = [types.SimpleNamespace(parent=spline)]
        with patch.object(fusion, "SketchFixedSpline", Mock(cast=lambda s: s), create=True), \
                patch.multiple(helix, _point_by_token=lambda t: None, _refresh_log=Mock(),
                               _load_metadata=lambda s: {"startPointToken": "internal"}):
            helix._trace_inventory("compute_all", design)
            item = helix._refresh_log.call_args.kwargs["fixed"][0]
            self.assertEqual(item["startPoint"], "unresolved")
            self.assertEqual(item["actualMM"][0][0], 148)
            self.assertNotIn("internal", json.dumps(item))
            spline.replaceGeometry.assert_not_called()


class PointRefreshTests(unittest.TestCase):
    def setUp(self):
        for helper in ("_verify_update", "_matches_endpoints", "_refresh_log"):
            stub = patch.object(helix, helper, return_value=True)
            stub.start()
            self.addCleanup(stub.stop)
        self.point = Point(2, 0, 1)
        self.axis = object()
        self.sketch = types.SimpleNamespace(
            xDirection=Point(1, 0, 0), yDirection=Point(0, 1, 0),
            modelToSketchSpace=lambda point: point)
        core.ObjectCollection = Collection
        core.Point3D = types.SimpleNamespace(create=Point)
        core.NurbsCurve3D = types.SimpleNamespace(
            createNonRational=lambda controls, degree, knots, periodic: controls)
        helix._axis_line = lambda axis: (Point(0, 0, 0), Point(0, 0, 1))
        helix._point_geometry = lambda point: point
        helix._axis_by_token = lambda token: self.axis
        helix._point_by_token = lambda token: self.point
        stub = patch.object(helix, "_helix_nurbs", lambda sketch, points: points)
        stub.start()
        self.addCleanup(stub.stop)
        self.units = types.SimpleNamespace(defaultLengthUnits="mm",
            isValidExpression=lambda expression, unit: True,
            evaluateExpression=lambda expression, unit: float(expression))
        self.design = types.SimpleNamespace(unitsManager=self.units)

    def refresh(self, spline, metadata):
        update = helix._prepare_refresh(spline, metadata, self.design)
        if update:
            helix._apply_updates(self.design, [update])
            metadata.update(update.metadata)

    def test_point_rotation_refreshes_when_point_or_expression_changes(self):
        metadata = {"angleMode": "pointRotation", "axisToken": "axis", "startPointToken": "p",
                    "pointSignature": helix._point_signature(self.axis, self.point),
                    "expressions": {helix.ROTATION_ID: str(math.pi), helix.AXIAL_DISTANCE_ID: "4"},
                    "values": {helix.ROTATION_ID: math.pi, helix.AXIAL_DISTANCE_ID: 4}}
        spline = Spline(self.sketch)
        self.refresh(spline, metadata)
        self.assertFalse(spline.replacements)
        self.point.z = 3
        self.refresh(spline, metadata)
        self.assertAlmostEqual(spline.replacements[-1][0].z, 3)
        self.assertAlmostEqual(spline.replacements[-1][-1].z, 7)
        metadata["expressions"][helix.AXIAL_DISTANCE_ID] = "6"
        self.refresh(spline, metadata)
        self.assertAlmostEqual(spline.replacements[-1][-1].z, 9)

    def test_two_point_helix_refreshes_when_end_moves(self):
        end = Point(0, 3, 5)
        helix._point_by_token = lambda token: self.point if token == "start" else end
        metadata = {"angleMode": "points", "axisToken": "axis", "startPointToken": "start",
                    "endPointToken": "end", "pointSignature": helix._point_signature(self.axis, self.point, end)}
        spline = Spline(self.sketch)
        end.z = 8
        self.refresh(spline, metadata)
        self.assertAlmostEqual(spline.replacements[-1][-1].z, 8)
        self.assertAlmostEqual(spline.replacements[-1][-1].y, 3)

    def test_axial_point_refreshes_using_only_axis_projection(self):
        metadata = {"angleMode": "rotation", "heightMode": "point", "axisToken": "axis",
                    "heightPointToken": "p", "heightPointSignature": helix._point_signature(self.axis, self.point),
                    "expressions": {helix.START_ANGLE_ID: "0", helix.ROTATION_ID: "3.14",
                                    helix.AXIAL_DISTANCE_ID: "5", helix.DIAMETER_ID: "4"},
                    "values": {helix.START_ANGLE_ID: 0, helix.ROTATION_ID: 3.14,
                               helix.AXIAL_DISTANCE_ID: 5, helix.DIAMETER_ID: 4}}
        spline = Spline(self.sketch)
        self.point.x, self.point.z = 100, 7
        self.refresh(spline, metadata)
        self.assertAlmostEqual(spline.replacements[-1][0].z, 7)
        self.assertAlmostEqual(spline.replacements[-1][-1].z, 12)

    def test_point_interpolant_has_correct_endpoints_and_smooth_joins(self):
        samples = Collection([Point(0, 0, 0), Point(1, 2, 3), Point(2, 1, 4), Point(3, 0, 2)])
        captured = {}
        def create(controls, degree, knots, periodic):
            captured.update(controls=controls, degree=degree, knots=knots, periodic=periodic)
            return controls
        core.NurbsCurve3D.createNonRational = create
        controls = helix._interpolated_nurbs(samples)
        self.assertEqual(len(controls), 3 * (len(samples) - 1) + 1)
        self.assertEqual(len(captured["knots"]), len(controls) + 4)
        self.assertEqual(captured["degree"], 3)
        for index, point in enumerate(samples):
            self.assertIs(controls[3 * index], point)
        for index in range(1, len(samples) - 1):
            p, before, after = controls[3 * index], controls[3 * index - 1], controls[3 * index + 1]
            left2, right2 = controls[3 * index - 2], controls[3 * index + 2]
            for axis in ("x", "y", "z"):
                v, a, b = getattr(p, axis), getattr(before, axis), getattr(after, axis)
                self.assertAlmostEqual(v - a, b - v)
                self.assertAlmostEqual(v - 2 * a + getattr(left2, axis),
                                       getattr(right2, axis) - 2 * b + v)

    def test_numeric_drift_checks_interior_even_when_endpoints_match(self):
        values = dict(startAngle=0., rotation=0.2, diameter=4., startHeight=0., axialDistance=1.)
        data = dict(axisToken="axis", angleMode="rotation", heightMode="distance",
                    expressions={k: str(v) for k, v in values.items()}, values=values)
        spline = Mock(parentSketch=self.sketch, entityToken="numeric")
        evaluator = spline.geometry.evaluator
        evaluator.getParametersAtPoints.return_value = (True, [0.33, 0.67])
        interior = [Mock(), Mock()]
        evaluator.getPointsAtParameters.return_value = (True, interior)
        pending = []
        with patch.object(Point, "isEqualTo", return_value=True, create=True) as equal:
            helix._prepare_refresh(spline, data, self.design, pending)
            self.assertEqual(pending, [])
            equal.return_value = False
            helix._prepare_refresh(spline, data, self.design, pending)
            self.assertEqual(pending, ["numeric"])
            self.assertIsNotNone(helix._prepare_refresh(spline, data, self.design))
        spline.replaceGeometry.assert_not_called()

    def test_unresolved_parameter_is_not_frozen_to_saved_value(self):
        data = dict(expressions={"startAngle": "ramp_start_angle"}, values={"startAngle": 1.5})
        self.units.isValidExpression = lambda *args: False
        with patch.object(helix, "_active_design", return_value=self.design):
            with self.assertRaisesRegex(helix._InvalidExpression, "ramp_start_angle"):
                helix._initial_value(data, "startAngle", "deg", "0 deg")
        with self.assertRaisesRegex(helix._InvalidExpression, "ramp_start_angle"):
            helix._prepare_refresh(Spline(self.sketch), data, self.design, [])
        self.assertEqual(data["expressions"]["startAngle"], "ramp_start_angle")

    def test_dependency_order_and_newly_dirty_peer(self):
        early, late = Mock(), Mock()
        early.timelineObject.index, late.timelineObject.index = 2, 7
        splines = {key: Mock(parentSketch=owner, entityToken=key)
                   for key, owner in (("a", early), ("b", late), ("c", late))}
        solved = []
        def prepare(spline, data, design):
            return (spline.entityToken, tuple(solved))
        def apply(design, updates):
            for key, snapshot in updates:
                self.assertEqual(snapshot, tuple(solved))
                solved.append(key)
        with patch.multiple(helix, _fixed_spline_by_token=splines.get,
                            _load_metadata=lambda s: {"schema": 1}, _prepare_refresh=prepare,
                            _apply_updates=apply, _pending_tokens=Mock(side_effect=[["c"], []])):
            helix._refresh_dependencies(Mock(findAttributes=Mock(return_value=list(splines))),
                                        ["b", "a"])
        self.assertEqual(solved, ["a", "b", "c"])

    def test_sweep_updates_newly_dirty_rail_before_loft(self):
        # Model a 40 -> 35 mm width edit. Rolling to the end between the
        # two sketches would let the loft consume an obsolete 153 mm rail.
        events = []
        timeline = types.SimpleNamespace(markerPosition=18)
        design = types.SimpleNamespace(timeline=timeline, activeEditObject=object())
        def feature(index):
            def roll(before):
                self.assertFalse(before)
                events.append(("roll", index))
                timeline.markerPosition = index + 1
                return True
            return types.SimpleNamespace(index=index, rollTo=roll)
        source = Spline(types.SimpleNamespace(timelineObject=feature(2)))
        rail = Spline(types.SimpleNamespace(timelineObject=feature(8)))
        source.entityToken, rail.entityToken = "drive", "rail"
        lookup = {"drive": source, "rail": rail}
        design.findAttributes = lambda *a: [types.SimpleNamespace(parent=s) for s in (rail, source)]
        radii = {"drive": 153, "rail": 153}
        def prepare(spline, data, design):
            target = 148 if spline == source else radii["drive"]
            if radii[spline.entityToken] != target:
                return helix._Update(spline, target, data)
        def apply(design, updates, positioned):
            self.assertTrue(positioned)
            for item in updates:
                self.assertEqual(timeline.markerPosition, item.spline.parentSketch.timelineObject.index + 1)
                radii[item.spline.entityToken] = item.target
                events.append(("solve", item.spline.entityToken))
        with patch.object(fusion, "SketchFixedSpline", Mock(cast=lambda s: s), create=True), \
                patch.multiple(helix, _fixed_spline_by_token=lookup.get, _active_sketch=lambda: None,
                               _load_metadata=lambda s: {"schema": 1}, _prepare_refresh=prepare,
                               _apply_updates=apply, _pending_tokens=lambda d: []):
            helix._refresh_dependencies(design, ["drive"])
            self.assertEqual(events, [("roll", 2), ("solve", "drive"), ("roll", 8), ("solve", "rail")])
            self.assertEqual(radii["rail"], 148)
            self.assertEqual(timeline.markerPosition, 18)
            # A token resolving into another sketch must abort and restore the marker.
            lookup["drive"] = rail
            with self.assertRaisesRegex(helix._ReplacementError, "owner changed"):
                helix._timeline_sweep(design, [(source.parentSketch, ["drive"])])
            self.assertEqual(timeline.markerPosition, 18)

    def test_point_rotation_checks_far_endpoint_when_start_is_unchanged(self):
        metadata = {"angleMode": "pointRotation", "axisToken": "axis", "startPointToken": "p",
                    "pointSignature": helix._point_signature(self.axis, self.point),
                    "expressions": {"rotation": str(math.pi/2), "axialDistance": "1"},
                    "values": {"rotation": math.pi/2, "axialDistance": 1.}}
        spline = Spline(self.sketch)
        spline.entityToken = "rail"
        helix._matches_endpoints.side_effect = lambda spline, start, end: end is None
        pending = []
        helix._prepare_refresh(spline, metadata, self.design, pending)
        self.assertEqual(pending, ["rail"])
        end = helix._matches_endpoints.call_args.args[2]
        self.assertAlmostEqual(end.y, 2)
        self.assertAlmostEqual(end.z, 2)

    def test_nonconverging_refresh_is_bounded(self):
        design = Mock(findAttributes=Mock(return_value=[object()]))
        with patch.multiple(helix, _fixed_spline_by_token=lambda token: None,
                            _pending_tokens=Mock(return_value=["cycle"])):
            with self.assertRaisesRegex(helix._ReplacementError, "did not stabilize"):
                helix._refresh_dependencies(design, ["cycle"])

    def test_numeric_modes_keep_original_interpolation(self):
        marker = object()
        helix._helix_nurbs = lambda sketch, points: marker
        self.assertIs(helix._curve_for_metadata(self.sketch, [], {"angleMode": "rotation", "heightMode": "end"}), marker)

    def test_solver_retry_is_scoped_and_restores_compute(self):
        fusion.FeatureHealthStates = types.SimpleNamespace(ErrorFeatureHealthState=2)
        self.sketch.isComputeDeferred = False
        self.sketch.healthState = 0
        spline = Spline(self.sketch)
        states = []

        def replace(curve):
            states.append(self.sketch.isComputeDeferred)
            if not self.sketch.isComputeDeferred:
                raise RuntimeError("VCS_SKETCH_SOLVING_FAILED")
            return True

        spline.replaceGeometry = replace
        with patch.object(helix, "_active_sketch", return_value=self.sketch):
            helix._replace_helix(spline, object())
            self.assertEqual(states, [False, True])
            self.assertFalse(self.sketch.isComputeDeferred)
            spline.replaceGeometry = Mock(side_effect=RuntimeError("VCS_SKETCH_SOLVING_FAILED"))
            with self.assertRaises(helix._ReplacementError):
                helix._replace_helix(spline, object())
            self.assertFalse(self.sketch.isComputeDeferred)
        with patch.object(helix, "_active_sketch", return_value=None):
            spline.replaceGeometry.reset_mock()
            with self.assertRaises(helix._ReplacementError):
                helix._replace_helix(spline, object())
            spline.replaceGeometry.assert_called_once()

    def test_stale_curve_overrides_unchanged_point_signature(self):
        end = Point(0, 3, 5)
        helix._point_by_token = lambda token: self.point if token == "start" else end
        metadata = {"angleMode": "points", "axisToken": "axis", "startPointToken": "start",
                    "endPointToken": "end", "pointSignature": helix._point_signature(self.axis, self.point, end)}
        spline = Spline(self.sketch)
        helix._matches_endpoints.return_value = False
        self.refresh(spline, metadata)
        self.assertEqual(len(spline.replacements), 1)

    def test_axial_retry_keeps_same_spline_and_requires_exact_final_solve(self):
        target, extension = object(), object()
        for final in (True, False):
            spline = Mock()
            spline.replaceGeometry.side_effect = [RuntimeError("VCS_SKETCH_SOLVING_FAILED"),
                                                 True, final]
            with patch.object(helix, "_active_sketch", return_value=None):
                if final:
                    helix._edit_helix_geometry(spline, target, lambda: extension)
                else:
                    with self.assertRaises(helix._ReplacementError):
                        helix._edit_helix_geometry(spline, target, lambda: extension)
            self.assertEqual([c.args[0] for c in spline.replaceGeometry.call_args_list],
                             [target, extension, target])
            spline.deleteMe.assert_not_called()

    def test_compute_all_queues_and_retries_without_edit_dialog(self):
        rotation = math.radians(18)
        data = {"angleMode": "pointRotation", "axisToken": "axis", "startPointToken": "p",
                "pointSignature": helix._point_signature(self.axis, self.point),
                "expressions": {helix.ROTATION_ID: str(rotation), helix.AXIAL_DISTANCE_ID: "1.3"},
                "values": {helix.ROTATION_ID: rotation, helix.AXIAL_DISTANCE_ID: 1.3}}
        self.point.x = 5
        spline = Spline(self.sketch)
        spline.entityToken = "existing"
        spline.attributes.add = lambda group, name, encoded: data.update(json.loads(encoded)) or True
        spline.replaceGeometry = Mock(side_effect=[RuntimeError("VCS_SKETCH_SOLVING_FAILED"), True, True])
        self.design.findAttributes = lambda *args: [types.SimpleNamespace(parent=spline)]
        ui = Mock(activeCommand="SelectCommand")
        execute = helix._RefreshExecuteHandler()
        idle = helix._RefreshHandler(execute)
        app = Mock()
        with patch.object(core, "Application", Mock(get=lambda: app), create=True), \
                patch.object(fusion, "SketchFixedSpline", Mock(cast=lambda x: x), create=True), \
                patch.multiple(helix, _active_design=lambda: self.design, _active_sketch=lambda: None,
                               _fixed_spline_by_token=lambda token: spline, _load_metadata=lambda s: data,
                               _ui=lambda: ui, _refresh_event=object(), _refresh_pending=False):
            helix._CommandTerminatedHandler().notify(types.SimpleNamespace(commandId="FusionComputeAllCommand"))
            app.fireCustomEvent.assert_called_once_with(helix.REFRESH_EVENT_ID)
            idle.notify(None)
            ui.commandDefinitions.itemById.return_value.execute.assert_called_once()
            spline.replaceGeometry.assert_not_called()
            args = types.SimpleNamespace(executeFailed=False)
            execute.notify(args)
            self.assertFalse(args.executeFailed)
            curves = [call.args[0] for call in spline.replaceGeometry.call_args_list]
            self.assertEqual(len(curves), 3)
            for curve, rise in zip(curves, (1.3, 1.35, 1.3)):
                self.assertAlmostEqual(curve[0].x, 5)
                self.assertAlmostEqual(curve[-1].z - curve[0].z, rise)
            self.assertIs(curves[0], curves[2])
            idle.notify(None)
            ui.commandDefinitions.itemById.return_value.execute.assert_called_once()

    def test_group_solves_once_then_verifies_before_saving(self):
        events = []
        class Sketch:
            healthState = 0
            deferred = False
            @property
            def isComputeDeferred(self):
                return self.deferred
            @isComputeDeferred.setter
            def isComputeDeferred(self, value):
                events.append("defer" if value else "solve")
                self.deferred = value
        sketch = Sketch()
        updates = []
        for name in ("a", "b"):
            spline = Spline(sketch)
            spline.replaceGeometry = lambda curve: events.append(curve) or True
            spline.attributes.add = lambda *args: events.append("save") or True
            updates.append(helix._Update(spline, name, {}, Mock()))
        helix._verify_update.side_effect = lambda s, curve: events.append("verify " + curve)
        with patch.object(helix, "_active_sketch", return_value=sketch), \
                patch.object(fusion, "FeatureHealthStates", types.SimpleNamespace(ErrorFeatureHealthState=2), create=True):
            helix._apply_updates(self.design, updates)
        self.assertEqual(events, ["defer", "a", "b", "solve", "verify a", "verify b", "save", "save"])
        for update in updates:
            update.retry.assert_not_called()

    def test_failed_batch_restores_timeline_and_does_not_save(self):
        sketch = self.sketch
        sketch.isComputeDeferred = False
        self.design.timeline = types.SimpleNamespace(markerPosition=12)
        def roll(before):
            self.assertFalse(before)
            self.design.timeline.markerPosition = 4
            return True
        sketch.timelineObject = types.SimpleNamespace(rollTo=roll)
        updates = [helix._Update(Mock(parentSketch=sketch), object(), {}) for _ in range(2)]
        updates[1].spline.replaceGeometry.return_value = False
        with patch.object(helix, "_active_sketch", return_value=None):
            with self.assertRaises(helix._ReplacementError):
                helix._apply_updates(self.design, updates)
        self.assertFalse(sketch.isComputeDeferred)
        self.assertEqual(self.design.timeline.markerPosition, 12)
        for update in updates:
            update.spline.attributes.add.assert_not_called()

    def test_group_retry_restores_exact_targets_as_a_group(self):
        self.sketch.isComputeDeferred = False
        self.sketch.healthState = 0
        a, b = Mock(parentSketch=self.sketch), Mock(parentSketch=self.sketch)
        a.replaceGeometry.side_effect = [RuntimeError("VCS_SKETCH_SOLVING_FAILED"), True, True]
        updates = [helix._Update(a, "a", {}, lambda: "extended"), helix._Update(b, "b", {})]
        with patch.object(helix, "_active_sketch", return_value=self.sketch), \
                patch.object(fusion, "FeatureHealthStates", types.SimpleNamespace(ErrorFeatureHealthState=2), create=True):
            helix._apply_updates(self.design, updates)
        self.assertEqual([c.args[0] for c in a.replaceGeometry.call_args_list], ["a", "extended", "a"])
        self.assertEqual([c.args[0] for c in b.replaceGeometry.call_args_list], ["b", "b"])
        self.assertFalse(self.sketch.isComputeDeferred)

    def test_distance_cutoff_does_not_change_curve_structure(self):
        curves = []
        for distance in (1.3, 1.32, 1.33):
            values = helix._point_rotation_values(self.sketch, self.axis, self.point,
                                                  math.radians(18), distance)
            points = helix._helix_points(self.sketch, *helix._axis_line(self.axis),
                                         values[4] / 2, *values[:4])
            curves.append(helix._interpolated_nurbs(points))
        for curve in curves:
            self.assertEqual(len(curve), 10)
        for index, controls in enumerate(zip(*curves)):
            a, b, c = controls
            self.assertEqual((a.x, a.y), (c.x, c.y))
            self.assertAlmostEqual(b.z - a.z, 0.02 * index / 9)
            self.assertAlmostEqual(c.z - a.z, 0.03 * index / 9)

    def test_failed_refresh_stops_event_loop_until_compute_all(self):
        design = Mock(isValid=True)
        execute = helix._RefreshExecuteHandler()
        idle = helix._RefreshHandler(execute)
        terminated = helix._CommandTerminatedHandler()
        app = Mock()
        ui = Mock(activeCommand="SelectCommand")
        with patch.object(core, "Application", Mock(get=lambda: app), create=True), \
                patch.multiple(helix, _active_design=lambda: design, _ui=lambda: ui,
                               _paused_designs=[], _refreshing=False, _refresh_pending=False,
                               _command_active=False, _refresh_event=object(),
                               _fixed_spline_by_token=Mock(side_effect=RuntimeError("solve failed"))):
            for attempt in range(2):
                execute.pending = (design, ["spline"])
                args = types.SimpleNamespace(executeFailed=False)
                execute.notify(args)
                self.assertTrue(args.executeFailed)
                self.assertIn("paused", args.executeFailedMessage)
                for command in ("SelectCommand", helix.REFRESH_COMMAND_ID, "Pan", "SelectCommand"):
                    terminated.notify(types.SimpleNamespace(commandId=command))
                    idle.notify(None)  # Even an already queued event must not rescan.
                design.findAttributes.assert_not_called()
                self.assertEqual(app.fireCustomEvent.call_count, attempt)
                self.assertFalse(helix._refresh_paused(Mock(isValid=True)))
                terminated.notify(types.SimpleNamespace(commandId="FusionComputeAllCommand"))
                self.assertFalse(helix._refresh_paused(design))
                self.assertEqual(app.fireCustomEvent.call_count, attempt + 1)

    def test_refresh_waits_for_select_command_and_coalesces_requests(self):
        fired = []
        app = types.SimpleNamespace(fireCustomEvent=lambda event_id: fired.append(event_id) or True)
        core.Application = types.SimpleNamespace(get=lambda: app)
        helix._refresh_event, helix._refresh_pending = object(), False
        helix._command_active, helix._refreshing = False, False
        helix._queue_refresh()
        helix._queue_refresh()
        self.assertEqual(len(fired), 1)
        helix._ui = lambda: types.SimpleNamespace(activeCommand="OtherCommand")
        helix._active_design = lambda: self.fail("must wait for Select")
        helix._RefreshHandler(helix._RefreshExecuteHandler()).notify(None)
        self.assertFalse(helix._refresh_pending)


if __name__ == "__main__":
    unittest.main()
