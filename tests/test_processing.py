"""Hand-computed checks of the LabVIEW Data Processor chain (domain/processing.py)."""

from __future__ import annotations

from math import atan2, cos, degrees, radians, sin, sqrt

import pytest

from long_core_gui.domain.calculations import (
    calculate_coordinate_results,
    geographic_to_tilt,
    geographic_to_tilt_labview,
    rotate_vi_formation,
    rotate_vi_sample,
    specimen_to_geographic,
    specimen_to_geographic_labview,
    sphcar,
)
from long_core_gui.domain.measurement import PROCESSED_KEYS, MeasurementSettings, TrayScan
from long_core_gui.domain.models import (
    DomainValidationError,
    MeasurementMode,
    SampleMetadata,
    VectorMeasurementResult,
)
from long_core_gui.domain.processing import (
    EXTRA_PROCESSED_KEYS,
    ORIENTATION_FLIPPED,
    UNITS_MOMENT,
    UNITS_PER_VOLUME,
    process_measurement,
)


def reading(daq_type, x, y, z, t=0.0, *, position=None, bkg=None, mode="Continuous",
            sample_id="S1", subject="SAMPLE", **extra):
    record = {
        "run_id": "run", "sample_id": sample_id, "subject": subject, "measurement_mode": mode,
        "daq_type": daq_type, "background_index": bkg, "position_cm": position, "holder": None,
        "n_averaged": 1, "x": x, "y": y, "z": z, "x_std": 0.0, "y_std": 0.0, "z_std": 0.0,
        "elapsed_s": t, "timestamp": "2026-12-10T00:00:00Z",
    }
    record.update(extra)
    return record


def bkg(index, x, y, z, t, **extra):
    return reading("Background", x, y, z, t, bkg=index, sample_id=None, **extra)


def continuous_scan(points, source="hardware"):
    return TrayScan(
        tray_name="U-channel", taken_at="2026-12-10T01:00:00Z",
        measurement_mode=MeasurementMode.CONTINUOUS, sample_interval_cm=1.0, leader_cm=0.0,
        trailer_cm=0.0, daqs_to_average=1, drift_corrected=False, points=tuple(points), source=source,
    )


def approx3(values):
    return pytest.approx(tuple(values), abs=1e-12)


# --- 1. Drift ---------------------------------------------------------------

def test_drift_is_linear_between_backgrounds_and_removes_bkgnd_1():
    records = [
        bkg(1, 1.0, 2.0, 3.0, 0.0, x_meter=0.5, y_meter=0.6, z_meter=0.7),
        reading("Sample", 10.0, 10.0, 10.0, 25.0, position=0.0),
        bkg(2, 3.0, 6.0, 7.0, 100.0),
    ]
    (row,) = process_measurement(records, MeasurementSettings(drift_corrected=True))
    # drift = B1 + (B2 - B1) * 25/100
    assert (row["x_drift"], row["y_drift"], row["z_drift"]) == approx3((1.5, 3.0, 4.0))
    assert (row["x_corr"], row["y_corr"], row["z_corr"]) == approx3((8.5, 7.0, 6.0))
    assert row["drift_corrected"] is True
    assert (row["bkg1_x"], row["bkg2_z"], row["bkg2_elapsed_s"]) == (1.0, 7.0, 100.0)
    assert (row["x_meter"], row["y_meter"], row["z_meter"]) == (0.5, 0.6, 0.7)
    assert set(PROCESSED_KEYS + EXTRA_PROCESSED_KEYS) <= set(row)


def test_drift_off_subtracts_nothing_but_keeps_background_values():
    records = [bkg(1, 1.0, 2.0, 3.0, 0.0), reading("Sample", 10.0, 9.0, 8.0, 25.0, position=0.0)]
    (row,) = process_measurement(records, MeasurementSettings())
    assert (row["x_corr"], row["y_corr"], row["z_corr"]) == (10.0, 9.0, 8.0)
    assert (row["x_drift"], row["x_tray"]) == (0.0, 0.0)
    assert row["bkg1_y"] == 2.0 and row["bkg2_x"] is None and row["x_meter"] is None


def test_drift_refuses_without_bkgnd_2():
    records = [bkg(1, 0.0, 0.0, 0.0, 0.0), reading("Sample", 1.0, 1.0, 1.0, 5.0, position=0.0)]
    with pytest.raises(DomainValidationError) as info:
        process_measurement(records, MeasurementSettings(drift_corrected=True))
    assert "bkgnd_2" in info.value.errors


