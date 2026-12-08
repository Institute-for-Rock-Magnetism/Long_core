"""SMC25 commissioning tests. All wire I/O uses in-memory doubles."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import sys
from threading import Event
from types import SimpleNamespace

import pytest

from long_core_gui.infrastructure.config import ApplicationConfig, InstrumentConfig, Subsystem, TrackCommissioningLimits
from long_core_gui.infrastructure.probe import ProbeCommandDenied, ProbeSession
from long_core_gui.infrastructure.protocols import (
    ProtocolValidationError, SampleHandlerCommands as Cmd, Smc25PollCode,
    decode_smc25_position, encode_smc25_position, parse_smc25_poll,
)
from long_core_gui.infrastructure.serial_transport import (
    MotionAuthorization, PySerialTransport, TrackCommandDenied, TransportError,
)
from long_core_gui.infrastructure.simulated_smc25 import SimulatedSmc25
from long_core_gui.services.track import TrackController, TrackError, TrackProfile, TrackStopped


def authorize(transport, *commands, ttl=120):
    return MotionAuthorization(transport, frozenset(cmd.encode() + b"\r" for cmd in commands), ttl)


def controller(fake=None):
    transport = fake or SimulatedSmc25()
    transport.open()
    track = TrackController(transport)
    track.POLL_INTERVAL = 0.005
    return track, transport


def stage(track, transport, steps=100, direction="+"):
    return track.stage_relative_move(steps, direction, authorization=authorize(transport, direction, f"N{steps}"))


@pytest.mark.parametrize(("builder", "minimum", "maximum", "prefix"), [
    (Cmd.acceleration, 0, 127, "A"),
    (Cmd.deceleration, 0, 127, "D"),
    (Cmd.base_rate, 50, 5000, "B"),
    (Cmd.maximum_speed, 50, 12000, "M"),
    (Cmd.relative_move, 0, 16777215, "N"),
    (Cmd.absolute_move, 0, 16777215, "P"),
    (Cmd.slow_jog_speed, 0, 255, "J"),
    (Cmd.hold_time, 0, 127, "CH"),
    (Cmd.home, 0, 1, "H"),
])
def test_builder_bounds_and_decimal_fields(builder, minimum, maximum, prefix):
    assert builder(minimum) == f"{prefix}{minimum}"
    assert builder(maximum) == f"{prefix}{maximum}"
    for invalid in (minimum - 1, maximum + 1, 0.5, True):
        with pytest.raises(ProtocolValidationError):
            builder(invalid)


def test_verify_and_poll():
    assert Cmd.remaining_steps() == "VG"
    assert Cmd.slew("-") == ("-", "S")
    for code in "PGNIOADBM":
        assert Cmd.verify(code) == f"V{code}"
    for code in ("", "PG", "X"):
        with pytest.raises(ProtocolValidationError):
            Cmd.verify(code)
    assert [parse_smc25_poll(f"{s}\r\n").value for s in "012345678G"] == list("012345678G")
    with pytest.raises(ProtocolValidationError):
        parse_smc25_poll("9")


@pytest.mark.parametrize(("counter", "signed"), [
    (0, 0), (8388607, 8388607), (8388608, -8388608), (16777215, -1),
])
def test_signed_positions(counter, signed):
    assert decode_smc25_position(counter) == signed
    assert encode_smc25_position(signed) == counter


def test_track_guard_exact_frames_only():
    _, transport = controller()
    for command in ("?", "%", *(f"V{code}" for code in "PGNIOADBM")):
        transport.write(command)
    for command in ("+", "-", "G", "GF", "H0", "H1", "N100", "P100", "M12000", "B100", "S", "V", "ZSSA"):
        with pytest.raises(TrackCommandDenied):
            transport.write(command)
    authorization = authorize(transport, "G", "ZSSA", "ALC", "M12001", "Z0", "CX")
    for command in ("H1", "ZSSA", "ALC", "M12001", "Z0", "CX"):
        with pytest.raises(TrackCommandDenied):
            transport.write(command, authorization=authorization)
    transport.write("G", authorization=authorization)
    transport.write("Q")
    transport.write(".")
    assert transport.writes[-3:] == (b"G\r", b"Q\r", b".\r")
    with pytest.raises(TrackCommandDenied):
        transport.write("G", authorization=authorization)
    with pytest.raises(ProbeCommandDenied):
        ProbeSession(Subsystem.TRACK, transport).run_custom(".")


def test_unused_track_writes_are_denied_even_if_authorized():
    _, transport = controller()
    commands = ("S", "GF", "H0", "P100", "J50", "CH10")
    authorization = authorize(transport, *commands)
    for command in commands:
        with pytest.raises(TrackCommandDenied):
            transport.write(command, authorization=authorization)
    assert transport.writes == ()


def test_authorization_bound_to_transport_session_and_time(monkeypatch):
    now = 50
    monkeypatch.setattr("long_core_gui.infrastructure.serial_transport.monotonic", lambda: now)
    _, first = controller()
    _, second = controller()
    authorization = authorize(first, "H1", ttl=1)
    with pytest.raises(TrackCommandDenied):
        second.write("H1", authorization=authorization)
    now += 1
    with pytest.raises(TrackCommandDenied):
        first.write("H1", authorization=authorization)
    authorization = authorize(first, "H1")
    first.close()
    first.open()
    with pytest.raises(TrackCommandDenied):
        first.write("H1", authorization=authorization)
    assert first.writes == second.writes == ()


def test_real_open_checks_env_and_verified_framing_before_serial(monkeypatch):
    def forbidden(**_):
        pytest.fail("A test tried to open a real serial port")

    monkeypatch.setitem(sys.modules, "serial", SimpleNamespace(Serial=forbidden))
    monkeypatch.delenv("LONG_CORE_HARDWARE", raising=False)
    profile = InstrumentConfig().profile(Subsystem.TRACK)
    with pytest.raises(TransportError, match="LONG_CORE_HARDWARE=1"):
        PySerialTransport(profile).open()
    monkeypatch.setenv("LONG_CORE_HARDWARE", "1")
    with pytest.raises(TrackCommandDenied, match="1200"):
        PySerialTransport(replace(profile, baudrate=9600)).open()


def test_identity_rejects_unsupported_controller_before_writes():
    class WrongIdentity(SimulatedSmc25):
        def _handle(self, command):
            if command == "?":
                self._reply(26, 106)
            else:
                super()._handle(command)

    track, transport = controller(WrongIdentity())
    with pytest.raises(TrackError, match="6511"):
        stage(track, transport)
    assert transport.writes == (b"?\r",)


def test_profile_readback_stage_and_poll_completion():
    track, transport = controller()
    assert track.verify_identity().controller_id == 35
    profile = TrackProfile(50, 51, 100, 500)
    assert track.set_profile(50, 51, 100, 500, authorization=authorize(transport, *profile.commands)) == profile
    before = track.read_status()
    assert before.profile == profile
    assert stage(track, transport).signed_steps == 100
    assert transport.writes[-4:] == (b"+\r", b"N100\r", b"%\r", b"VN\r")
    assert b"G\r" not in transport.writes
    result = track.go(authorization=authorize(transport, "G"))
    assert result.poll is Smc25PollCode.MOVE_COMPLETE
    assert (result.position, result.remaining) == (before.position + 100, 0)
    assert track.read_status().poll is Smc25PollCode.NORMAL  # % consumes 5.
    capture = track.drain_capture()
    assert [step.tx_hex for step in capture.steps] == [frame.hex(" ") for frame in transport.writes]
    assert capture.steps[0].rx_text == "35\r\n106\r\n"
    assert track.drain_capture() is None


def test_stage_readback_mismatch_cannot_go():
    class BadReadback(SimulatedSmc25):
        def _handle(self, command):
            if command == "VN":
                self._reply(111)
            else:
                super()._handle(command)

    track, transport = controller(BadReadback())
    with pytest.raises(TrackError, match="VN reported 111"):
        stage(track, transport)
    with pytest.raises(TrackError, match="stage and verify"):
        track.go(authorization=authorize(transport, "G"))
    assert b"G\r" not in transport.writes


def test_hard_limit_aborts_immediately():
    track, transport = controller(SimulatedSmc25(position=20))
    track.home(authorization=authorize(transport, *track.home_commands()))
    assert track.homed
    transport.position = SimulatedSmc25.FAR_LIMIT - 10
    stage(track, transport)
    with pytest.raises(TrackError, match="6512.*hard limit"):
        track.go(authorization=authorize(transport, "G"))
    assert transport.writes[-2:] == (b"%\r", b".\r")
    capture = track.drain_capture(ok=False)
    assert capture.steps[-2].rx_text == "7\r\n"
    assert_motion_requires_refresh(track, transport)


def assert_motion_requires_refresh(track, transport):
    assert track.refresh_required
    assert not track.homed
    assert track.staged_move is None
    writes = transport.writes
    with pytest.raises(TrackError, match="Refresh track status"):
        stage(track, transport)
    with pytest.raises(TrackError, match="Refresh track status"):
        track.home(authorization=authorize(transport, *track.home_commands()))
    assert transport.writes == writes
    track.read_status()
    assert not track.refresh_required
    assert not track.homed
    assert stage(track, transport).signed_steps == 100


@pytest.mark.parametrize("code", [1, 2, 3, 4, 9001])
def test_motion_controller_error_or_reply_timeout_aborts(code):
    class FailedMove(SimulatedSmc25):
        def _handle(self, command):
            if command == "G":
                self._pending = Smc25PollCode(str(code)) if code != 9001 else Smc25PollCode.INDEXING
            elif not (command == "%" and self._pending is Smc25PollCode.INDEXING):
                super()._handle(command)

    track, transport = controller(FailedMove())
    stage(track, transport)
    with pytest.raises(TrackError) as exc:
        track.go(authorization=authorize(transport, "G"))
    assert exc.value.code == (9001 if code == 9001 else 6500 + code)
    assert transport.writes[-1] == b".\r"


def test_motion_deadline_aborts(monkeypatch):
    now = 10
    monkeypatch.setattr("long_core_gui.services.track.monotonic", lambda: now)

    class Stalled(SimulatedSmc25):
        def _handle(self, command):
            nonlocal now
            if command == "G":
                self._pending = Smc25PollCode.INDEXING
            elif command == "%" and self._pending is Smc25PollCode.INDEXING:
                now += 9  # 100 steps at base 100 yields a deadline of 3 * 1 + 5 seconds.
                self._reply("G")
            else:
                super()._handle(command)

    track, transport = controller(Stalled())
    stage(track, transport)
    with pytest.raises(TrackError, match="6509.*deadline"):
        track.go(authorization=authorize(transport, "G"))
    assert transport.writes[-1] == b".\r"


def test_stop_interrupts_active_move_during_blocking_serial_read():
    transport = PySerialTransport(InstrumentConfig().profile(Subsystem.TRACK))
    fake = SimulatedSmc25()
    fake.open()
    entered_read = Event()
    release_read = Event()
    sent_go = Event()

    class FakeConnection:
        is_open = True

        def write(self, frame):
            command = frame.decode().removesuffix("\r")
            # The double already represents the authorized device-side wire.
            with fake._lock:
                fake._advance()
                fake._handle(command)
            if command == "G":
                sent_go.set()
            fake._writes.append(frame)
            return len(frame)

        def read_until(self, _):
            if sent_go.is_set() and not entered_read.is_set():
                entered_read.set()
                assert release_read.wait(3)
            return fake.read_raw_until().encode()

    # Inject an in-memory connection. PySerialTransport.open() is never called.
    transport._serial = FakeConnection()
    track = TrackController(transport)
    stage(track, transport, steps=2000)
    with ThreadPoolExecutor(max_workers=2) as pool:
        move = pool.submit(track.go, authorization=authorize(transport, "G"))
        try:
            assert entered_read.wait(2)
            pool.submit(track.stop).result(timeout=1)
            assert fake.writes[-1] == b"Q\r"
        finally:
            release_read.set()
        with pytest.raises(TrackStopped):
            move.result(timeout=2)
    assert fake.position < 3000
    assert track.staged_move is None


@pytest.mark.parametrize("steps", [0, 9, 15, 2001, 2010])
def test_service_enforces_relative_move_limits(steps):
    track, transport = controller()
    with pytest.raises(ValueError, match="multiple of 10"):
        stage(track, transport, steps)
    assert not transport.writes


@pytest.mark.parametrize("values", [(19, 20, 50, 200), (20, 19, 50, 200), (20, 20, 50, 2001), (20, 20, 500, 200)])
def test_service_enforces_profile_limits(values):
    track, transport = controller()
    with pytest.raises(ValueError):
        track.set_profile(*values, authorization=authorize(transport, *TrackProfile(*values).commands))
    assert not transport.writes


def test_go_checks_current_profile_and_consumes_stage():
    track, transport = controller()
    stage(track, transport)
    transport.parameters["M"] = 5235  # Profile seen in the live read-only capture.
    with pytest.raises(ValueError, match="M at most 2000"):
        track.go(authorization=authorize(transport, "G"))
    assert track.staged_move is None
    assert b"G\r" not in transport.writes


def test_home_starts_immediately_and_gates_session_absolute_staging():
    track, transport = controller(SimulatedSmc25(position=20))
    with pytest.raises(TrackError, match="establish home"):
        track.stage_absolute_move(100, authorization=authorize(transport, "+", "N100"))
    result = track.home(authorization=authorize(transport, *track.home_commands()))
    assert result.poll is Smc25PollCode.MOVE_COMPLETE
    assert result.position == 0
    assert track.homed
    assert b"H1\r" in transport.writes
    assert b"G\r" not in transport.writes
    assert track.read_status().inputs == 0xFE
    track.stage_absolute_move(100, authorization=authorize(transport, "+", "N100"))
    transport.close()
    transport.open()
    assert not track.homed
    assert track.staged_move is None
    with pytest.raises(TrackError, match="establish home"):
        track.stage_absolute_move(100, authorization=authorize(transport, "+", "N100"))


def test_home_rejects_completion_away_from_zero():
    class WrongHomePosition(SimulatedSmc25):
        def _handle(self, command):
            if command == "H1":
                self._pending = Smc25PollCode.MOVE_COMPLETE
            else:
                super()._handle(command)

    track, transport = controller(WrongHomePosition(position=100))
    with pytest.raises(TrackError, match="6509.*VP = 100"):
        track.home(authorization=authorize(transport, *track.home_commands()))
    assert transport.writes[-1] == b".\r"
    assert not track.homed


def test_positive_home_requires_explicit_permission_before_writes():
    track, transport = controller()
    authorization = authorize(transport, *track.home_commands(direction="+"))
    with pytest.raises(TrackError, match="6507.*explicit confirmation"):
        track.home(direction=1, authorization=authorization)
    assert transport.writes == ()


class ScriptedHome(SimulatedSmc25):
    def __init__(self, *, position, positions):
        super().__init__(position=position)
        self.home_positions = iter(positions)
        self.homing = False

    def _handle(self, command):
        if command == "H1":
            self.homing = True
        elif command == "%" and self.homing:
            self.position = next(self.home_positions)
            if self.position == 0:
                self._pending = Smc25PollCode.MOVE_COMPLETE
                self.homing = False
                super()._handle(command)
            else:
                self._reply(Smc25PollCode.INDEXING.value)
        elif command == "VG" and self.homing:
            self._reply(abs(self.position))
        else:
            super()._handle(command)


@pytest.mark.parametrize(("direction", "positions"), [
    ("-", [-100, -400, -150, 0]),
    ("+", [100, 400, 150, 0]),
])
def test_home_completes_after_overshoot_and_backoff(direction, positions):
    track, transport = controller(ScriptedHome(position=0, positions=positions))
    authorization = authorize(transport, *track.home_commands(direction=direction))
    result = track.home(direction=direction, allow_positive=direction == "+", authorization=authorization)
    assert result.poll is Smc25PollCode.MOVE_COMPLETE
    assert result.position == 0
    assert track.homed
    assert b".\r" not in transport.writes


@pytest.mark.parametrize(("direction", "start", "positions"), [
    ("-", 0, [200, 201]),
    ("+", 0, [-200, -201]),
    ("-", -1000, [-800, -799]),
    ("+", 1000, [800, 799]),
])
def test_home_aborts_when_vp_moves_more_than_200_steps_away(direction, start, positions):
    track, transport = controller(ScriptedHome(position=start, positions=[*positions, 0]))
    authorization = authorize(transport, *track.home_commands(direction=direction))
    with pytest.raises(TrackError, match=rf"6507.*moving away from home.*{positions[-1]}"):
        track.home(direction=direction, allow_positive=direction == "+", authorization=authorization)
    assert transport.writes[-7:] == (b"H1\r", b"%\r", b"VP\r", b"VG\r", b"%\r", b"VP\r", b".\r")
    assert_motion_requires_refresh(track, transport)


def test_tighter_commissioning_limits_round_trip_and_apply():
    limits = TrackCommissioningLimits(min_relative_steps=20, max_relative_steps=100, min_accel_decel=40, max_speed=300)
    config = ApplicationConfig(track_commissioning=limits)
    assert ApplicationConfig.from_dict(config.to_dict()).track_commissioning == limits
    fake = SimulatedSmc25()
    fake.open()
    track = TrackController(fake, limits)
    with pytest.raises(ValueError):
        stage(track, fake, 110)
    assert track.home_commands() == ("A40", "D40", "B50", "M300", "-", "H1")
