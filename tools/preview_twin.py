"""Generate deterministic offscreen previews of the Instrument Twin page.

Run: python tools/preview_twin.py --output .shots
Publishes directly into InstrumentStateStore (no run engine, no serial ports).
"""

from __future__ import annotations

import argparse
import logging
import os
from pathlib import Path
import sys
import tempfile

os.environ["QT_QPA_PLATFORM"] = "offscreen"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import QApplication

from long_core_gui.domain.twin import (
    CoilState,
    Provenance,
    QueueProgress,
    SquidAxisState,
    SquidState,
    StationKind,
    TrackGeometry,
    TrackSample,
    cm_to_steps,
)
from long_core_gui.infrastructure import ApplicationConfig
from long_core_gui.services import WorkspaceRepository
from long_core_gui.services.twin_feed import InstrumentStateStore
from long_core_gui.ui.main_window import MainWindow
from long_core_gui.ui.theme import APP_STYLE


def populate_idle_fixture(store: InstrumentStateStore) -> float:
    """(a) Idle-at-home uncalibrated, no data."""
    store.set_geometry(TrackGeometry())
    for subsystem in ("TRACK", "SQUID", "COILS", "QUEUE"):
        store.clear(subsystem)
    return 1000.0


def populate_mid_move_fixture(store: InstrumentStateStore) -> float:
    """(b) Simulated tray between Degauss stage #1 and #2 moving away from home at 1.5 cm/s,
    AF X axis Tracking at 80 mT, queue on DG TRACKING?"""
    geometry = TrackGeometry()
    store.set_geometry(geometry)
    for subsystem in ("TRACK", "SQUID", "COILS", "QUEUE"):
        store.clear(subsystem)

    store.publish_queue(
        QueueProgress(
            run_state="Running",
            queue_line_index=2,
            queue_line_total=3,
            sample_id="UC-002",
            action_index=14,
            action_total=29,
            completed_actions=13,
            action_name="DG TRACKING?",
            program_state="Waiting On Tracking State @",
            axis="X",
            daq_type=None,
            daq_index=0,
            daq_total=0,
            provenance=Provenance.SIMULATED,
        )
    )
    base_t = store.snapshot().queue.t or 1000.0
    fixed_now = base_t + 0.2

    # 1.5 cm/s physical at x10 playback => 15 000 st/s simulated rate (3 750 st per 0.25 s)
    stage2_cm = geometry.station(StationKind.DEGAUSS_STAGE_2).position_cm
    target_steps = cm_to_steps(stage2_cm, geometry)
    prev_steps = cm_to_steps(48.0, geometry)
    last_steps = prev_steps + 3750

    store.publish_track_sample(
        TrackSample(
            t=fixed_now - 0.45,
            position_steps=prev_steps,
            remaining_steps=abs(target_steps - prev_steps),
            poll_code="INDEXING",
            target_steps=target_steps,
            direction=1,
            max_speed_steps_s=1500,
            moving=True,
            homed=True,
            event="monitor",
            time_scale=10.0,
        ),
        Provenance.SIMULATED,
        source="run-sim",
        reset=True,
    )
    store.publish_track_sample(
        TrackSample(
            t=fixed_now - 0.20,
            position_steps=last_steps,
            remaining_steps=abs(target_steps - last_steps),
            poll_code="INDEXING",
            target_steps=target_steps,
            direction=1,
            max_speed_steps_s=1500,
            moving=True,
            homed=True,
            event="monitor",
            time_scale=10.0,
        ),
        Provenance.SIMULATED,
        source="run-sim",
    )

    store.publish_coil(CoilState("AF", "Tracking", "X", 80.0, "mT", False, Provenance.SIMULATED, fixed_now - 0.2))
    store.publish_coil(CoilState("ARM", "Stand By", None, 0.0, "G", False, Provenance.SIMULATED, fixed_now - 0.5))
    store.publish_coil(CoilState("IRM", "Stand-By", None, 0.0, "Oe", False, Provenance.SIMULATED, fixed_now - 0.5))

    axis = SquidAxisState(locked=True, range="1x range", filter="1 Hz", slew="Enable fast slew", flux_jumps=0)
    store.publish_squid(
        SquidState(status="Stand By", x=axis, y=axis, z=axis, provenance=Provenance.SIMULATED, t=fixed_now - 0.4)
    )
    return fixed_now


