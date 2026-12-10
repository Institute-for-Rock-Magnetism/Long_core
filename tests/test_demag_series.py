"""Demagnetization series for the Results view: pure Python, simulation only."""

from __future__ import annotations

from math import sqrt

import pytest

from long_core_gui.domain import ActionBuilder, QueuePlan, QueueStep, SampleMetadata, VectorMeasurementResult
from long_core_gui.domain.calculations import calculate_coordinate_results
from long_core_gui.domain.models import (
    ContinuousMeasurementParameters, DiscreteMeasurementParameters, HomingPolicy, MeasurementMode, MeasurementType,
    TreatmentOrder, TreatmentType,
)
from long_core_gui.infrastructure.config import IrmDatabaseSettings
from long_core_gui.services.demag_series import (
    GEOGRAPHIC, NO_BEDDING, NO_DATA, NO_ORIENTATION, SPECIMEN, TILT_CORRECTED, ZIJDERVELD_AXES, SeriesBuilder,
    Treatment, build_series, equal_area_xy, measurement_treatments, schmidt_net, zijderveld_points,
)
from long_core_gui.services.irm_database import rem_prop_rows

RUN = "run0001"


def step(sample, treatment=TreatmentType.NONE, value=None, *, positions=(0.0,), order=TreatmentOrder.BEFORE_MEASUREMENT,
         measurement=MeasurementType.MAGNETIC_MOMENT, continuous=None):
    if measurement is MeasurementType.NONE:
        return QueueStep(sample=sample, measurement_type=measurement, treatment_type=treatment,
                         treatment_order=order, treatment_value=value)
    if continuous is not None:
        return QueueStep(sample=sample, measurement_type=measurement, treatment_type=treatment, treatment_order=order,
                         measurement_mode=MeasurementMode.CONTINUOUS, treatment_value=value, continuous=continuous)
    return QueueStep(sample=sample, measurement_type=measurement, treatment_type=treatment, treatment_order=order,
                     measurement_mode=MeasurementMode.DISCRETE, treatment_value=value,
                     discrete=DiscreteMeasurementParameters(positions_mm=positions))


def reading(sample_id, sequence, x, y, z, *, position=0.0, n=1, run_id=RUN, daq="Sample", instrument="SQUID"):
    return {"run_id": run_id, "sample_id": sample_id, "daq_type": daq, "instrument": instrument,
            "sequence": sequence, "position_mm": position, "reading": n, "x": x, "y": y, "z": z,
            "timestamp": f"2026-12-09T10:00:{sequence:02d}+00:00"}


def plan_of(*steps):
    return QueuePlan(tuple(steps), HomingPolicy.EVERY_QUEUE)


def test_readings_of_one_action_and_position_are_averaged():
    sample = SampleMetadata(sample_id="A")
    results = [reading("A", 5, 1.0, 2.0, 3.0, n=1), reading("A", 5, 3.0, 4.0, 5.0, n=2),
               reading("background", 4, 9, 9, 9, daq="Background")]
    series = build_series(results, {RUN: plan_of(step(sample))})
    assert list(series) == ["A"]
    only = series["A"].positions[0].steps[0]
    assert (only.specimen.x, only.specimen.y, only.specimen.z, only.n) == (2.0, 3.0, 4.0, 2)
    assert series["A"].reading_count == 2


def test_nth_measurement_maps_to_nth_measuring_step_with_units():
    sample = SampleMetadata(sample_id="A")
    plan = plan_of(step(sample), step(sample, TreatmentType.DEGAUSS_XYZ, 10.0),
                   step(sample, TreatmentType.FURNACE, 300.0), step(sample, TreatmentType.IRM, 1000.0),
                   step(sample, TreatmentType.ARM_AXIAL, 0.5))
    results = [reading("A", seq, 1.0, 0.0, 0.0) for seq in (5, 12, 19, 26, 33)]
    position = build_series(results, {RUN: plan})["A"].positions[0]
    assert [s.treatment.label for s in position.steps] == ["NRM", "AF 10 mT", "TH 300 °C", "IRM 1000 Oe", "ARM 0.5 G"]
    assert [s.number for s in position.steps] == [1, 2, 3, 4, 5]
    assert position.steps[1].treatment.value_text == "10"


