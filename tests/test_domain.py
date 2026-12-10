import json
import math
import unittest

from long_core_gui.domain import (
    Action,
    ActionBuilder,
    ActionOpcode,
    Axis,
    ContinuousMeasurementParameters,
    DAQType,
    DiscreteMeasurementParameters,
    DomainValidationError,
    HomingPolicy,
    MeasurementMode,
    MeasurementType,
    MoveTarget,
    QueuePlan,
    QueueStep,
    SampleMetadata,
    TreatmentOrder,
    TreatmentType,
    VectorMeasurementResult,
    calculate_coordinate_results,
    geographic_to_tilt,
    specimen_to_geographic,
    vector_properties,
)


def moment_step(
    *,
    treatment=TreatmentType.DEGAUSS_ARM_AXIAL,
    order=TreatmentOrder.BEFORE_MEASUREMENT,
):
    return QueueStep(
        sample=SampleMetadata(sample_id="CORE-001"),
        measurement_type=MeasurementType.MAGNETIC_MOMENT,
        treatment_type=treatment,
        treatment_order=order,
        measurement_mode=MeasurementMode.CONTINUOUS,
        treatment_value=20.0 if treatment not in (TreatmentType.NONE, TreatmentType.PAUSE) else None,
        continuous=ContinuousMeasurementParameters(sample_rate_hz=10.0),
    )


class ValidationTests(unittest.TestCase):
    def test_validation_errors_are_field_addressable(self):
        with self.assertRaises(DomainValidationError) as raised:
            SampleMetadata(sample_id="", azimuth_deg=360.0)
        self.assertIn("sample_id", raised.exception.errors)
        self.assertIn("azimuth_deg", raised.exception.errors)
        self.assertIn("plunge_deg", raised.exception.errors)

    def test_mode_requires_matching_parameter_model(self):
        with self.assertRaises(DomainValidationError) as raised:
            QueueStep(
                sample=SampleMetadata("A"),
                measurement_type=MeasurementType.MAGNETIC_SUSCEPTIBILITY,
                treatment_type=TreatmentType.NONE,
                treatment_order=TreatmentOrder.BEFORE_MEASUREMENT,
                measurement_mode=MeasurementMode.DISCRETE,
                continuous=ContinuousMeasurementParameters(),
            )
        self.assertIn("discrete", raised.exception.errors)
        self.assertIn("continuous", raised.exception.errors)

    def test_pause_has_its_own_duration(self):
        with self.assertRaises(DomainValidationError) as raised:
            QueueStep(
                sample=SampleMetadata("A"),
                measurement_type=MeasurementType.NONE,
                treatment_type=TreatmentType.PAUSE,
                treatment_order=TreatmentOrder.BEFORE_MEASUREMENT,
            )
        self.assertIn("pause_seconds", raised.exception.errors)

    def test_hardware_parameters_can_remain_unverified(self):
        self.assertEqual(ContinuousMeasurementParameters().to_dict()["sample_rate_hz"], None)
        self.assertEqual(DiscreteMeasurementParameters().positions_mm, ())


class SerializationTests(unittest.TestCase):
    def test_queue_plan_json_round_trip(self):
        plan = QueuePlan((moment_step(),), HomingPolicy.EVERY_QUEUE)
        encoded = json.loads(json.dumps(plan.to_dict()))
        self.assertEqual(QueuePlan.from_dict(encoded), plan)

    def test_action_round_trip(self):
        action = Action(
            ActionOpcode.SQUID_DAQ,
            sample_id="A",
            axis=Axis.XYZ,
            daq_type=DAQType.SAMPLE,
            parameters={"mode": "Continuous"},
        )
        self.assertEqual(Action.from_dict(action.to_dict()), action)

    def test_unknown_serialized_field_is_rejected(self):
        with self.assertRaises(DomainValidationError) as raised:
            SampleMetadata.from_dict({"sample_id": "A", "mystery": 1})
        self.assertIn("mystery", raised.exception.errors)


