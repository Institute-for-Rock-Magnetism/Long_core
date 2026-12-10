"""Test-only DG/ARM controller fakes and actions shared by the treatment tests (no real port)."""

from __future__ import annotations

from collections import deque

from long_core_gui.domain.actions import Action
from long_core_gui.domain.models import ActionOpcode, Axis, TreatmentType
from long_core_gui.infrastructure.config import SerialProfile, Subsystem
from long_core_gui.infrastructure.serial_transport import SimulatedSerialTransport
from long_core_gui.services.treatments import (
    ArmCalibration, CoilCalibration, DegausserSettings, TreatmentCalibration,
)


class FakeDegausser(SimulatedSerialTransport):
    """Test-only 2G degausser speaking the inferred DSS layout ``C<n> A<nnnn> <T|Z|R>``."""

    def __init__(self, port: str = "COM5", *, polls_to_settle: int = 2, never_track: bool = False,
                 ignore_amplitude: bool = False, silent: bool = False):
        super().__init__(SerialProfile(port=port, subsystem=Subsystem.DG))
        self.coil = 0
        self.amplitude = 0
        self.state = "Z"
        self._polls = 0
        self.polls_to_settle = polls_to_settle
        self.never_track = never_track
        self.ignore_amplitude = ignore_amplitude
        self.silent = silent
        self._pending: deque[str] = deque()
        self.commands: list[str] = []

    def write(self, command, *, authorization=None):
        count = super().write(command, authorization=authorization)
        self.commands.append(command)
        reply = ""
        if command.startswith("DCC"):
            self.coil = int(command[3:])
        elif command.startswith("DCA") and not self.ignore_amplitude:
            self.amplitude = int(command[3:])
        elif command == "DERU":
            self.state, self._polls = "U", 0
        elif command == "DERD":
            self.state, self._polls = "D", 0
        elif command == "DSS":
            self._polls += 1
            if self.state == "U" and not self.never_track and self._polls >= self.polls_to_settle:
                self.state = "T"
            elif self.state == "D" and self._polls >= self.polls_to_settle:
                self.state = "Z"
            shown = {"U": "R", "D": "R"}.get(self.state, self.state)
            reply = f"C{self.coil} A{self.amplitude:04d} {shown}"
        if not self.silent:
            self._pending.append(reply)
        return count

    def read_until(self):
        return self._pending.popleft() if self._pending else ""


class FakeArm(SimulatedSerialTransport):
    """Test-only ARM 615: replies to ARMSS with ON/OFF, or ``Man`` in manual mode."""

    def __init__(self, port: str = "COM6", *, manual: bool = False):
        super().__init__(SerialProfile(port=port, subsystem=Subsystem.ARM))
        self.manual = manual
        self.field = 0
        self.axis = ""
        self.commands: list[str] = []
        self._pending: deque[str] = deque()

    def write(self, command, *, authorization=None):
        count = super().write(command, authorization=authorization)
        self.commands.append(command)
        reply = ""
        if command in ("ARMCAA", "ARMCAT"):
            self.axis = command[-1]
        elif command.startswith("ARMCF"):
            self.field = int(command[5:])
        elif command == "ARMSS":
            reply = "Man" if self.manual else ("ON" if self.field else "OFF")
        self._pending.append(reply)
        return count

    def read_until(self):
        return self._pending.popleft() if self._pending else ""


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


def dg_action(treatment: TreatmentType, axis: Axis, mt: float = 40.0, **parameters) -> Action:
    return Action(ActionOpcode.DG, sample_id="S1", purpose=treatment.value, axis=axis, value=mt,
                  parameters={"treatment_type": treatment.value, **parameters})


def arm_action(treatment: TreatmentType, axis: Axis, bias_g: float | None = 1.0, mt: float = 40.0) -> Action:
    parameters = {"treatment_type": treatment.value}
    if bias_g is not None:
        parameters["bias_field"] = bias_g
    return Action(ActionOpcode.ARM, sample_id="S1", purpose=treatment.value, axis=axis, value=mt,
                  parameters=parameters)


COMMISSIONED = TreatmentCalibration(
    CoilCalibration(commissioned=True),
    DegausserSettings(status_format_commissioned=True, character_pacing_commissioned=True),
    ArmCalibration(commissioned=True),
)
