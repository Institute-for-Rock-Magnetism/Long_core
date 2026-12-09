"""IRM database client and workflows, against the in-memory SQLite stand-in."""

from __future__ import annotations

import pytest

from long_core_gui.domain import QueuePlan, QueueStep, SampleMetadata
from long_core_gui.domain.models import (
    DiscreteMeasurementParameters, HomingPolicy, MeasurementMode, MeasurementType, TreatmentOrder, TreatmentType,
)
from long_core_gui.infrastructure.config import ApplicationConfig, ConfigValidationError, IrmDatabaseSettings
from long_core_gui.infrastructure.irm_database import (
    REM_PROP_COLUMNS, SPECIMENS_SQL, USERS_SQL, IrmDatabaseError, open_odbc, open_simulated, simulated_rows,
    specimen_from_row,
)
from long_core_gui.services.irm_database import (
    DatabaseLog, fill_from_specimen, rem_prop_rows, specimen_matches, specimen_to_sample,
)


def test_queries_match_the_labview_vis():
    # get_usernames.vi: Select Data on irm_users (column user in LabVIEW, IRM_user in irm_dbview).
    assert USERS_SQL == "SELECT * FROM `irm_users`"
    # get_specimens.vi string constant, with the owner as a parameter.
    assert SPECIMENS_SQL.startswith("SELECT IRM_Specimens.* FROM `IRM_Specimens` WHERE IRM_Specimens.`Specimen_owner` LIKE")
    assert REM_PROP_COLUMNS[:4] == ("SpecOwner", "SpecID", "Date", "Time")
    assert REM_PROP_COLUMNS[-2:] == ("Meas Code", "Meas Type")
    assert len(REM_PROP_COLUMNS) == 32


def test_users_and_specimens_by_owner_prefix():
    db = open_simulated()
    assert db.users() == ["demo", "demo_student", "teaching"]
    ids = [s.specimen_id for s in db.specimens("teach")]
    assert ids == ["TS-01"]
    # LIKE 'demo%' also matches demo_student, as in LabVIEW; the stand-in has none for them.
    demo = db.specimens("demo")
    assert [s.specimen_id for s in demo] == ["BX-101", "BX-102", "BX-201", "LC-A01", "LC-A02", "LC-A03"]
    bx = demo[0]
    assert (bx.batch_id, bx.azimuth_deg, bx.plunge_deg, bx.mass_g, bx.volume_cc) == ("FLOW-1", 125.0, 30.0, 23.4, 10.6)
    assert db.specimens("de%mo") == db.specimens("demo")  # a typed % cannot widen the match
    with pytest.raises(IrmDatabaseError):
        db.specimens("  ")
    db.close()
    with pytest.raises(IrmDatabaseError):
        db.users()


def test_users_column_is_found_in_either_schema():
    import sqlite3
    from long_core_gui.infrastructure.irm_database import IrmDatabase

    for column, extra in (("user", ""), ("IRM_user", ", `Key` INT, `Last_name` TEXT")):  # LabVIEW, irm_dbview
        connection = sqlite3.connect(":memory:")
        connection.execute(f"CREATE TABLE irm_users (`{column}` TEXT{extra})")
        connection.executemany(f"INSERT INTO irm_users (`{column}`) VALUES (?)", [("b",), ("A",), ("",)])
        assert IrmDatabase(connection, "t").users() == ["A", "b"]
    connection = sqlite3.connect(":memory:")
    connection.execute("CREATE TABLE irm_users (`Key` INT)")
    with pytest.raises(IrmDatabaseError, match="no login column"):
        IrmDatabase(connection, "t").users()


def test_irm_dbview_specimen_columns():
    columns = ["Key", "Specimen_ID", "Specimen_owner", "Specimen_description", "Specimen_azimuth", "Specimen_plunge",
               "Specimen_volume", "Specimen_mass[g]", "Expedition", "Locality", "Site", "Sample", "Z_coordinate",
               "Batch_ID", "synthetic_material", "mineral", "Specimen_length[cm]", "Specimen_area[cm2]"]
    row = [7, "U1", "someone", "u-channel", 12.0, 90.0, 30.0, 41.5, None, None, None, "S1", None, "B1", None, None, 148.0, 4.0]
    s = specimen_from_row(columns, row)
    assert (s.specimen_id, s.owner, s.description, s.batch_id, s.key) == ("U1", "someone", "u-channel", "B1", "7")
    assert (s.azimuth_deg, s.plunge_deg, s.mass_g, s.volume_cc, s.length_cm) == (12.0, 90.0, 41.5, 30.0, 148.0)