class ActionBuilderTests(unittest.TestCase):
    def test_queue_homing_treatment_daq_save_unload_and_done_are_visible(self):
        actions = ActionBuilder().build(
            QueuePlan((moment_step(),), HomingPolicy.EVERY_QUEUE)
        )
        self.assertEqual(actions[0].move_target, MoveTarget.HOME)
        self.assertEqual(actions[1].move_target, MoveTarget.LOAD)
        self.assertEqual(
            [action.opcode for action in actions[2:4]],
            [ActionOpcode.DG, ActionOpcode.ARM],
        )
        daq_types = [
            action.daq_type
            for action in actions
            if action.opcode is ActionOpcode.SQUID_DAQ
        ]
        # LabVIEW Build Measurement Array.vi: Bkgnd #1, positions, Bkgnd #2.
        self.assertEqual(
            daq_types,
            [DAQType.BACKGROUND, DAQType.LEADER, DAQType.SAMPLE, DAQType.TRAILER, DAQType.BACKGROUND],
        )
        backgrounds = [a for a in actions if a.daq_type is DAQType.BACKGROUND]
        self.assertEqual([a.parameters["background_index"] for a in backgrounds], [1, 2])
        self.assertEqual(actions[-3].opcode, ActionOpcode.SAVE)
        self.assertEqual(actions[-2].move_target, MoveTarget.UNLOAD)
        self.assertEqual(actions[-1].opcode, ActionOpcode.DONE)
        self.assertEqual(
            actions[-3].parameters["treatment_order"], "Before Measurement"
        )

    def test_after_measurement_order_and_every_run_homing(self):
        actions = ActionBuilder().build(
            QueuePlan(
                (moment_step(order=TreatmentOrder.AFTER_MEASUREMENT),),
                HomingPolicy.EVERY_RUN,
            )
        )
        self.assertEqual(actions[0].purpose, "run home")
        squid_index = next(
            index for index, action in enumerate(actions) if action.opcode is ActionOpcode.SQUID_DAQ
        )
        treatment_index = next(
            index for index, action in enumerate(actions) if action.opcode is ActionOpcode.DG
        )
        self.assertLess(squid_index, treatment_index)

    def test_susceptibility_is_refused_with_a_plain_message(self):
        # The instrument has no MS module; the enum stays for old LabVIEW queue files.
        step = QueueStep(
            sample=SampleMetadata("MS-1"),
            measurement_type=MeasurementType.MAGNETIC_SUSCEPTIBILITY,
            treatment_type=TreatmentType.NONE,
            treatment_order=TreatmentOrder.BEFORE_MEASUREMENT,
            measurement_mode=MeasurementMode.DISCRETE,
            discrete=DiscreteMeasurementParameters(positions_mm=(1.0, 2.0)),
        )
        self.assertIs(QueueStep.from_dict(step.to_dict()).measurement_type, MeasurementType.MAGNETIC_SUSCEPTIBILITY)
        with self.assertRaises(DomainValidationError) as raised:
            ActionBuilder().build(QueuePlan((step,), HomingPolicy.NEVER))
        self.assertIn("no magnetic susceptibility meter", str(raised.exception))
        self.assertIn("MS-1", str(raised.exception))