def test_after_measurement_treatment_is_shown_on_the_next_measurement():
    sample = SampleMetadata(sample_id="A")
    after = TreatmentOrder.AFTER_MEASUREMENT
    steps = [step(sample, TreatmentType.DEGAUSS_XYZ, 10.0, order=after),
             step(sample, TreatmentType.DEGAUSS_XYZ, 20.0, order=after),
             step(sample, TreatmentType.IRM, 500.0, measurement=MeasurementType.NONE),
             step(sample)]
    assert [t.label for t in measurement_treatments(steps)] == ["NRM", "AF 10 mT", "IRM 500 Oe"]


def test_m_over_m0_relative_to_first_step_at_each_position():
    sample = SampleMetadata(sample_id="A")
    plan = plan_of(step(sample, positions=(0.0, 10.0)), step(sample, TreatmentType.DEGAUSS_XYZ, 20.0, positions=(0.0, 10.0)))
    results = [reading("A", 5, 4.0, 0, 0, position=0.0), reading("A", 5, 0, 8.0, 0, position=10.0),
               reading("A", 12, 1.0, 0, 0, position=0.0), reading("A", 12, 0, 6.0, 0, position=10.0)]
    series = build_series(results, {RUN: plan})["A"]
    assert [p.label for p in series.positions] == ["0 mm", "10 mm"]
    assert [s.m_over_m0 for s in series.position(0.0).steps] == [1.0, 0.25]
    assert [s.m_over_m0 for s in series.position(10.0).steps] == [1.0, 0.75]
    mean = series.mean_series()
    assert mean.label == "Mean of 2 positions"
    assert (mean.steps[0].specimen.x, mean.steps[0].specimen.y, mean.steps[0].n) == (2.0, 4.0, 2)
    assert mean.steps[1].m_over_m0 == pytest.approx(sqrt(0.5**2 + 3**2) / sqrt(2**2 + 4**2))


@pytest.mark.parametrize("metadata, geographic, tilt", [
    (SampleMetadata(sample_id="A"), NO_ORIENTATION, NO_ORIENTATION),
    (SampleMetadata(sample_id="A", azimuth_deg=40.0, plunge_deg=20.0), None, NO_BEDDING),
    (SampleMetadata(sample_id="A", azimuth_deg=40.0, plunge_deg=20.0, bedding_strike_deg=10.0, bedding_dip_deg=30.0), None, None),
])
def test_frames_present_or_absent_with_reason(metadata, geographic, tilt):
    series = build_series([reading("A", 5, 1.0, 2.0, 3.0)], {RUN: plan_of(step(metadata))})["A"]
    assert series.frame_reason(SPECIMEN) is None
    assert series.frame_reason(GEOGRAPHIC) == geographic
    assert series.frame_reason(TILT_CORRECTED) == tilt
    measured = series.positions[0].steps[0]
    expected = calculate_coordinate_results(VectorMeasurementResult(1.0, 2.0, 3.0), metadata)
    for frame in (GEOGRAPHIC, TILT_CORRECTED):
        vector, reference = measured.vector(frame), getattr(expected, frame)
        assert (vector is None) == (reference is None)
        if vector is not None:
            assert vector.declination_deg == pytest.approx(reference.declination_deg)
            assert vector.inclination_deg == pytest.approx(reference.inclination_deg)


def test_run_without_plan_has_unknown_treatment_and_no_frames():
    series = build_series([reading("A", 5, 1.0, 0.0, 0.0)])["A"]
    assert series.positions[0].steps[0].treatment.label == "Unknown treatment"
    assert series.frame_reason(GEOGRAPHIC) == NO_ORIENTATION
    assert SeriesBuilder().series("missing") is None
    assert SeriesBuilder().extend([]) is None
    empty = build_series([])
    assert empty == {}


def test_equal_area_projection():
    x, y, lower = equal_area_xy(123.0, 90.0)
    assert (x, y, lower) == (pytest.approx(0.0), pytest.approx(0.0), True)
    x, y, lower = equal_area_xy(90.0, 0.0)
    assert (x, y, lower) == (pytest.approx(1.0), pytest.approx(0.0, abs=1e-12), True)
    x, y, lower = equal_area_xy(0.0, -45.0)
    assert (x, y, lower) == (pytest.approx(0.0), pytest.approx(sqrt(1 - sqrt(0.5))), False)
    assert y == pytest.approx(0.5412, abs=1e-4)
    lines = schmidt_net(10.0)
    assert len(lines) == 8 * 2 + 16
    assert all(x * x + y * y <= 1.0 + 1e-9 for line in lines for x, y in line)