def test_specimen_columns_matched_by_name_and_nulls_kept_unset():
    specimen = specimen_from_row(
        ["SpecID", "Description", "Specimen_owner", "Batch", "Azimuth", "Plunge", "Mass", "Volume", "Key"],
        ["S1", "cube", "demo", "B7", "12.5", None, "", 9.9, 42],
    )
    assert (specimen.specimen_id, specimen.owner, specimen.batch_id, specimen.key) == ("S1", "demo", "B7", "42")
    assert specimen.azimuth_deg == 12.5 and specimen.plunge_deg is None and specimen.mass_g is None


def test_filters_and_specimen_to_sample():
    specimens = open_simulated().specimens("demo")
    assert [s.specimen_id for s in specimens if specimen_matches(s, "flow", "FLOW-1")] == ["BX-101", "BX-102"]
    assert [s.specimen_id for s in specimens if specimen_matches(s, "a02")] == ["LC-A02"]
    sample, notes = specimen_to_sample(specimens[0])
    assert notes == []
    assert (sample.sample_id, sample.collection, sample.owner, sample.azimuth_deg, sample.plunge_deg) == (
        "BX-101", "FLOW-1", "demo", 125.0, 30.0)
    assert (sample.mass_g, sample.volume_cc, sample.length_cm) == (23.4, 10.6, 2.2)
    assert "Site azimuth 210" in sample.notes
    filled = fill_from_specimen(SampleMetadata(sample_id="BX-101", notes="mine"), specimens[0])
    assert filled.sample_id == "BX-101" and filled.mass_g == 23.4


def test_sample_metadata_new_fields_round_trip_and_stay_optional():
    plain = SampleMetadata(sample_id="A")
    assert "mass_g" not in plain.to_dict()  # earlier builds can still read the workspace
    rich = SampleMetadata(sample_id="A", mass_g=2.0, length_cm=150.0, owner="demo")
    assert SampleMetadata.from_dict(rich.to_dict()) == rich


def _run(sample: SampleMetadata):
    def step(treatment, value):
        return QueueStep(
            sample=sample, measurement_type=MeasurementType.MAGNETIC_MOMENT, treatment_type=treatment,
            treatment_order=TreatmentOrder.BEFORE_MEASUREMENT, measurement_mode=MeasurementMode.DISCRETE,
            treatment_value=value, discrete=DiscreteMeasurementParameters(positions_mm=(0.0,)),
        )
    plan = QueuePlan((step(TreatmentType.NONE, None), step(TreatmentType.DEGAUSS_XYZ, 10.0)), HomingPolicy.EVERY_RUN)
    run = {"run_id": "abc123def", "plan": plan.to_dict()}
    results = []
    for sequence, scale in ((5, 1.0), (12, 0.5)):
        for reading in (1, 2):
            results.append({
                "run_id": "abc123def", "daq_type": "Sample", "sample_id": sample.sample_id, "sequence": sequence,
                "position_mm": 0.0, "reading": reading, "x": 2.0 * scale, "y": 0.0, "z": (1.0 + reading) * scale,
                "timestamp": "2026-12-08T15:00:00+00:00",
            })
        results.append({"run_id": "abc123def", "daq_type": "Background", "sample_id": "background", "sequence": sequence,
                        "x": 9, "y": 9, "z": 9})
    return run, results


def test_rem_prop_rows_average_readings_and_follow_treatments():
    sample = SampleMetadata(sample_id="BX-101", owner="demo", mass_g=20.0, azimuth_deg=90.0, plunge_deg=0.0)
    run, results = _run(sample)
    rows = rem_prop_rows(run, results, IrmDatabaseSettings())
    assert [r.values["Meas Type"] for r in rows] == ["NRM", "AF"]
    first, second = rows[0].values, rows[1].values
    assert (first["Mx"], first["My"], first["Mz"], first["N meas"]) == (2.0, 0.0, 2.5, 2)
    assert first["SpecOwner"] == "demo" and first["Tmax or AF max"] is None and second["Tmax or AF max"] == 10.0
    # Specimen +X points east (azimuth 90, plunge 0): geographic east carries Mx.
    assert first["M_E"] == pytest.approx(2.0) and abs(first["M_N"]) < 1e-9
    assert first["Dec"] == pytest.approx(90.0)
    assert first["J (Am2/kg or A/m)"] == pytest.approx(first["Moment"] / 0.02) and first["norm area or mass"] == "mass"
    assert first["Date"] and first["Inst Code"] == "2G long core"
    assert len({r.key for r in rows}) == 2


