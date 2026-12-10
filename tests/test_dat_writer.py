"""LabVIEW Long Core .DAT writer (Long Core Header Writer.vi / Long Core Data Writer.vi)."""

from __future__ import annotations

import pytest

from long_core_gui.domain.measurement import PROCESSED_KEYS, READING_KEYS
from long_core_gui.domain.models import TreatmentType
from long_core_gui.services.dat_writer import (
    COLUMN_FORMATS, DAT_COLUMNS, DAT_MISSING, ROW_KEYS, dat_header, dat_line, dat_values, format_dat,
    labview_e, treatment_columns, write_dat,
)

# Long Core Header Writer.vi header string constants, in heap order (97 names).
LABVIEW_HEADER = (
    "Sample ID\tTime Stamp\tRun #\tTray #\tPosition\tSample Timestamp\tTray Timestamp\tArea\tVolume\tDepth\t"
    "Inclination: Unrotated\tInclination: Sample Rotated\tInclination: Formation Rotated\t"
    "Declination: Unrotated\tDeclination: Sample Rotated\tDeclination: Formation Rotated\tIntensity\t"
    "Sample Azimiuth\tSample Dip\tFormation Dip Azimuth\tFormation Dip\tMag Dev\t"
    "X intensity\tX meter\tX mean\tX corr\tX std dev\tY intensity\tY meter\tY mean\tY corr\tY std dev\t"
    "Z intensity\tZ meter\tZ mean\tZ corr\tZ std dev\t# MM averaged\tX drift\tY drift\tZ drift\tMM drift time\t"
    "X bkg #1\tX bkg #2\tY bkg #1\tY bkg #2\tZ bkg #1\tZ bkg #2\tBkg #1 time\tBkg #2 time\t"
    "MS mean\tMS corr\tMS std dev\t# MS averaged\tMS drift\tMS drift time\tMS bkg #1\tMS bkg #2\t"
    "MS bkg #1 time\tMS bkg #2 time\tMS range\tMS unit\tTreatment Type\tAF Y\tAF X\tAF Z\tARM Gauss\tARM axis\t"
    "IRM Gauss\tTemp C\tOffline Comment\tMeas. type\tData type\tOrientation\tLeader length\tTrailer length\t"
    "Settling time\tDrift corrected\tTray corrected\tX calib\tY calib\tZ calib\tX responce\tY responce\t"
    "Z responce\tX filter\tY filter\tZ filter\tX range\tY range\tZ range\tX slew\tY slew\tZ slew\t"
    "X feedback\tY feedback\tZ feedback\r\n"
)


def processed_row(daq_type="Sample", position=0.5, **extra):
    row = {key: None for key in READING_KEYS + PROCESSED_KEYS}
    row.update({
        "run_id": "r1", "sample_id": "UC-1", "subject": "SAMPLE", "measurement_mode": "Continuous",
        "daq_type": daq_type, "position_cm": position, "n_averaged": 3,
        "x": 1.25e-5, "y": -2.5e-6, "z": 3.0e-7, "x_std": 1.0e-8, "y_std": 2.0e-8, "z_std": 0.0,
        "elapsed_s": 12.3456, "timestamp": "2009-02-19T15:04:05",
        "x_meter": 1.0e-9, "y_meter": 2.0e-9, "z_meter": 3.0e-9,
        "bkg1_x": 4.0e-9, "bkg1_y": 5.0e-9, "bkg1_z": 6.0e-9, "bkg1_elapsed_s": 1.0,
        "x_drift": 1.0e-10, "y_drift": 0.0, "z_drift": 0.0, "x_tray": 0.0, "y_tray": 0.0, "z_tray": 0.0,
        "x_corr": 1.2e-5, "y_corr": -2.5e-6, "z_corr": 3.0e-7,
        "drift_corrected": True, "tray_corrected": False, "tray_taken_at": "2009-02-18T14:56:24",
        "intensity": 3.5e-6, "inc_unrotated": 1.234, "dec_unrotated": 348.2,
    })
    row.update(extra)
    return row