def test_zijderveld_projection_axes():
    from long_core_gui.domain import vector_properties

    horizontal, vertical = zijderveld_points(vector_properties(1.0, 2.0, 3.0))
    assert horizontal == (1.0, -2.0)  # N to the right, E down the page
    assert vertical == (1.0, -3.0)  # N to the right, Down down the page
    assert ZIJDERVELD_AXES[GEOGRAPHIC] == ("N", "S", "W, Up", "E, Down")
    assert ZIJDERVELD_AXES[SPECIMEN][0] == "+X"


def test_positions_at_one_step_and_run_progress():
    sample = SampleMetadata(sample_id="A", azimuth_deg=0.0, plunge_deg=0.0)
    plan = plan_of(step(sample, positions=(0.0, 10.0, 20.0)), step(sample, TreatmentType.DEGAUSS_XYZ, 10.0, positions=(0.0, 10.0, 20.0)))
    results = [reading("A", 5, 1.0, 0.0, 0.0, position=p) for p in (0.0, 10.0, 20.0)]
    results += [reading("A", 12, 0.0, 1.0, 1.0, position=p) for p in (0.0, 10.0)]  # aborted before 20 mm
    builder = SeriesBuilder({RUN: plan})
    builder.sync(results)
    series = builder.series("A")
    assert series.step_choices() == [(1, Treatment("NRM")), (2, Treatment("AF", 10.0, "mT", "Degauss XYZ"))]
    assert series.latest_step == 2
    found = series.positions_at_step(2)
    assert [position.position_mm for position, _ in found] == [0.0, 10.0]
    geographic = found[0][1].vector(GEOGRAPHIC)
    assert geographic.declination_deg == pytest.approx(90.0) and geographic.inclination_deg == pytest.approx(45.0)
    assert found[0][1].vector(TILT_CORRECTED) is None
    assert (builder.measured_steps("A", RUN), builder.planned_steps("A", RUN)) == (2, 2)
    assert (builder.measured_steps("A", "other"), builder.planned_steps("A", "other")) == (0, 0)


def test_ms_readings_keep_their_place_but_are_not_plotted():
    sample = SampleMetadata(sample_id="A")
    plan = plan_of(step(sample, measurement=MeasurementType.MAGNETIC_SUSCEPTIBILITY), step(sample, TreatmentType.DEGAUSS_XYZ, 5.0))
    results = [reading("A", 4, 0.1, 0.1, 0.1, instrument="MS"), reading("A", 11, 1.0, 0.0, 0.0)]
    position = build_series(results, {RUN: plan})["A"].positions[0]
    assert [(s.number, s.treatment.label) for s in position.steps] == [(1, "AF 5 mT")]


def test_continuous_readings_become_positions_along_the_core():
    sample = SampleMetadata(sample_id="A")
    params = ContinuousMeasurementParameters(sample_rate_hz=2.0, traverse_speed_mm_s=10.0, sample_samples=3)
    results = [{**reading("A", 5, float(n), 0.0, 0.0, position=None), "reading": n} for n in (1, 2, 3)]
    series = build_series(results, {RUN: plan_of(step(sample, continuous=params))})["A"]
    assert [p.position_mm for p in series.positions] == [0.0, 5.0, 10.0]
    assert series.mode == "Continuous" and series.position_unit == "mm"
    bare = ContinuousMeasurementParameters(sample_samples=3)
    series = build_series(results, {RUN: plan_of(step(sample, continuous=bare))})["A"]
    assert [p.label for p in series.positions] == ["Reading 1", "Reading 2", "Reading 3"]
    assert series.position_unit == "reading" and series.notes
    # Discrete readings without positions average into the whole sample.
    whole = build_series(results)["A"]
    assert [p.label for p in whole.positions] == ["Whole sample"] and whole.positions[0].steps[0].n == 3