def test_drift_refuses_bkgnd_2_not_after_bkgnd_1():
    records = [bkg(1, 0.0, 0.0, 0.0, 50.0), reading("Sample", 1.0, 1.0, 1.0, 5.0, position=0.0),
               bkg(2, 0.0, 0.0, 0.0, 50.0)]
    with pytest.raises(DomainValidationError):
        process_measurement(records, MeasurementSettings(drift_corrected=True))


# --- 2. Tray ----------------------------------------------------------------

SCAN = [(0.0, 0.0, 0.0, 0.0), (1.0, 2.0, 4.0, 6.0), (2.0, 4.0, 8.0, 12.0)]


def test_tray_correction_interpolates_after_drift():
    records = [
        bkg(1, 0.0, 0.0, 0.0, 0.0),
        reading("Sample", 10.0, 10.0, 10.0, 50.0, position=0.25),
        bkg(2, 2.0, 2.0, 2.0, 100.0),
    ]
    settings = MeasurementSettings(drift_corrected=True, tray_corrected=True)
    (row,) = process_measurement(records, settings, tray_scan=continuous_scan(SCAN))
    assert (row["x_tray"], row["y_tray"], row["z_tray"]) == approx3((0.5, 1.0, 1.5))
    # 10 - drift 1 - tray
    assert (row["x_corr"], row["y_corr"], row["z_corr"]) == approx3((8.5, 8.0, 7.5))
    assert row["tray_corrected"] is True and row["tray_taken_at"] == "2026-12-10T01:00:00Z"


def test_tray_correction_uses_core_offset_and_exact_points():
    records = [reading("Sample", 0.0, 0.0, 0.0, position=0.75), reading("Sample", 0.0, 0.0, 0.0, position=2.0)]
    rows = process_measurement(records, MeasurementSettings(tray_corrected=True),
                               tray_scan=continuous_scan(SCAN), core_offset_cm=0.0)
    assert (rows[0]["x_tray"], rows[0]["z_tray"]) == pytest.approx((1.5, 4.5))
    assert (rows[1]["x_tray"], rows[1]["y_tray"]) == (4.0, 8.0)
    shifted = process_measurement(records[:1], MeasurementSettings(tray_corrected=True),
                                  tray_scan=continuous_scan(SCAN), core_offset_cm=0.25)
    assert shifted[0]["x_tray"] == pytest.approx(2.0)


@pytest.mark.parametrize("position", [-0.1, 2.5])
def test_tray_correction_refuses_outside_scan_span(position):
    records = [reading("Sample", 1.0, 1.0, 1.0, position=position)]
    with pytest.raises(DomainValidationError) as info:
        process_measurement(records, MeasurementSettings(tray_corrected=True), tray_scan=continuous_scan(SCAN))
    assert "tray_scan" in info.value.errors


def test_tray_correction_requires_a_scan():
    with pytest.raises(DomainValidationError) as info:
        process_measurement([reading("Sample", 1.0, 1.0, 1.0, position=0.0)], MeasurementSettings(tray_corrected=True))
    assert "tray_scan" in info.value.errors


def test_discrete_tray_scan_needs_exact_holder():
    scan = TrayScan(
        tray_name="Discrete", taken_at="t", measurement_mode=MeasurementMode.DISCRETE,
        sample_interval_cm=20.0, leader_cm=0.0, trailer_cm=0.0, daqs_to_average=1,
        drift_corrected=False, points=((5.0, 1.0, 1.0, 1.0), (25.0, 2.0, 3.0, 4.0)), source="hardware",
    )
    settings = MeasurementSettings(tray_corrected=True)
    (row,) = process_measurement([reading("Sample", 5.0, 5.0, 5.0, position=25.0, mode="Discrete")],
                                 settings, tray_scan=scan)
    assert (row["x_corr"], row["y_corr"], row["z_corr"]) == (3.0, 2.0, 1.0)
    with pytest.raises(DomainValidationError):
        process_measurement([reading("Sample", 5.0, 5.0, 5.0, position=15.0, mode="Discrete")],
                            settings, tray_scan=scan)


def test_simulated_tray_scan_refused_for_hardware_readings():
    settings = MeasurementSettings(tray_corrected=True)
    scan = continuous_scan(SCAN, source="simulated")
    with pytest.raises(DomainValidationError) as info:
        process_measurement([reading("Sample", 1.0, 1.0, 1.0, position=1.0, source="hardware")],
                            settings, tray_scan=scan)
    assert "simulated" in str(info.value)
    # unknown source (no key) and simulated readings are allowed
    assert process_measurement([reading("Sample", 1.0, 1.0, 1.0, position=1.0)], settings, tray_scan=scan)
    assert process_measurement([reading("Sample", 1.0, 1.0, 1.0, position=1.0, source="simulated")],
                               settings, tray_scan=scan)