def populate_squid_live_fixture(store: InstrumentStateStore) -> float:
    """(c) SQUID DAQ On at the SQUID with one axis loop open and a flux jump alarm, LIVE track."""
    geometry = TrackGeometry().with_scale(1000.0, calibrated=True)
    for kind in (StationKind.LOAD_UNLOAD, StationKind.AF_COIL, StationKind.SQUID):
        station = geometry.station(kind)
        geometry = geometry.with_station(station.name, station.position_cm, calibrated=True)
    store.set_geometry(geometry)
    for subsystem in ("TRACK", "SQUID", "COILS", "QUEUE"):
        store.clear(subsystem)

    store.publish_queue(
        QueueProgress(
            run_state="Running",
            queue_line_index=2,
            queue_line_total=3,
            sample_id="UC-002",
            action_index=18,
            action_total=29,
            completed_actions=17,
            action_name="SQUID DAQ",
            program_state="SQUID Sample",
            daq_type="Sample",
            daq_index=3,
            daq_total=6,
            provenance=Provenance.SIMULATED,
        )
    )
    base_t = store.snapshot().queue.t or 1000.0
    fixed_now = base_t + 0.3

    squid_cm = geometry.station(StationKind.SQUID).position_cm
    live_steps = cm_to_steps(squid_cm, geometry)
    live_session = object()
    store.open_track_source("commissioning", Provenance.LIVE, live_session)
    store.publish_track_sample(
        TrackSample(
            t=fixed_now - 0.2,
            position_steps=live_steps,
            remaining_steps=0,
            poll_code="NORMAL",
            inputs=252,
            target_steps=live_steps,
            direction=0,
            moving=False,
            homed=True,
            event="status",
            time_scale=1.0,
        ),
        Provenance.LIVE,
        source="commissioning",
        session=live_session,
        reset=True,
    )

    # Also publish a simulated track sample to verify the translucent SIM ghost alongside LIVE.
    sim_steps = cm_to_steps(geometry.station(StationKind.DEGAUSS_STAGE_1).position_cm, geometry)
    store.publish_track_sample(
        TrackSample(
            t=fixed_now - 0.5,
            position_steps=sim_steps,
            remaining_steps=0,
            poll_code="NORMAL",
            moving=False,
            homed=True,
            event="status",
            time_scale=10.0,
        ),
        Provenance.SIMULATED,
        source="run-sim",
        reset=True,
    )

    store.publish_squid(
        SquidState(
            status="DAQ On",
            x=SquidAxisState(value=1.84e-5, locked=True, range="1x range", filter="1 Hz", slew="Enable fast slew", flux_jumps=0),
            y=SquidAxisState(value=-6.12e-6, locked=False, range="10x range", filter="1 Hz", slew="Enable fast slew", flux_jumps=2),
            z=SquidAxisState(value=2.71e-5, locked=True, range="1x range", filter="1 Hz", slew="Enable fast slew", flux_jumps=0),
            position_cm=14.0,
            provenance=Provenance.LIVE,
            t=fixed_now - 0.2,
        )
    )
    store.publish_coil(CoilState("AF", "Stand By", None, 0.0, "mT", False, Provenance.SIMULATED, fixed_now - 1.2))
    store.publish_coil(CoilState("ARM", "Stand By", None, 0.0, "G", False, Provenance.SIMULATED, fixed_now - 1.2))
    store.publish_coil(CoilState("IRM", "Stand-By", None, 0.0, "Oe", False, Provenance.SIMULATED, fixed_now - 1.2))
    return fixed_now


FIXTURES = (
    ("idle", populate_idle_fixture),
    ("mid-move", populate_mid_move_fixture),
    ("squid-live", populate_squid_live_fixture),
)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, default=Path(".shots"))
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)

    app = QApplication([])
    if sys.platform == "win32":
        font_dir = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
        for name in ("segoeui.ttf", "segoeuib.ttf", "consola.ttf"):
            QFontDatabase.addApplicationFont(str(font_dir / name))
    app.setStyleSheet(APP_STYLE)

    with tempfile.TemporaryDirectory() as directory:
        window = MainWindow(
            ApplicationConfig(simulation_speed=10.0),
            WorkspaceRepository(directory),
            logging.getLogger("preview_twin"),
        )
        window.show()
        window.show_page("Twin")
        twin_page = window.pages["Twin"]

        for fixture_name, populator in FIXTURES:
            fixed_now = populator(window.instrument_state)
            twin_page.set_now_provider(lambda t=fixed_now: t)
            for size in ((1440, 900), (1080, 700)):
                window.resize(*size)
                twin_page.refresh()
                app.processEvents()
                target = args.output / f"twin-{fixture_name}-{size[0]}.png"
                if not window.grab().save(str(target)):
                    raise RuntimeError(f"could not save {target}")
        window.close()
    print(f"Saved twin previews to {args.output.resolve()}")


if __name__ == "__main__":
    main()
