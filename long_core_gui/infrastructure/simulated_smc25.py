"""Stateful SMC25 transport for commissioning without opening a serial port."""

from dataclasses import replace
from time import monotonic

from .config import InstrumentConfig, SerialProfile, Subsystem
from .protocols import Smc25PollCode, decode_smc25_position, encode_smc25_position
from .serial_transport import MotionAuthorization, SimulatedSerialTransport


class SimulatedSmc25(SimulatedSerialTransport):
    """Model motion, a home switch and two limit switches with the same TRACK frame guard.

    Positions are controller counts (VP). The home-end limit, the home switch
    and the far-end limit sit at fixed places on the track; H1 stops on the
    home switch and zeroes the counter there, S runs into a limit switch, and Z
    rewrites the counter without moving anything, so the switches keep their
    physical places. Each switch pulls its own input bit low (active low, as
    the live VI word 252 suggests; the real mapping is unverified). With a
    zero Home Offset the home switch is the home-end limit and shares its bit.
    """

    FAR_LIMIT = 170_000
    NEAR_BIT = 0
    FAR_BIT = 1
    HOME_BIT = 2

    def __init__(
        self, profile: SerialProfile | None = None, *, position: int = 1000,
        near_limit: int = 0, far_limit: int = FAR_LIMIT, home: int = 0,
    ):
        profile = profile or InstrumentConfig().profile(Subsystem.TRACK)
        super().__init__(replace(profile, subsystem=Subsystem.TRACK))
        if not min(near_limit, far_limit) <= home <= max(near_limit, far_limit) or near_limit == far_limit:
            raise ValueError("the home switch must lie between two different limit switches")
        self.position = position
        self.near_limit = near_limit
        self.far_limit = far_limit
        self.home_position = home
        self._zero_on_finish = False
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

    @classmethod
    def from_geometry(cls, geometry, profile: SerialProfile | None = None, *, position: int | None = None) -> "SimulatedSmc25":
        """A simulated SMC25 whose switches sit where the Translation Data puts them.

        Home is VP 0; the home-end limit is Home Offset beyond it and the far-end
        limit Track Length beyond that, in the VP direction of ``vp_sign``.
        A "limit" Home Switch Type homes on the home-end limit itself.
        """
        scale, away = geometry.steps_per_cm, geometry.vp_away_sign
        offset = 0 if geometry.home_switch_kind == "limit" else round(geometry.home_offset_cm * scale)
        near = -away * offset
        far = near + away * round(geometry.track_length_cm * scale)
        if position is None:
            position = away * 1000  # just off home, on the travel side
        return cls(profile, position=position, near_limit=near, far_limit=far, home=0)

    @property
    def _low(self) -> int:
        return min(self.near_limit, self.far_limit)

    @property
    def _high(self) -> int:
        return max(self.near_limit, self.far_limit)

    def _shift_counter(self, delta: int) -> None:
        """The counter changes by delta; the switches stay where they are on the track."""
        self.position += delta
        self.near_limit += delta
        self.far_limit += delta
        self.home_position += delta
        if self._motion_target is not None:
            self._motion_target += delta
            self._start_position += delta

    def input_word(self) -> int:
        word = 0xFF
        if self.position == self.near_limit:
            word &= ~(1 << self.NEAR_BIT)
        if self.position == self.far_limit:
            word &= ~(1 << self.FAR_BIT)
        if self.position == self.home_position:
            word &= ~(1 << (self.NEAR_BIT if self.home_position == self.near_limit else self.HOME_BIT))
        return word & 0xFF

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
            if self._zero_on_finish:
                # H1 found the home switch: the counter reads 0 there.
                self._zero_on_finish = False
                self._shift_counter(-self.position)
        else:
            self.position = self._start_position + (traveled if distance > 0 else -traveled)

    def _start_motion(self, target: int, *, slew: bool = False, home: bool = False) -> None:
        self._finish_code = (
            Smc25PollCode.HARD_LIMIT if slew or not self._low <= target <= self._high
            else Smc25PollCode.MOVE_COMPLETE
        )
        self._zero_on_finish = home and self._finish_code is Smc25PollCode.MOVE_COMPLETE
        self._motion_target = max(self._low, min(target, self._high))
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
                # Synthetic active-low switch bits. Real VI mapping is unverified.
                value = self.input_word()
            elif code == "O":
                value = 0
            else:
                value = self.parameters[code]
            self._reply(value)
        elif command in {"Q", "."}:
            self._motion_target = None
            self._zero_on_finish = False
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
        elif command == "S":
            self._start_motion(self._low if self.direction < 0 else self._high, slew=True)
        elif command in {"H0", "H1"}:
            # Travel in the set direction until the home switch; past it lies a limit switch.
            if (self.home_position - self.position) * self.direction >= 0:
                self._start_motion(self.home_position, home=command == "H1")
            else:
                self._start_motion(self._low if self.direction < 0 else self._high, slew=True)
        elif command.startswith("P"):
            self._absolute_target = decode_smc25_position(int(command[1:]))
        elif command.startswith("Z"):
            # Set position register: the counter now reads the written value.
            self._shift_counter(decode_smc25_position(int(command[1:])) - self.position)
        elif command.startswith("@") or command in {"CX", "W"}:
            self.last_maintenance = command
        else:
            prefix = "CH" if command.startswith("CH") else command[0]
            self.parameters[prefix] = int(command[len(prefix):])
            if prefix == "N":
                self._absolute_target = None