def test_tray_scan_records_are_not_tray_corrected():
    (row,) = process_measurement([reading("Sample", 1.0, 1.0, 1.0, position=1.0, subject="TRAY", sample_id=None)],
                                 MeasurementSettings(tray_corrected=True))
    assert row["tray_corrected"] is False and row["x_corr"] == 1.0


# --- 3. Strip ---------------------------------------------------------------

def test_strip_leader_trailer():
    records = [
        reading("Leader", 1.0, 0.0, 0.0, position=-1.0),
        reading("Sample", 2.0, 0.0, 0.0, position=0.0),
        reading("Sample", 3.0, 0.0, 0.0, position=1.0),
        reading("Trailer", 4.0, 0.0, 0.0, position=2.0),
    ]
    kept = process_measurement(records, MeasurementSettings(strip_leader_trailer=True))
    assert [row["x_corr"] for row in kept] == [2.0, 3.0]
    assert len(process_measurement(records, MeasurementSettings())) == 4


# --- 4. Normalisation and directions ------------------------------------------

def test_discrete_volume_normalisation_and_flipped_orientation():
    records = [reading("Sample", 2.0, 4.0, 6.0, position=5.0, mode="Discrete")]
    (row,) = process_measurement(records, MeasurementSettings(),
                                 metadata={"volume_cc": 2.0, "orientation": ORIENTATION_FLIPPED})
    assert (row["x_intensity"], row["y_intensity"], row["z_intensity"]) == (-1.0, -2.0, 3.0)
    assert row["x_corr"] == 2.0  # the corrected moment itself is not flipped
    assert row["intensity_units"] == UNITS_PER_VOLUME and row["normaliser"] == "volume"
    assert row["intensity"] == pytest.approx(sqrt(14.0))
    assert row["dec_unrotated"] == pytest.approx(degrees(atan2(-2.0, -1.0)) + 360.0)  # 243.43
    assert row["inc_unrotated"] == pytest.approx(degrees(atan2(3.0, sqrt(5.0))))
    assert row["inc_sample"] is None and row["dec_formation"] is None


def test_continuous_normalisation_per_axis_response():
    records = [reading("Sample", 8.0, 16.0, 40.0, position=0.0)]
    (row,) = process_measurement(records, MeasurementSettings(), metadata={"area_cm2": 4.0},
                                 response_cm=(2.0, 4.0, 5.0))
    assert (row["x_intensity"], row["y_intensity"], row["z_intensity"]) == approx3((1.0, 1.0, 2.0))
    assert row["normaliser"] == "area*response"


@pytest.mark.parametrize("kwargs", [
    {"metadata": {"area_cm2": 4.0}, "response_cm": 0.0},     # VI default response 0: not commissioned
    {"metadata": {"area_cm2": 4.0}},                          # no response
    {"metadata": {"volume_cc": 8.0}, "response_cm": 7.0},     # continuous ignores volume
])
def test_intensity_stays_in_emu_without_normaliser(kwargs):
    (row,) = process_measurement([reading("Sample", 3.0, 0.0, 4.0, position=0.0)], MeasurementSettings(), **kwargs)
    assert row["intensity"] == pytest.approx(5.0)
    assert row["intensity_units"] == UNITS_MOMENT and row["normaliser"] is None


def test_sample_and_formation_directions_match_existing_rotations():
    meta = SampleMetadata(sample_id="S1", azimuth_deg=30.0, plunge_deg=-20.0,
                          bedding_strike_deg=120.0, bedding_dip_deg=25.0)
    (row,) = process_measurement([reading("Sample", 1.0, -2.0, 0.5, position=0.0)], MeasurementSettings(),
                                 metadata=meta)
    expected = calculate_coordinate_results(VectorMeasurementResult(1.0, -2.0, 0.5, "emu", "S1"), meta)
    assert row["inc_sample"] == pytest.approx(expected.geographic.inclination_deg)
    assert row["dec_sample"] == pytest.approx(expected.geographic.declination_deg)
    assert row["inc_formation"] == pytest.approx(expected.tilt_corrected.inclination_deg)
    assert row["dec_formation"] == pytest.approx(expected.tilt_corrected.declination_deg)


def test_mag_dev_shifts_geographic_and_tilt_declinations_only():
    base = {"azimuth_deg": 30.0, "plunge_deg": 10.0, "bedding_strike_deg": 200.0, "bedding_dip_deg": 15.0}
    record = [reading("Sample", 1.0, 0.3, 0.2, position=0.0)]
    (plain,) = process_measurement(record, MeasurementSettings(), metadata=base)
    (shifted,) = process_measurement(record, MeasurementSettings(), metadata={**base, "mag_dev_deg": 5.0})
    assert shifted["dec_unrotated"] == pytest.approx(plain["dec_unrotated"])
    assert shifted["dec_sample"] == pytest.approx((plain["dec_sample"] + 5.0) % 360.0)
    assert shifted["dec_formation"] == pytest.approx((plain["dec_formation"] + 5.0) % 360.0)
    assert shifted["inc_sample"] == pytest.approx(plain["inc_sample"])