SQUID_2009 = {  # reconstructions/sample_handler/SITE_SETUP_VALUES.md lines 68-70
    "X calib": 2.46e-5, "Y calib": 2.39e-5, "Z calib": 1.75e-5,
    "X responce": 7.44, "Y responce": 7.18, "Z responce": 7.77,
    "X filter": "1 Hz", "X range": "1 x", "X slew": "Slow", "X feedback": "Close",
}


def test_columns_match_the_labview_header_writer():
    assert len(DAT_COLUMNS) == 97 and len(set(DAT_COLUMNS)) == 97
    assert dat_header() == LABVIEW_HEADER
    assert set(COLUMN_FORMATS) == set(DAT_COLUMNS)
    assert set(ROW_KEYS) <= set(DAT_COLUMNS)
    # Every row key the writer reads is in the processing contract (except the per-axis
    # uncorrected intensity, which processing does not provide yet).
    contract = set(READING_KEYS + PROCESSED_KEYS)
    assert {k for k in ROW_KEYS.values() if not k.endswith("_intensity")} <= contract


def test_labview_number_formats():
    assert labview_e(2.46e-5, 2) == "2.46E-5"
    assert labview_e(-123.4, 4) == "-1.2340E+2"
    assert labview_e(0.0, 2) == "0.00E+0"


def test_one_row_formats_like_the_data_writer():
    context = {"Run #": 3, "Area": 3.42, "Leader length": 15, "Trailer length": 15, "Settling time": 2,
               "Orientation": "Normal", **SQUID_2009, **treatment_columns(TreatmentType.DEGAUSS_XYZ, 20.0)}
    values = dat_values(processed_row(), context)
    assert values["Sample ID"] == "UC-1"
    assert values["Time Stamp"] == "2009-02-19 15:04:05"
    assert values["Run #"] == "3" and values["Tray #"] == DAT_MISSING
    assert values["Position"] == "0.5"
    assert values["Tray Timestamp"] == "2009-02-18 14:56:24"
    assert values["Area"] == "3.42" and values["Volume"] == DAT_MISSING
    assert values["Inclination: Unrotated"] == "1.23" and values["Declination: Unrotated"] == "348.20"
    assert values["Inclination: Sample Rotated"] == DAT_MISSING
    assert values["Intensity"] == "3.5000E-6"
    assert (values["X mean"], values["X corr"], values["X meter"]) == ("1.2500E-5", "1.2000E-5", "1.0000E-9")
    assert values["Y corr"] == "-2.5000E-6" and values["Z std dev"] == "0.0000E+0"
    assert values["X intensity"] == DAT_MISSING
    assert values["# MM averaged"] == "3" and values["X drift"] == "1.0000E-10"
    assert values["MM drift time"] == "12346" and values["Bkg #1 time"] == "1000"
    assert values["X bkg #1"] == "4.0000E-9" and values["X bkg #2"] == DAT_MISSING
    assert values["MS mean"] == DAT_MISSING
    assert values["Treatment Type"] == "Degauss X, Y, & Z"
    assert (values["AF Y"], values["AF X"], values["AF Z"]) == ("20", "20", "20")
    assert (values["ARM Gauss"], values["ARM axis"], values["IRM Gauss"]) == (DAT_MISSING,) * 3
    assert values["Meas. type"] == "SAMPLE/CONTINUOUS" and values["Data type"] == "SAMPLE"
    assert values["Orientation"] == "Normal +X +Y"
    assert (values["Leader length"], values["Trailer length"], values["Settling time"]) == ("15.0", "15.0", "2.0")
    assert (values["Drift corrected"], values["Tray corrected"]) == ("YES", "NO")
    assert (values["X calib"], values["Y calib"], values["Z calib"]) == ("2.46E-5", "2.39E-5", "1.75E-5")
    assert (values["X responce"], values["X filter"], values["X range"], values["X slew"]) == ("7.44", "1 Hz", "1 x", "Slow")
    assert values["X feedback"] == "Close" and values["Y filter"] == DAT_MISSING


