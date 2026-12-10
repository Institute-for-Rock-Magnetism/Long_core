"""Track setup page: every LabVIEW Set Up value for the sample handler, in one place.

The sections mirror LabVIEW's Set Up pages (Set Up Sample Handler
Configuration.vi, Set Up Sample Handler Positions.vi, Set Up Sample Handler
Discrete.vi) and the Measurement Parameters cluster, each value under its
LabVIEW label and unit. A value is a placeholder until it is measured (Motor
page calibration, Track Utilities teaching) or entered here; placeholders
are marked and listed, and a run on the instrument is refused while any
remain. Nothing on this page talks to the motor.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from typing import TYPE_CHECKING

from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDoubleSpinBox, QFrame, QGridLayout, QHBoxLayout, QInputDialog, QLabel, QLineEdit,
    QMessageBox, QScrollArea, QSpinBox, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from ..domain.track_setup import (
    LABVIEW_LAST_PROFILE, SETUP_FIELD, STATION_LABELS, TEACH_ORDER, inches, missing_setup, smc25_speed,
)
from ..domain.tray_profiles import TrayProfile
from ..domain.twin import MAX_TRAY_HOLDERS, cm_to_steps
from .widgets import PageHeader, WorkPanel, button, chip, configure_table, set_chip

if TYPE_CHECKING:
    from .main_window import MainWindow

HOME_SWITCH_TYPES = (
    ("left", "home", "Left-hand Home Switch"), ("left", "limit", "Left-hand Limit Switch"),
    ("right", "home", "Right-hand Home Switch"), ("right", "limit", "Right-hand Limit Switch"),
)

CONFIGURATION = ("track_length_cm", "steps_per_cm", "home_offset_cm", "vp_sign")
TRAY = ("full_tray_length_cm", "tray_offset_cm", "tray_reference", "holder_offset_cm", "holder_spacing_cm", "holder_count")
VELOCITIES = ("sensor_velocity_cm_s", "degauss_velocity_cm_s", "background_velocity_cm_s", "load_unload_velocity_cm_s")
MEASUREMENT = ("leader_length_cm", "trailer_length_cm", "sample_interval_cm", "delay_after_move_s")
SETUP_FIELD_EXTRA = {"delay_after_move_s": ("Delay after move", "s", "Measurement Parameters")}


def status_of(geometry, name: str) -> tuple[str, str]:
    """(text, tone) for a value: Placeholder, Site record, Simulated, Measured or Entered."""
    source = geometry.source(name)
    if name not in geometry.calibrated and not (name.startswith("station:") and _station(geometry, name).calibrated):
        return ("Site record: verify", "accent") if source.startswith("site record") else ("Placeholder", "warning")
    if geometry.measured_on_simulator(name):
        return "Simulated", "warning"
    if source.startswith("site record"):
        return "Site record", "success"
    if "calibration" in source or "taught" in source:
        return "Measured", "success"
    return "Entered", "success"


def _station(geometry, key: str):
    name = key.split(":", 1)[1]
    return next(s for s in geometry.stations if s.name == name)


class TrackSetupPage(QWidget):
    def __init__(self, window: "MainWindow") -> None:
        super().__init__()
        self.window = window
        self._rows: dict[str, tuple[QWidget, QCheckBox, QLabel]] = {}
        self._loading = False
        outer = QVBoxLayout(self); outer.setContentsMargins(0, 0, 0, 0); outer.setSpacing(10)
        self.header = PageHeader(
            "Track setup",
            "LabVIEW's Set Up values for the sample handler, under their LabVIEW names. Placeholders block runs "
            "on the instrument.",
        )
        self.save_button = button("Save", "primary"); self.save_button.clicked.connect(self.save)
        self.revert_button = button("Revert"); self.revert_button.clicked.connect(self.load)
        self.header.add_action(self.revert_button)
        self.header.add_action(self.save_button)
        self.missing_chip = self.header.add_chip(chip(""))
        outer.addWidget(self.header)
        scroll = QScrollArea(); scroll.setWidgetResizable(True); scroll.setFrameShape(QFrame.Shape.NoFrame)
        body = QWidget(); scroll.setWidget(body); outer.addWidget(scroll, 1)
        root = QVBoxLayout(body); root.setContentsMargins(0, 0, 6, 0); root.setSpacing(10)

        self.missing = QLabel(""); self.missing.setWordWrap(True); self.missing.setObjectName("statusLine")
        missing_panel = WorkPanel("Still placeholders (needed before a run on the instrument)")
        missing_panel.body.addWidget(self.missing)
        root.addWidget(missing_panel)

        config = WorkPanel("Set Up Sample Handler Configuration")
        grid = self._grid(config)
        self.home_switch_type = QComboBox()
        for side, kind, label in HOME_SWITCH_TYPES:
            self.home_switch_type.addItem(label, (side, kind))
        self.home_tray_ref = QComboBox()
        self.home_switch_type.currentIndexChanged.connect(self._fill_home_tray_ref)
        self.vp_sign = QComboBox()
        self.vp_sign.addItem("negative (VP falls toward home)", "negative")
        self.vp_sign.addItem("positive (VP grows toward home)", "positive")
        self._add(grid, "track_length_cm", self._double(1, 2000, 2))
        self._add(grid, "steps_per_cm", self._double(0.001, 1_000_000, 3))
        self._add(grid, "home_offset_cm", self._double(0, 2000, 2))
        self._add(grid, "home_side", self.home_switch_type, label="Home Switch Type")
        self._add(grid, "tray_reference", self.home_tray_ref, label="Home & Tray Ref")
        self._add(grid, "vp_sign", self.vp_sign, label="Pos/Neg (Sample Handler Globals)")
        root.addWidget(config)

        velocities = WorkPanel("Velocities (Set Up Sample Handler Configuration)")
        grid = self._grid(velocities)
        self.speed_notes: dict[str, QLabel] = {}
        for name in VELOCITIES:
            note = QLabel(""); note.setObjectName("mutedNote")
            self.speed_notes[name] = note
            self._add(grid, name, self._double(0.1, 30, 2), extra=note)
        velocities.body.addWidget(self._note(
            "LabVIEW limits each velocity to 1-30 cm/s. The SMC25 runs at velocity x Scale steps/s, never above "
            f"motor_test.max_speed. LabVIEW's last move left M {LABVIEW_LAST_PROFILE[3]} steps/s in the controller "
            "(probe 2026-12-08): one velocity x Scale should give that."
        ))
        root.addWidget(velocities)

        tray = WorkPanel("Tray (Set Up Sample Handler Discrete; one profile per physical tray)")
        tray_row = QHBoxLayout()
        self.tray_choice = QComboBox(); self.tray_choice.currentIndexChanged.connect(self._on_tray_chosen)
        new_tray = button("New tray type..."); new_tray.clicked.connect(self.new_tray)
        self.tray_number = QComboBox()
        for label, value in (("none", None), ("Tray #1", 1), ("Tray #2", 2), ("Tray #3", 3)):
            self.tray_number.addItem(label, value)
        self.tray_number.setToolTip("LabVIEW Measurement Data Tray #1..#3 (Current Tray #); the Standard track used #1")
        self.tray_kind = QComboBox()
        self.tray_kind.addItem("Discrete (holders)", "discrete"); self.tray_kind.addItem("U-channel (continuous)", "continuous")
        for widget in (QLabel("Active tray"), self.tray_choice, new_tray, QLabel("LabVIEW tray"), self.tray_number,
                       QLabel("Kind"), self.tray_kind):
            tray_row.addWidget(widget)
        tray_row.addStretch()
        tray.body.addLayout(tray_row)
        self.tray_notes = QLineEdit(); self.tray_notes.setPlaceholderText("Notes: what this tray holds, where its reference is")
        tray.body.addWidget(self.tray_notes)
        grid = self._grid(tray)
        self._add(grid, "full_tray_length_cm", self._double(1, 1000, 2))
        self._add(grid, "tray_offset_cm", self._double(-1000, 1000, 2))
        self._add(grid, "holder_offset_cm", self._double(0, 1000, 2))
        self._add(grid, "holder_spacing_cm", self._double(0.1, 1000, 2))
        count = QSpinBox(); count.setRange(1, MAX_TRAY_HOLDERS)
        self._add(grid, "holder_count", count)
        tray.body.addWidget(self._note(
            "Center Offset and Center Separation are \"as measured from the tray reference point\": the tray edge "
            "at the home end. Holders fill from holder 1 with no gaps (LabVIEW Truncate Tray Array.vi)."
        ))
        root.addWidget(tray)

        positions = WorkPanel("Set Up Sample Handler Positions (all measured from the tray reference point)")
        self.stations = QTableWidget(0, 6)
        self.stations.setHorizontalHeaderLabels(["Station (LabVIEW)", "IN", "cm", "steps", "Status", "Source"])
        configure_table(self.stations, row_height=28)
        self.stations.setMinimumHeight(320)
        positions.body.addWidget(self.stations)
        positions.body.addWidget(self._note(
            "Teach these on the Motor page (Stations tab) with the tray reference at each station, or type a value "
            "from a record. IN is cm / 2.54, as Track Utilities shows it."
        ))
        root.addWidget(positions)

        measurement = WorkPanel("Measurement Parameters (defaults for runs)")
        grid = self._grid(measurement)
        self._add(grid, "leader_length_cm", self._double(0, 50, 1))
        self._add(grid, "trailer_length_cm", self._double(0, 50, 1))
        self._add(grid, "sample_interval_cm", self._double(0.1, 155, 2))
        self._add(grid, "delay_after_move_s", self._double(0, 10, 1))
        root.addWidget(measurement)
        self.result = QLabel(""); self.result.setWordWrap(True)
        root.addWidget(self.result)
        root.addStretch()
        self.load()

    # ------------------------------------------------------------ building

    @staticmethod
    def _note(text: str) -> QLabel:
        label = QLabel(text); label.setObjectName("mutedNote"); label.setWordWrap(True)
        return label

    @staticmethod
    def _grid(panel: WorkPanel) -> QGridLayout:
        grid = QGridLayout(); grid.setHorizontalSpacing(10); grid.setVerticalSpacing(6)
        grid.setColumnStretch(4, 1)
        panel.body.addLayout(grid)
        return grid

    @staticmethod
    def _double(low: float, high: float, decimals: int) -> QDoubleSpinBox:
        field = QDoubleSpinBox(); field.setRange(low, high); field.setDecimals(decimals); field.setKeyboardTracking(False)
        return field

    def _add(self, grid: QGridLayout, name: str, widget: QWidget, *, label: str = "", extra: QWidget | None = None) -> None:
        if name in SETUP_FIELD:
            field = SETUP_FIELD[name]
            label = label or field.labview + (f" ({field.unit})" if field.unit else "")
            tip = f"{field.page}: {field.meaning}"
        else:
            labview, unit, page = SETUP_FIELD_EXTRA[name]
            label = label or f"{labview} ({unit})"
            tip = page
        row = grid.rowCount()
        caption = QLabel(label); caption.setObjectName("fieldLabel"); caption.setToolTip(tip)
        widget.setToolTip(tip)
        entered = QCheckBox("Entered")
        entered.setToolTip("Tick when this value is measured or taken from a record. Unticked values are placeholders.")
        status = QLabel(""); status.setObjectName("chip")
        grid.addWidget(caption, row, 0); grid.addWidget(widget, row, 1); grid.addWidget(entered, row, 2)
        grid.addWidget(status, row, 3)
        if extra is not None:
            grid.addWidget(extra, row, 4)
        self._rows[name] = (widget, entered, status)
        signal = getattr(widget, "valueChanged", None) or widget.currentIndexChanged
        signal.connect(lambda *_a, n=name: self._edited(n))

    def _fill_home_tray_ref(self) -> None:
        side = (self.home_switch_type.currentData() or ("left", "home"))[0]
        home = "Left" if side == "left" else "Right"
        far = "Right" if side == "left" else "Left"
        current = self.home_tray_ref.currentData()
        self.home_tray_ref.blockSignals(True)
        self.home_tray_ref.clear()
        self.home_tray_ref.addItem(f"{home}-Hand Home & {home}-Hand Tray Reference", "home")
        self.home_tray_ref.addItem(f"{home}-Hand Home & {far}-Hand Tray Reference (not modelled)", "far")
        self.home_tray_ref.setCurrentIndex(1 if current == "far" else 0)
        self.home_tray_ref.blockSignals(False)

    # ------------------------------------------------------------ values

    @staticmethod
    def _value(widget: QWidget):
        if isinstance(widget, (QDoubleSpinBox, QSpinBox)):
            return widget.value()
        return widget.currentData()

    @staticmethod
    def _set_value(widget: QWidget, value) -> None:
        if isinstance(widget, (QDoubleSpinBox, QSpinBox)):
            widget.setValue(value)
        else:
            index = widget.findData(value)
            widget.setCurrentIndex(max(0, index))

    def _edited(self, name: str) -> None:
        if self._loading:
            return
        self._rows[name][1].setChecked(True)
        self._update_speeds()

    def _state(self):
        config = self.window.config
        return config.track_geometry, config.trays, config.active_tray, config.motor_test.max_speed

    def refresh(self) -> None:
        # Reload only when the saved values changed elsewhere (Motor page, Home page), never over edits.
        if self._state() != getattr(self, "_loaded_state", None) and not self._dirty():
            self.load()

    def load(self) -> None:
        config = self.window.config
        geometry = config.track_geometry
        self._loaded_state = self._state()
        self._loading = True
        try:
            for name, (widget, entered, status) in self._rows.items():
                if name == "home_side":
                    self._set_value(widget, (geometry.home_side, geometry.home_switch_kind))
                    self._fill_home_tray_ref()
                    calibrated = {"home_side", "home_switch_kind"} <= geometry.calibrated
                else:
                    self._set_value(widget, getattr(geometry, name))
                    calibrated = name in geometry.calibrated
                entered.setChecked(calibrated)
                text, tone = status_of(geometry, "home_switch_kind" if name == "home_side" and calibrated else name)
                set_chip(status, text, tone)
                status.setToolTip(geometry.source(name) or "No source recorded")
            names = [tray.name for tray in config.trays]
            self.tray_choice.clear(); self.tray_choice.addItems(names)
            self.tray_choice.setCurrentIndex(names.index(config.active_tray))
            self._set_value(self.tray_number, config.tray.labview_tray_number)
            self._set_value(self.tray_kind, geometry.tray_kind)
            self.tray_notes.setText(config.tray.notes)
            self._fill_stations(geometry)
        finally:
            self._loading = False
        self._update_speeds()
        missing = missing_setup(geometry, tray=geometry.tray_kind == "discrete")
        self.missing.setText("None: every Set Up value is measured or entered." if not missing
                             else "\n".join(f"- {item}" for item in missing))
        set_chip(self.missing_chip, f"{len(missing)} placeholder{'s' if len(missing) != 1 else ''}" if missing
                 else "Set Up complete", "warning" if missing else "success")

    def _fill_stations(self, geometry) -> None:
        order = sorted(geometry.stations, key=lambda s: TEACH_ORDER.index(s.kind))
        self.stations.setRowCount(len(order))
        self._station_names = [s.name for s in order]
        for row, station in enumerate(order):
            key = f"station:{station.name}"
            text, _tone = status_of(geometry, key)
            spin = self._double(0, 2000, 2)
            spin.setValue(station.position_cm)
            spin.valueChanged.connect(lambda _v, r=row: self._station_edited(r))
            values = (STATION_LABELS[station.kind], f"{inches(station.position_cm):.2f}", None,
                      str(cm_to_steps(station.position_cm, geometry)), text, geometry.source(key))
            for col, value in enumerate(values):
                if value is None:
                    self.stations.setCellWidget(row, col, spin)
                else:
                    self.stations.setItem(row, col, QTableWidgetItem(value))

    def _station_edited(self, row: int) -> None:
        if not self._loading:
            item = self.stations.item(row, 4)
            item.setText("Edited")

    def _update_speeds(self) -> None:
        scale = self._value(self._rows["steps_per_cm"][0])
        geometry = replace(self.window.config.track_geometry, steps_per_cm=scale)
        cap = self.window.config.motor_test.max_speed
        for name, note in self.speed_notes.items():
            steps, capped = smc25_speed(self._value(self._rows[name][0]), geometry, cap)
            note.setText(f"= M {steps} steps/s" + (f" (capped at motor_test.max_speed {cap})" if capped else ""))

    def _dirty(self) -> bool:
        """Unsaved edits on the page, against the values it last loaded."""
        loaded = getattr(self, "_loaded_state", None)
        if loaded is None:
            return False
        try:
            return self._candidate(loaded[0]) != loaded[0]
        except ValueError:
            return True

    # ------------------------------------------------------------ saving

    def _candidate(self, geometry=None):
        geometry = geometry or self.window.config.track_geometry
        values, calibrated = {}, set(geometry.calibrated)
        stamp = f"entered on the Track setup page {datetime.now():%Y-%m-%d %H:%M}"
        sources = {}
        for name, (widget, entered, _status) in self._rows.items():
            if name == "home_side":
                side, kind = self._value(widget)
                values.update(home_side=side, home_switch_kind=kind)
                names = ("home_side", "home_switch_kind")
            else:
                value = self._value(widget)
                values[name] = round(value, 6) if isinstance(value, float) else value
                names = (name,)
            for field_name in names:
                changed = getattr(geometry, field_name) != values[field_name]
                if entered.isChecked():
                    if changed or field_name not in calibrated:
                        sources[field_name] = stamp
                    calibrated.add(field_name)
                else:
                    calibrated.discard(field_name)
        values["tray_kind"] = self.tray_kind.currentData()
        candidate = replace(geometry, calibrated=frozenset(calibrated), **values)
        if sources:
            candidate = candidate.with_sources(**sources)
        for row, name in enumerate(getattr(self, "_station_names", ())):
            spin = self.stations.cellWidget(row, 2)
            station = candidate.station(next(s.kind for s in candidate.stations if s.name == name))
            if spin is not None and abs(spin.value() - station.position_cm) > 1e-9:
                candidate = candidate.with_station(name, round(spin.value(), 3)).with_sources(**{f"station:{name}": stamp})
        return candidate

    def save(self) -> bool:
        try:
            candidate = self._candidate()
        except ValueError as exc:
            self.result.setText(f"Not saved: {exc}")
            return False
        if not self.window.set_tray_geometry(candidate, "Track setup saved"):
            self.result.setText("Not saved: wait for the track to stop.")
            return False
        profile = replace(self.window.config.tray, notes=self.tray_notes.text().strip(),
                          labview_tray_number=self.tray_number.currentData())
        if profile != self.window.config.tray:
            self.window.save_tray_profile(profile, message=f"Tray type updated: {profile.name}")
        self.result.setText("Saved. The twin, the Home page and runs use these values now.")
        self.load()
        return True

    def _on_tray_chosen(self, index: int) -> None:
        if self._loading or index < 0:
            return
        name = self.tray_choice.itemText(index)
        if name and name != self.window.config.active_tray and not self.window.select_tray(name):
            self.result.setText("Tray not changed: wait for the track to stop.")
        self.load()

    def new_tray(self) -> None:
        name, ok = QInputDialog.getText(self, "New tray type", "Name of the tray (e.g. Short discrete tray):")
        name = name.strip()
        if not ok or not name:
            return
        if any(tray.name == name for tray in self.window.config.trays):
            QMessageBox.information(self, "New tray type", f"A tray named {name!r} exists already.")
            return
        # Start from the active tray's values, all unmeasured, so the new tray is measured on its own.
        profile = replace(TrayProfile.from_geometry(name, self.window.config.track_geometry),
                          calibrated=frozenset(), sources=(), notes="New tray: measure every value with a ruler.")
        if self.window.save_tray_profile(profile, select=True, message=f"Tray type added: {name}"):
            self.load()