# --- Rotate.vi / SPHCAR.vi formulas ----------------------------------------------

def test_rotate_vi_sample_formula_known_vectors():
    # AZ = 90, DIP = 90: identity
    for vector in ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)):
        assert rotate_vi_sample(*vector, 90.0, 90.0) == approx3(vector)
    # AZ = 90, DIP = 0: Mxr = Mz, Myr = My, Mzr = -Mx
    assert rotate_vi_sample(1.0, 0.0, 0.0, 90.0, 0.0) == approx3((0.0, 0.0, -1.0))
    assert rotate_vi_sample(0.0, 0.0, 1.0, 90.0, 0.0) == approx3((1.0, 0.0, 0.0))
    assert rotate_vi_sample(0.0, 1.0, 0.0, 90.0, 0.0) == approx3((0.0, 1.0, 0.0))
    # AZ = 180, DIP = 90: Mxr = -My, Myr = Mx (a 90 degree turn clockwise from north)
    assert rotate_vi_sample(1.0, 0.0, 0.0, 180.0, 90.0) == approx3((0.0, 1.0, 0.0))


def test_specimen_to_geographic_labview_az90_plunge0_and_agreement():
    # +X pointing east, horizontal: x -> east, y -> south, z -> down
    assert specimen_to_geographic_labview(1.0, 0.0, 0.0, 90.0, 0.0) == approx3((0.0, 1.0, 0.0))
    assert specimen_to_geographic_labview(0.0, 1.0, 0.0, 90.0, 0.0) == approx3((-1.0, 0.0, 0.0))
    assert specimen_to_geographic_labview(0.0, 0.0, 1.0, 90.0, 0.0) == approx3((0.0, 0.0, 1.0))
    vector = VectorMeasurementResult(0.3, -1.2, 0.7, "emu", "S")
    for azimuth, plunge in ((0.0, 0.0), (45.0, 30.0), (200.0, -60.0), (359.0, 90.0)):
        expected = specimen_to_geographic(vector, azimuth, plunge)
        got = specimen_to_geographic_labview(vector.x, vector.y, vector.z, azimuth, plunge)
        assert got == pytest.approx((expected.x, expected.y, expected.z), abs=1e-12)


def test_formation_rotation_untilts_down_dip_vector():
    # strike 0 (dip to the east) by 30: the down-dip line becomes horizontal east
    down_dip = (0.0, cos(radians(30.0)), sin(radians(30.0)))
    assert geographic_to_tilt_labview(*down_dip, 0.0, 30.0) == approx3((0.0, 1.0, 0.0))
    vector = VectorMeasurementResult(0.4, 0.5, -0.6, "emu", "S")
    for strike, dip in ((0.0, 0.0), (120.0, 25.0), (300.0, 90.0)):
        expected = geographic_to_tilt(vector, strike, dip)
        got = geographic_to_tilt_labview(vector.x, vector.y, vector.z, strike, dip)
        assert got == pytest.approx((expected.x, expected.y, expected.z), abs=1e-12)


def test_sphcar_and_formation_formula_quirk():
    assert sphcar(0.0, 90.0) == approx3((0.0, 1.0, 0.0))
    assert sphcar(90.0, 45.0) == approx3((0.0, 0.0, 1.0))
    # LabVIEW's third-term parenthesisation: eZ*eZ*(1-cos) is not multiplied by aZ.
    # Rodrigues would leave (0, 0, 2) unchanged about the Z axis; the VI gives (0, 0, 1) at 90 degrees.
    assert rotate_vi_formation((0.0, 0.0, 2.0), (0.0, 0.0, 1.0), 90.0) == approx3((0.0, 0.0, 1.0))


# --- Contract ---------------------------------------------------------------

def test_records_must_be_one_sample():
    records = [reading("Sample", 1.0, 0.0, 0.0, position=0.0, sample_id="A"),
               reading("Sample", 1.0, 0.0, 0.0, position=1.0, sample_id="B")]
    with pytest.raises(DomainValidationError):
        process_measurement(records, MeasurementSettings())


def test_unknown_metadata_key_rejected():
    with pytest.raises(DomainValidationError):
        process_measurement([reading("Sample", 1.0, 0.0, 0.0, position=0.0)], MeasurementSettings(),
                            metadata={"volume": 1.0})
