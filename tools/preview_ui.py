"""Generate isolated, offscreen previews of every application page.

Run: python tools/preview_ui.py --output .shots
This never opens a serial port, connects to the live database, or writes to the
user's runtime workspace.
"""
from pathlib import Path
import argparse
import logging
import os
import sys
import tempfile
import time

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ.pop("LONG_CORE_IRMDB_PASSWORD", None)
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QItemSelectionModel, QSettings
from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import QApplication
from long_core_gui import __version__
from long_core_gui.domain import MeasurementMode, TreatmentOrder
from long_core_gui.infrastructure import ApplicationConfig
from long_core_gui.infrastructure.config import IrmDatabaseSettings
from long_core_gui.services import WorkspaceRepository
from long_core_gui.services.updates import InstrumentUpdater, update_config
from unittest.mock import patch

from long_core_gui.infrastructure.irm_database import open_simulated
from long_core_gui.ui.database_login import Credentials
from long_core_gui.ui.main_window import MainWindow
from long_core_gui.ui.theme import APP_STYLE, DARK_THEME, LIGHT_THEME


def _pump_until(app: QApplication, predicate, timeout_s: float = 15.0) -> None:
    deadline = time.monotonic() + timeout_s
    while not predicate() and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.01)
    if not predicate():
        raise RuntimeError("preview operation timed out")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, default=Path(".shots"))
    parser.add_argument("--theme", choices=(LIGHT_THEME, DARK_THEME), default=LIGHT_THEME)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    app = QApplication([])
    # Qt's Windows offscreen plugin does not enumerate installed fonts.
    if sys.platform == "win32":
        font_dir = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
        for name in ("segoeui.ttf", "segoeuib.ttf", "consola.ttf"):
            QFontDatabase.addApplicationFont(str(font_dir / name))
    app.setStyleSheet(APP_STYLE)
    with tempfile.TemporaryDirectory() as directory:
        ui_settings = QSettings(str(Path(directory) / "ui.ini"), QSettings.Format.IniFormat)
        window = MainWindow(
            ApplicationConfig(simulation_speed=1000, irm_database=IrmDatabaseSettings(ask_after_run=False)),
            WorkspaceRepository(directory),
            logging.getLogger("preview"),
            settings=ui_settings,
        )
        settings = QSettings(str(Path(directory) / "updates.ini"), QSettings.Format.IniFormat)
        updater = InstrumentUpdater(
            update_config(), __version__, window,
            busy_reason=lambda: None, preview="available", settings=settings,
        )
        window.attach_updater(updater)
        window.set_theme(args.theme, persist=False)
        window.show()

        # Sign in to a stand-in for the IRM database (never the real one) and choose user 'demo'.
        session = window.database_session
        with patch("long_core_gui.ui.database_session.open_odbc", side_effect=lambda *_a, **_k: open_simulated()):
            session.connect(credentials_prompt=lambda *_a: Credentials("preview", "preview", False))
            _pump_until(app, lambda: not session.busy)
        session.choose_user("demo")
        _pump_until(app, lambda: not session.busy)

        queue = window.pages["Queue"]
        queue.mode.setCurrentText(MeasurementMode.DISCRETE.value)
        queue.value.setValue(20.0)
        queue.order.setCurrentText(TreatmentOrder.AFTER_MEASUREMENT.value)

        # Add a few database specimens (BX-101, BX-102, LC-A01) and one manual ID.
        target_ids = {"BX-101", "BX-102", "LC-A01"}
        model = queue.specimen_table.model()
        if model is not None:
            for row, specimen in enumerate(queue.shown):
                if specimen.specimen_id in target_ids:
                    queue.specimen_table.selectionModel().select(
                        model.index(row, 0),
                        QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows,
                    )
        queue.add_selected_to_queue()
        queue.sample_id.setText("UC-001")
        queue.add_step()

        window.start_run()
        deadline = time.monotonic() + 15
        while window.engine.active and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.01)
        if window.engine.active:
            window.engine.abort()
            while window.engine.active:
                app.processEvents()
                time.sleep(0.01)
            raise RuntimeError("preview simulation timed out")

        # Select the first queue row so Sample details is populated in Queue previews.
        if queue.table.rowCount() > 0:
            queue.table.selectRow(0)

        # Home: pick cup 3 on the twin (selection only; nothing moves).
        from long_core_gui.ui.tray import TrayTargetChoice
        window.pages["Overview"].select_target(TrayTargetChoice.cup(3))

        for size in ((1440, 900), (1080, 700)):
            window.resize(*size)
            for name in window.pages:
                window.show_page(name)
                app.processEvents()
                target = args.output / f"{name.lower().replace(' ', '-')}-{size[0]}-{args.theme}.png"
                if not window.grab().save(str(target)):
                    raise RuntimeError(f"could not save {target}")
        updater.shutdown()
        window.close()
    print(f"Saved previews to {args.output.resolve()}")


if __name__ == "__main__":
    main()