def test_insert_writes_all_rows_and_log_tracks_keys(tmp_path):
    db = open_simulated()
    run, results = _run(SampleMetadata(sample_id="LC-A01", owner="demo"))
    rows = rem_prop_rows(run, results, IrmDatabaseSettings())
    assert db.insert_rows("rem_prop", [r.values for r in rows]) == 2
    stored = simulated_rows(db)
    assert [row["SpecID"] for row in stored] == ["LC-A01", "LC-A01"]
    with pytest.raises(IrmDatabaseError):
        db.insert_rows("rem_prop; DROP TABLE x", [rows[0].values])
    with pytest.raises(IrmDatabaseError):
        db.insert_rows("no_such_table", [rows[0].values])
    assert len(simulated_rows(db)) == 2
    log = DatabaseLog(tmp_path)
    log.record(run_id="abc", table="rem_prop", target="simulated", keys=[r.key for r in rows], ok=True)
    log.record(run_id="abc", table="rem_prop", target="simulated", keys=["x"], ok=False, error="boom")
    assert DatabaseLog(tmp_path).written_keys() == {r.key for r in rows}
    # Practice writes never mark a row as written to the real database.
    assert DatabaseLog(tmp_path).written_keys("simulated") == {r.key for r in rows}
    assert DatabaseLog(tmp_path).written_keys("IRM database (DSN=irmdb)") == set()


def test_practice_database_file_keeps_rows_between_sessions(tmp_path):
    path = str(tmp_path / "practice.sqlite")
    db = open_simulated(path)
    run, results = _run(SampleMetadata(sample_id="LC-A01"))
    db.insert_rows("rem_prop", [r.values for r in rem_prop_rows(run, results, IrmDatabaseSettings())])
    db.close()
    again = open_simulated(path)
    assert len(simulated_rows(again)) == 2
    assert again.users() == ["demo", "demo_student", "teaching"]  # seeded once, not twice
    again.close()


def test_settings_reject_passwords_and_stay_out_of_default_config():
    with pytest.raises(ConfigValidationError):
        IrmDatabaseSettings(connection_string="DSN=irmdb;PWD=secret")
    with pytest.raises(ConfigValidationError):
        IrmDatabaseSettings(results_table="rem prop")
    assert "irm_database" not in ApplicationConfig().to_dict()
    config = ApplicationConfig(irm_database=IrmDatabaseSettings(writes_enabled=True))
    assert ApplicationConfig.from_dict(config.to_dict()) == config


def test_odbc_without_pyodbc_explains_how_to_install(monkeypatch):
    import builtins
    real_import = builtins.__import__

    def no_pyodbc(name, *args, **kwargs):
        if name == "pyodbc":
            raise ImportError("no pyodbc")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", no_pyodbc)
    with pytest.raises(IrmDatabaseError, match="pip install pyodbc"):
        open_odbc(IrmDatabaseSettings(), "pw")


def test_login_without_access_to_the_database_says_which_it_can_open(monkeypatch):
    import sys
    import types

    from long_core_gui.infrastructure.irm_database import IrmDatabaseError, open_odbc
    from long_core_gui.ui.database_session import sign_in_problem

    attempts = []

    class Cursor:
        def execute(self, sql):
            assert sql == "SHOW DATABASES"  # read-only

        def fetchall(self):
            return [("information_schema",), ("irm_production",), ("performance_schema",)]

    class Connection:
        def cursor(self):
            return Cursor()

        def close(self):
            attempts.append("closed")

    def connect(text, timeout, autocommit):
        attempts.append(text)
        if not text.endswith("DATABASE="):
            raise RuntimeError(
                "('HY000', \"[MySQL][ODBC 26.10(w) Driver]Access denied for user 'Yiming_Z'@'%' "
                "to database 'irm_dbview' (1044) (SQLDriverConnect)\")"
            )
        return Connection()

    fake = types.ModuleType("pyodbc")
    fake.connect = connect
    monkeypatch.setitem(sys.modules, "pyodbc", fake)

    with pytest.raises(IrmDatabaseError) as raised:
        open_odbc(IrmDatabaseSettings(user="Yiming_Z"), "pa;ss}word")
    message = str(raised.value)
    assert "Databases this login can open: irm_production." in message
    assert "pa;ss}word" not in message
    assert attempts[1].endswith(";DATABASE=") and attempts[-1] == "closed"
    plain = sign_in_problem(message)
    assert plain == (
        "your user name and password were accepted, but this login cannot open 'irm_dbview'. "
        "It can open: irm_production. To use one, add ;DATABASE=<name> to the connection"
        " in Database > Connection settings."
    )
