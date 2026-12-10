"""Operator dialogs of a hardware run.

* :class:`RunConfirmationDialog`: the single confirmation of a run's motion
  (operator decision 2026-12-10, "confirm once per run"). It lists the
  calibrated travel, the home search and every target with its speed, shows
  the plan's digest, and needs the operator's name and the at-the-instrument
  tick. The digest it returns is the one it displayed, so the confirmation is
  tied to the list on screen (RunMotionPlan.confirm checks it).
* :class:`TreatmentConfirmationDialog`: each AF or ARM treatment, confirmed
  separately while the coils are being commissioned.
* :class:`OfflinePauseDialog`: LabVIEW User's Pause.vi. The run waits while
  the operator gives an offline treatment (IRM) or does whatever the pause is
  for, then resumes with what was done and a comment of up to 80 characters.
"""

from __future__ import annotations

from typing import Any

from PySide6.QtWidgets import (
    QCheckBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout, QLabel, QLineEdit, QPlainTextEdit,
    QVBoxLayout, QWidget,
)

from ..services.hardware_run import PAUSE_COMMENT_LENGTH, PauseResume, TreatmentConsent


def _list(text: str) -> QPlainTextEdit:
    view = QPlainTextEdit(text)
    view.setReadOnly(True)
    view.setProperty("console", True)
    view.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
    view.setMinimumSize(640, 260)
    return view


class _OperatorDialog(QDialog):
    """Name plus one tick; OK stays off until both are given."""

    def __init__(self, title: str, intro: str, body: str, tick: str, ok_text: str,
                 parent: QWidget | None = None, operator: str = "") -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setModal(True)
        layout = QVBoxLayout(self)
        note = QLabel(intro)
        note.setWordWrap(True)
        layout.addWidget(note)
        self.listing = _list(body)
        layout.addWidget(self.listing, 1)
        form = QFormLayout()
        self.operator = QLineEdit(operator)
        self.operator.setPlaceholderText("Your name")
        form.addRow("Operator", self.operator)
        layout.addLayout(form)
        self.tick = QCheckBox(tick)
        layout.addWidget(self.tick)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.ok = self.buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.ok.setText(ok_text)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)
        self.operator.textChanged.connect(self._update)
        self.tick.toggled.connect(self._update)
        self._update()

    def _update(self, *_args) -> None:
        self.ok.setEnabled(bool(self.operator.text().strip()) and self.tick.isChecked())

    def operator_name(self) -> str:
        return self.operator.text().strip()


class RunConfirmationDialog(_OperatorDialog):
    def __init__(self, motion_plan, parent: QWidget | None = None, operator: str = "",
                 notes: tuple[str, ...] = ()) -> None:
        self.motion_plan = motion_plan
        #: The digest of the list as displayed; the confirmation must quote this one.
        self.displayed_digest = motion_plan.digest
        body = "\n".join((*motion_plan.summary_lines(), "", f"Plan digest: {self.displayed_digest}"))
        intro = (
            "This run moves the track on the instrument. Check every target and speed below. Your "
            "confirmation allows exactly these moves, inside the calibrated travel, for this run only; "
            "STOP works at any time."
        )
        if notes:
            intro += "\n\n" + "\n".join(notes)
        super().__init__(
            "Confirm the run on the instrument", intro, body,
            "I am at the instrument, the track is clear, and STOP is within reach.",
            "Run on the instrument", parent, operator,
        )


class TreatmentConfirmationDialog(_OperatorDialog):
    def __init__(self, what: Any, parent: QWidget | None = None, operator: str = "") -> None:
        #: The digest shown with the treatment; the consent quotes this one.
        self.displayed_digest = str(getattr(what, "digest", "") or "")
        describe = getattr(what, "describe", None)
        if callable(describe):
            body = describe()
            digest = getattr(what, "digest", "")
            if digest:
                body += f"\n\nTreatment digest: {digest}"
        else:  # a bare DG/ARM action
            params = getattr(what, "parameters", {})
            body = (f"{getattr(what, 'purpose', '') or getattr(getattr(what, 'opcode', None), 'value', 'Treatment')}\n"
                    f"Treatment: {params.get('treatment_type', '')} {params.get('treatment_value', '')}")
        super().__init__(
            "Confirm the AF/ARM treatment",
            "The coils are still being commissioned, so each treatment is confirmed on its own. "
            "Declining stops the run with the coils off.",
            body, "The coils are clear and I am watching the treatment.", "Apply the treatment",
            parent, operator,
        )

    def consent(self) -> TreatmentConsent:
        return TreatmentConsent(self.operator_name(), self.displayed_digest)


class OfflinePauseDialog(QDialog):
    """User's Pause.vi: resume with the offline treatment done and a comment, or stop the run."""

    def __init__(self, action: Any, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        params = getattr(action, "parameters", {}) or {}
        offline = str(params.get("offline") or "Pause")
        self.setWindowTitle("Run paused for the operator")
        self.setModal(True)
        layout = QVBoxLayout(self)
        sample = getattr(action, "sample_id", "") or ""
        what = params.get("treatment_type") or offline
        intro = QLabel(
            f"The run is paused{' for ' + sample if sample else ''}: {what}.\n"
            + ("Give the IRM pulse off the track (the IRM is offline), put the sample back, then resume."
               if offline == "IRM" else "Do what the pause is for, then resume.")
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)
        form = QFormLayout()
        self.treatment = QLineEdit(str(what))
        form.addRow("Offline treatment", self.treatment)
        self.value = QDoubleSpinBox()
        self.value.setRange(-100000.0, 100000.0)
        self.value.setDecimals(3)
        value = params.get("treatment_value")
        self.value.setValue(float(value) if isinstance(value, (int, float)) else 0.0)
        form.addRow("Value", self.value)
        self.comment = QLineEdit()
        self.comment.setMaxLength(PAUSE_COMMENT_LENGTH)
        self.comment.setPlaceholderText(f"Up to {PAUSE_COMMENT_LENGTH} characters, saved with the data")
        form.addRow("Comment", self.comment)
        layout.addLayout(form)
        buttons = QDialogButtonBox()
        self.resume_button = buttons.addButton("Resume the run", QDialogButtonBox.ButtonRole.AcceptRole)
        self.stop_button = buttons.addButton("Stop the run", QDialogButtonBox.ButtonRole.RejectRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def resume_value(self) -> PauseResume:
        return PauseResume(self.treatment.text().strip(), self.value.value(), self.comment.text())


__all__ = ["OfflinePauseDialog", "RunConfirmationDialog", "TreatmentConfirmationDialog"]