def test_builder_follows_a_growing_list_and_caches_per_sample():
    sample = SampleMetadata(sample_id="A")
    builder = SeriesBuilder({RUN: plan_of(step(sample), step(sample, TreatmentType.DEGAUSS_XYZ, 10.0)).to_dict()})
    results = [reading("A", 5, 1.0, 0.0, 0.0)]
    assert builder.sync(results) is True
    first = builder.series("A")
    assert builder.series("A") is first and builder.sync(results) is False
    results.append(reading("B", 9, 0.0, 1.0, 0.0))
    builder.sync(results)
    assert builder.series("A") is first and builder.samples() == ["B", "A"]
    results.append(reading("A", 12, 0.5, 0.0, 0.0))
    builder.sync(results)
    assert len(builder.series("A").positions[0].steps) == 2 and builder.samples() == ["A", "B"]
    builder.sync(list(results[:1]))  # another list: rebuilt from scratch
    assert builder.samples() == ["A"] and len(builder.series("A").positions[0].steps) == 1


def test_many_readings_build_quickly():
    import time

    sample = SampleMetadata(sample_id="A", azimuth_deg=10.0, plunge_deg=5.0, bedding_strike_deg=0.0, bedding_dip_deg=10.0)
    positions = tuple(float(p) for p in range(0, 1500, 10))
    plan = plan_of(*(step(sample, TreatmentType.DEGAUSS_XYZ, float(v), positions=positions) for v in range(0, 50, 5)))
    results = [reading("A", seq, 1.0, 2.0, 3.0, position=p) for seq in range(10) for p in positions[:30]]
    builder = SeriesBuilder({RUN: plan})
    started = time.perf_counter()
    builder.sync(results)
    series = builder.series("A")
    series.mean_series()
    assert time.perf_counter() - started < 0.5
    assert len(series.positions) == 30 and len(series.positions[0].steps) == 10


def test_simulated_run_end_to_end_matches_rem_prop_rows():
    from long_core_gui.domain.twin import TrackGeometry
    from test_run_engine import pump_until
    from long_core_gui.services.run_engine import RunEngine

    sample = SampleMetadata(sample_id="UC-1", azimuth_deg=30.0, plunge_deg=10.0, bedding_strike_deg=90.0, bedding_dip_deg=20.0)
    plain = SampleMetadata(sample_id="UC-2")
    plan = plan_of(step(sample, positions=(0.0, 20.0)), step(plain), step(sample, TreatmentType.DEGAUSS_XYZ, 20.0, positions=(0.0, 20.0)))
    engine = RunEngine()
    records = []
    engine.measurement_ready.connect(records.append)
    engine.start(ActionBuilder().build(plan))
    pump_until(lambda: not engine.active)
    series = build_series(records, {engine.run_id: plan})
    assert list(series) == ["UC-1", "UC-2"]
    uc1 = series["UC-1"]
    # A discrete sample off the tray is read once, at the holder 1 centre (5 cm on the default tray);
    # the step's own positions_mm have no LabVIEW counterpart and are not used.
    holder_1_mm = TrackGeometry().holder_center_cm(1) * 10
    assert uc1.mode == "Discrete" and [p.position_mm for p in uc1.positions] == [holder_1_mm]
    assert [s.treatment.label for s in uc1.positions[0].steps] == ["NRM", "AF 20 mT"]
    assert all(uc1.frame_available(frame) for frame in (SPECIMEN, GEOGRAPHIC, TILT_CORRECTED))
    assert series["UC-2"].frame_reason(GEOGRAPHIC) == NO_ORIENTATION
    rows = rem_prop_rows({"run_id": engine.run_id, "plan": plan.to_dict()}, records, IrmDatabaseSettings())
    built = {(s.run_id, s.sequence, p.position_mm, sid): s
             for sid, ser in series.items() for p in ser.positions for s in p.steps}
    assert len(rows) == len(built) == 3
    for row in rows:
        values = row.values
        # The database is SI: positions in cm, moments in Am2 (1 emu = 1e-3 Am2).
        position_mm = None if values["Meas position"] is None else values["Meas position"] * 10.0
        match = built[(engine.run_id, int(row.key.split(":")[2]), position_mm, values["SpecID"])]
        assert (match.specimen.x * 1e-3, match.specimen.y * 1e-3, match.specimen.z * 1e-3) == pytest.approx(
            (values["Mx"], values["My"], values["Mz"]))
        assert match.n == values["N meas"]
        assert match.treatment.value == values["Tmax or AF max"]
        direction = match.geographic or match.specimen
        assert direction.declination_deg == pytest.approx(values["Dec"])
        assert direction.inclination_deg == pytest.approx(values["Inc"])
