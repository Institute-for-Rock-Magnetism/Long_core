"""Stateful SMC25 transport for commissioning without opening a serial port."""

from dataclasses import replace
from time import monotonic

from .config import InstrumentConfig, SerialProfile, Subsystem
from .protocols import Smc25PollCode, decode_smc25_position, encode_smc25_position
from .serial_transport import MotionAuthorization, SimulatedSerialTransport


class SimulatedSmc25(SimulatedSerialTransport):
    """Model motion and synthetic switch bits with the same TRACK frame guard."""

    FAR_LIMIT = 170_000

    def __init__(self, profile: SerialProfile | None = None, *, position: int = 1000):
        profile = profile or InstrumentConfig().profile(Subsystem.TRACK)
        super().__init__(replace(profile, subsystem=Subsystem.TRACK))
        self.position = position
        self.parameters = {"A": 50, "D": 50, "B": 100, "M": 500, "N": 0, "J": 0, "CH": 0}
        self.direction = 1
        self._absolute_target: int | None = None
        self._pending = Smc25PollCode.NORMAL
        self._motion_target: int | None = None
        self._inhibit_status = False
        self._finish_code = Smc25PollCode.MOVE_COMPLETE
        self._start_time = 0.0
        self._start_position = position
        self.last_maintenance = ""

    def close(self) -> None:
        with self._lock:
            self._responses.clear()
            self._motion_target = None
            self._inhibit_status = False
            self._pending = Smc25PollCode.NORMAL
            super().close()

    def write(self, command: str, *, authorization: MotionAuthorization | None = None) -> int:
        with self._lock:
            sent = super().write(command, authorization=authorization)
            self._advance()
            self._handle(command)
            return sent

    def _reply(self, *values: object) -> None:
        self._responses.extend(f"{value}\r\n" for value in values)

    def _advance(self) -> None:
        if self._motion_target is None:
            return
        distance = self._motion_target - self._start_position
        traveled = int((monotonic() - self._start_time) * self.parameters["M"])
        if traveled >= abs(distance):
            self.position = self._motion_target
            self._motion_target = None
            self._inhibit_status = False
            self._pending = self._finish_code
        else:
            self.position = self._start_position + (traveled if distance > 0 else -traveled)

    def _start_motion(self, target: int, *, slew: bool = False) -> None:
        self._finish_code = (
            Smc25PollCode.HARD_LIMIT if slew or not 0 <= target <= self.FAR_LIMIT
            else Smc25PollCode.MOVE_COMPLETE
        )
        self._motion_target = max(0, min(target, self.FAR_LIMIT))
        self._start_time = monotonic()
        self._start_position = self.position
        self._pending = Smc25PollCode.NORMAL

    def _remaining(self) -> int:
        return 0 if self._motion_target is None else abs(self._motion_target - self.position)

    def _handle(self, command: str) -> None:
        if command == "?":
            self._reply(35, 106)
        elif command == "%":
            if self._inhibit_status:
                return
            code = self._pending
            if code is Smc25PollCode.NORMAL and self._motion_target is not None:
                code = Smc25PollCode.INDEXING
            self._reply(code.value)
            self._pending = Smc25PollCode.NORMAL
        elif command.startswith("V"):
            code = command[1]
            if code == "P":
                value = encode_smc25_position(self.position)
            elif code == "G":
                value = self._remaining()
            elif code == "I":
                # Synthetic active-low home/far bits. Real VI mapping is unverified.
                value = 0xFF ^ (self.position == 0) ^ ((self.position == self.FAR_LIMIT) << 1)
            elif code == "O":
                value = 0
            else:
                value = self.parameters[code]
            self._reply(value)
        elif command in {"Q", "."}:
            self._motion_target = None
            self._inhibit_status = False
            self._pending = Smc25PollCode.NORMAL
        elif self._motion_target is not None:
            self._pending = Smc25PollCode.INVALID_WHILE_MOVING
        elif command in {"+", "-"}:
            self.direction = 1 if command == "+" else -1
        elif command in {"G", "GF"}:
            target = self._absolute_target
            if target is None:
                target = self.position + self.direction * self.parameters["N"]
            self._start_motion(target)
            self._inhibit_status = command == "GF"
        elif command in {"H0", "H1", "S"}:
            toward_home = self.direction < 0
            self._start_motion(0 if toward_home else self.FAR_LIMIT, slew=command == "S" or not toward_home)
        elif command.startswith("P"):
            self._absolute_target = decode_smc25_position(int(command[1:]))
        elif command.startswith("Z"):
            # Set position register: the counter now reads the written value.
            self.position = decode_smc25_position(int(command[1:]))
        elif command.startswith("@") or command in {"CX", "W"}:
            self.last_maintenance = command
        else:
            prefix = "CH" if command.startswith("CH") else command[0]
            self.parameters[prefix] = int(command[len(prefix):])
            if prefix == "N":
                self._absolute_target = None