class CalculationTests(unittest.TestCase):
    def test_intensity_inclination_declination(self):
        direction = vector_properties(0.0, 3.0, 4.0)
        self.assertAlmostEqual(direction.intensity, 5.0)
        self.assertAlmostEqual(direction.inclination_deg, math.degrees(math.atan2(4, 3)))
        self.assertAlmostEqual(direction.declination_deg, 90.0)

    def test_zero_vector_direction_is_undefined(self):
        direction = vector_properties(0.0, 0.0, 0.0)
        self.assertEqual(direction.intensity, 0.0)
        self.assertIsNone(direction.inclination_deg)
        self.assertIsNone(direction.declination_deg)

    def test_specimen_rotation_and_tilt_preserve_intensity(self):
        source = VectorMeasurementResult(1.0, 2.0, 3.0)
        geographic = specimen_to_geographic(source, 90.0, 0.0)
        self.assertAlmostEqual(geographic.x, -2.0)
        self.assertAlmostEqual(geographic.y, 1.0)
        self.assertAlmostEqual(geographic.z, 3.0)
        tilted = geographic_to_tilt(geographic, 15.0, 30.0)
        self.assertAlmostEqual(
            math.sqrt(source.x**2 + source.y**2 + source.z**2),
            math.sqrt(tilted.x**2 + tilted.y**2 + tilted.z**2),
        )

    def test_full_coordinate_result_uses_available_metadata(self):
        metadata = SampleMetadata(
            "A",
            azimuth_deg=0.0,
            plunge_deg=0.0,
            bedding_strike_deg=0.0,
            bedding_dip_deg=0.0,
        )
        result = calculate_coordinate_results(VectorMeasurementResult(1, 0, 0), metadata)
        self.assertEqual(result.specimen.declination_deg, 0.0)
        self.assertEqual(result.geographic.declination_deg, 0.0)
        self.assertEqual(result.tilt_corrected.declination_deg, 0.0)


if __name__ == "__main__":
    unittest.main()


def test_track_geometry_holders_and_queue_step_cup():
    import pytest

    from long_core_gui.domain import MeasurementMode, MeasurementType, QueueStep, SampleMetadata, TreatmentOrder, TreatmentType
    from long_core_gui.domain.models import DiscreteMeasurementParameters, DomainValidationError
    from long_core_gui.domain.twin import MAX_TRAY_HOLDERS, StationKind, TrackGeometry

    g = TrackGeometry(leader_length_cm=9.0, holder_offset_cm=5.0, holder_spacing_cm=10.0)
    assert MAX_TRAY_HOLDERS == 8 and g.holder_count == 8
    # Measured from the tray reference point (LabVIEW caption; IRM database positions 5, 25, ..., 145).
    assert g.holder_centers_cm == (5.0, 15.0, 25.0, 35.0, 45.0, 55.0, 65.0, 75.0)
    # The reference position that puts a holder under the SQUID moves by one spacing per holder.
    squid = g.station(StationKind.SQUID).position_cm
    assert g.reference_for_holder(1, StationKind.SQUID) == squid - g.away_sign * 5.0
    assert abs(g.reference_for_holder(1, StationKind.SQUID) - g.reference_for_holder(2, StationKind.SQUID)) == 10.0
    edited = g.with_holders(6.5, 9.5, 8)
    assert {"holder_offset_cm", "holder_spacing_cm", "holder_count"} <= edited.calibrated
    assert TrackGeometry.from_dict(edited.to_dict()) == edited
    old = g.to_dict()
    for key in TrackGeometry.HOLDERS:
        old.pop(key)
    assert TrackGeometry.from_dict(old).holder_count == 8  # configs saved before holders still load
    for bad in ({"holder_count": 9}, {"holder_count": 0}, {"holder_spacing_cm": 0.0}, {"holder_offset_cm": 60.0, "holder_spacing_cm": 10.0}):
        with pytest.raises(ValueError):
            TrackGeometry(**bad)

    def step(holder, mode=MeasurementMode.DISCRETE):
        return QueueStep(
            SampleMetadata("S1"), MeasurementType.MAGNETIC_MOMENT, TreatmentType.NONE, TreatmentOrder.AFTER_MEASUREMENT,
            measurement_mode=mode, discrete=DiscreteMeasurementParameters((0.0,)) if mode is MeasurementMode.DISCRETE else None,
            holder=holder,
        )

    assert step(3).holder == 3
    assert QueueStep.from_dict(step(3).to_dict()).holder == 3
    legacy = step(None).to_dict()
    legacy.pop("holder")
    assert QueueStep.from_dict(legacy).holder is None
    for bad in (0, 9, True, "2"):
        with pytest.raises(DomainValidationError):
            step(bad)