def test_rows_win_over_context_and_text_cannot_break_columns():
    line = dat_line(processed_row(sample_id="A\tB"), {"Sample ID": "ignored", "Offline Comment": "two\r\nlines"})
    assert line.endswith("\r\n") and line.count("\t") == len(DAT_COLUMNS) - 1
    values = line.rstrip("\r\n").split("\t")
    assert values[0] == "A B"
    assert values[DAT_COLUMNS.index("Offline Comment")] == "two lines"
    with pytest.raises(ValueError, match="unknown .DAT columns"):
        dat_values(processed_row(), {"Not a column": 1})


def test_treatment_blocks():
    arm = treatment_columns(TreatmentType.DEGAUSS_ARM_TRANSVERSE, 100.0, bias_gauss=0.5)
    assert arm["Treatment Type"] == "Degauss X, Y, & Z - ARM transverse"
    assert (arm["AF X"], arm["AF Z"], arm["ARM Gauss"], arm["ARM axis"]) == (100.0, 100.0, 0.5, "TRANS")
    xy = treatment_columns(TreatmentType.DEGAUSS_XY, 10.0)
    assert xy["AF X"] == xy["AF Y"] == 10.0 and "AF Z" not in xy
    assert treatment_columns(TreatmentType.FURNACE, 300.0)["Temp C"] == 300.0
    assert treatment_columns("IRM", 1000.0) == {"Treatment Type": "IRM", "Offline Comment": None, "IRM Gauss": 1000.0}
    pause = treatment_columns(TreatmentType.PAUSE, offline="IRM", comment="pulse 1 T")
    assert (pause["Treatment Type"], pause["Offline Comment"]) == ("Offline IRM", "pulse 1 T")
    assert treatment_columns(None)["Treatment Type"] == "None"


def test_file_skips_backgrounds_and_optionally_leader_trailer():
    rows = [
        processed_row("Background", None, background_index=1, sample_id=None),
        processed_row("Leader", -0.5), processed_row("Sample", 0.0), processed_row("Trailer", 27.5),
    ]
    text = format_dat(rows)
    lines = text.split("\r\n")
    assert lines[0] + "\r\n" == LABVIEW_HEADER and lines[-1] == ""
    data = [line.split("\t") for line in lines[1:-1]]
    position, kind = DAT_COLUMNS.index("Position"), DAT_COLUMNS.index("Data type")
    assert [(d[position], d[kind]) for d in data] == [("-0.5", "LEADER"), ("0.0", "SAMPLE"), ("27.5", "TRAILER")]
    only_samples = format_dat(rows, save_leader_trailer=False, header=False).split("\r\n")
    assert len(only_samples) == 2 and only_samples[0].split("\t")[kind] == "SAMPLE"


def test_column_subset_and_per_row_context():
    rows = [processed_row(position=0.0), processed_row(position=1.0, sample_id="UC-2")]
    text = format_dat(rows, lambda row: {"Run #": 1 if row["sample_id"] == "UC-1" else 2},
                      columns=("Sample ID", "Run #", "Position", "X corr"))
    assert text == ("Sample ID\tRun #\tPosition\tX corr\r\n"
                    "UC-1\t1\t0.0\t1.2000E-5\r\n"
                    "UC-2\t2\t1.0\t1.2000E-5\r\n")
    with pytest.raises(ValueError):
        dat_header(("Position", "Nope"))


def test_write_dat_appends_without_a_second_header(tmp_path):
    path = tmp_path / "runs" / "UC-1.DAT"
    write_dat(path, [processed_row(position=0.0)], {"Run #": 1})
    write_dat(path, [processed_row(position=0.5)], {"Run #": 1}, append=True)
    raw = path.read_bytes()
    assert raw.startswith(LABVIEW_HEADER.encode("ascii"))
    assert raw.count(b"Sample ID\t") == 1 and raw.count(b"\r\n") == 3 and b"\r\r\n" not in raw
    write_dat(path, [processed_row(position=1.0)])  # a fresh write replaces the file
    assert path.read_bytes().count(b"\r\n") == 2


def test_tray_and_discrete_meas_types():
    tray = dat_values(processed_row(subject="TRAY", measurement_mode="Discrete", sample_id=None, holder=1))
    assert tray["Meas. type"] == "TRAY/DISCRETE" and tray["Sample ID"] == DAT_MISSING
