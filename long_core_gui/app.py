#!/usr/bin/env python3
"""Application bootstrap for Long Core Control."""

from __future__ import annotations

from dataclasses import replace
import logging
import os
from pathlib import Path
import sys

# Support both ``python -m long_core_gui`` and direct ``python app.py`` use.
if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QStandardPaths, Qt, QTimer
from PySide6.QtGui import QFont, QIcon
from PySide6.QtWidgets import QApplication, QMessageBox

from long_core_gui import __version__
from long_core_gui.infrastructure import (
    ApplicationConfig,
    ConfigCorruptionError,
    load_application_config,
    save_application_config,
    setup_structured_logging,
)
from long_core_gui.infrastructure.serial_transport import hardware_access_enabled
from long_core_gui.services.storage import WorkspaceRepository
from long_core_gui.services.updates import InstrumentUpdater, long_core_busy_reason, update_config
from long_core_gui.ui.main_window import MainWindow
from long_core_gui.ui.theme import APP_STYLE, theme_settings


def _application_home() -> Path:
    override = os.environ.get("LONG_CORE_HOME")
    if override:
        return Path(override).expanduser().resolve()
    location = QStandardPaths.writableLocation(
        QStandardPaths.StandardLocation.AppLocalDataLocation
    )
    return Path(location or (Path.home() / ".long-core-control"))


APP_USER_MODEL_ID = "IRM.LongCoreControl"
ICON_PATH = Path(__file__).resolve().parent / "ui" / "assets" / "long-core-control.ico"


def _set_windows_app_id() -> None:
    """Give the process its own taskbar identity so Windows shows the app icon.

    Without an explicit AppUserModelID, a ``pythonw -m long_core_gui`` process
    is grouped under pythonw.exe and the taskbar shows the Python icon.
    """
    if sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
    except (AttributeError, OSError):
        pass


def create_application(argv: list[str] | None = None) -> tuple[QApplication, MainWindow]:
    _set_windows_app_id()
    app = QApplication(argv if argv is not None else sys.argv)
    if ICON_PATH.exists():
        app.setWindowIcon(QIcon(str(ICON_PATH)))
    app.setApplicationName("Long Core Control")
    app.setOrganizationName("Institute for Rock Magnetism")
    app.setApplicationVersion(__version__)
    app.setAttribute(Qt.ApplicationAttribute.AA_DontUseNativeMenuBar, False)
    app.setFont(QFont("Segoe UI", 10))
    app.setStyleSheet(APP_STYLE)

    home = _application_home()
    config_path = home / "config" / "application.json"
    startup_warning: str | None = None
    try:
        config = load_application_config(config_path)
    except ConfigCorruptionError as exc:
        config = ApplicationConfig()
        startup_warning = str(exc)
    # Explicit operator consent: LONG_CORE_HARDWARE=1 enables port opening.
    config = replace(config, hardware_enabled=hardware_access_enabled())
    if not config_path.exists():
        save_application_config(config_path, config)

    logger = setup_structured_logging(
        home / config.log_directory / "long-core.jsonl",
        level=config.log_level,
        max_bytes=config.log_max_bytes,
        backup_count=config.log_backup_count,
    )
    repository = WorkspaceRepository(home / config.data_directory)
    # The real app passes its settings store explicitly; windows built without one
    # (tests) never save layouts or database choices.
    window = MainWindow(config=config, repository=repository, logger=logger, settings=theme_settings())
    window.attach_updater(InstrumentUpdater(
        update_config(), __version__, window, busy_reason=lambda: long_core_busy_reason(window)
    ))
    window.config_path = config_path
    if startup_warning:
        QMessageBox.warning(
            window,
            "Configuration recovery",
            startup_warning + "\n\nSafe simulation defaults were loaded.",
        )
    return app, window


def main() -> int:
    app, window = create_application()
    logger = logging.getLogger("long_core_gui")

    def report_uncaught(error_type, error, traceback) -> None:
        logger.critical("uncaught application error", exc_info=(error_type, error, traceback))
        QMessageBox.critical(window, "Unexpected error", str(error))

    sys.excepthook = report_uncaught
    window.show()
    if "--page" in sys.argv[:-1]:
        page = sys.argv[sys.argv.index("--page") + 1]
        if page in window.pages:
            window.show_page(page)
    if "--smoke-test" in sys.argv:
        QTimer.singleShot(500, app.quit)
    else:
        window.updater.start()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
