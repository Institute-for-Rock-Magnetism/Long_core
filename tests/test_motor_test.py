"""Motor test service: every LabVIEW manual command path, in simulation only."""

import pytest

from long_core_gui.infrastructure.config import ApplicationConfig, ConfigValidationError, MotorTestLimits
from long_core_gui.infrastructure.protocols import Smc25PollCode, encode_smc25_position
from long_core_gui.infrastructure.serial_transport import MotionAuthorization, TrackCommandDenied
from long_core_gui.infrastructure.simulated_smc25 import SimulatedSmc25
from long_core_gui.services.motor_test import MotorSettings, MotorTestController
from long_core_gui.services.track import TrackError, TrackStopped


def authorize(transport, *commands):
    return MotionAuthorization(transport, frozenset(cmd.encode() + b"\r" for cmd in commands))


def controller(position=1000):
    transport = SimulatedSmc25(position=position)
    transport.open()
    motor = MotorTestController(transport)
    motor.POLL_INTERVAL = 0.005
    return motor, transport


def fast(motor, transport, speed=6000):
    settings = MotorSettings(10, 10, min(1000, speed), speed)
    commands = motor.settings_commands(settings)
    motor.apply_settings(settings, authorization=authorize(transport, *commands))


def test_limits_default_to_labview_manual_values_and_round_trip():
    limits = MotorTestLimits()
    assert (limits.min_accel_decel, limits.max_speed, limits.max_relative_steps) == (10, 6000, 170_000)
    config = ApplicationConfig.from_dict(ApplicationConfig(motor_test=MotorTestLimits(max_speed=12000)).to_dict())
    assert config.motor_test.max_speed == 12000
    assert "motor_test" not in ApplicationConfig().to_dict()  # older builds can still read it
    for bad in ({"max_speed": 12001}, {"max_relative_steps": 15}, {"min_accel_decel": -1}):
        with pytest.raises(ConfigValidationError):
            MotorTestLimits(**bad)


def test_full_status_reads_only():
    motor, transport = controller()
    status = motor.read_full_status()
    assert (status.identity.controller_id, status.status.position, status.outputs) == (35, 1000, 0)
    assert {frame for frame in transport.writes} <= {
        b"?\r", b"%\r", *(f"V{code}\r".encode() for code in "PGNIOADBM")
    }


def test_settings_write_jog_and_hold_with_readback():
    motor, transport = controller()
    settings = MotorSettings(10, 12, 100, 6000, jog=40, hold=5)
    commands = motor.settings_commands(settings)
    assert commands == ("A10", "D12", "B100", "M6000", "J40", "CH5")
    profile = motor.apply_settings(settings, authorization=authorize(transport, *commands))
    assert (profile.accel, profile.decel, profile.base, profile.max_speed) == (10, 12, 100, 6000)
    assert transport.parameters["J"] == 40 and transport.parameters["CH"] == 5
    with pytest.raises(ValueError):
        motor.settings_commands(MotorSettings(10, 10, 100, 6001))
    with pytest.raises(ValueError):
        motor.settings_commands(MotorSettings(9, 10, 100, 500))


def test_settings_need_every_frame_authorized():
    motor, transport = controller()
    settings = MotorSettings(10, 10, 100, 500, jog=40)
    with pytest.raises(TrackCommandDenied):
        motor.apply_settings(settings, authorization=authorize(transport, "A10", "D10", "B100", "M500"))
    assert not any(frame.startswith((b"A", b"J")) for frame in transport.writes)


@pytest.mark.parametrize("wait", [False, True])
@pytest.mark.parametrize("direction", ["+", "-"])
def test_relative_move_go_and_go_wait(direction, wait):
    motor, transport = controller()
    fast(motor, transport)
    commands = motor.relative_commands(600, direction, wait=wait)
    assert commands == (direction, "N600", "GF" if wait else "G")
    result = motor.move_relative(600, direction, wait=wait, authorization=authorize(transport, *commands))
    assert result.position == (1600 if direction == "+" else 400)
    assert result.remaining == 0


def test_relative_move_bounds():
    motor, _ = controller()
    for steps in (0, 5, 15, 170_010):
        with pytest.raises(ValueError):
            motor.relative_commands(steps, "+")


@pytest.mark.parametrize("wait", [False, True])
def test_absolute_move_like_track_utilities_go(wait):
    motor, transport = controller()
    fast(motor, transport)
    commands = motor.absolute_commands(2500, wait=wait)
    assert commands == ("P2500", "GF" if wait else "G")
    result = motor.move_absolute(2500, wait=wait, authorization=authorize(transport, *commands))
    assert result.position == 2500


def test_absolute_negative_target_encodes_counter_and_limit_aborts():
    # The simulator's home switch is at VP 0, so travel past it ends at the limit.
    motor, transport = controller(position=0)
    fast(motor, transport)
    commands = motor.absolute_commands(-300)
    assert commands[0] == f"P{encode_smc25_position(-300)}"
    with pytest.raises(TrackError) as error:
        motor.move_absolute(-300, authorization=authorize(transport, *commands))
    assert error.value.code == 6512
    assert transport.writes[-1] == b".\r" and motor.refresh_required


def test_absolute_move_respects_distance_limit():
    transport = SimulatedSmc25(position=0)
    transport.open()
    motor = MotorTestController(transport, MotorTestLimits(max_relative_steps=1000))
    commands = motor.absolute_commands(5000)
    with pytest.raises(ValueError):
        motor.move_absolute(5000, authorization=authorize(transport, *commands))
    assert b"G\r" not in transport.writes


@pytest.mark.parametrize("mode", [0, 1])
def test_home_modes_zero_the_counter(mode):
    motor, transport = controller(position=800)
    commands = motor.home_commands(mode, direction="-")
    assert commands[-2:] == ("-", f"H{mode}")
    assert commands[:4] == ("A10", "D10", "B50", "M1000")  # Find Home Switch.vi
    result = motor.home(mode, direction="-", authorization=authorize(transport, *commands))
    assert result.position == 0


@pytest.mark.parametrize(("direction", "end"), [("-", 0), ("+", SimulatedSmc25.FAR_LIMIT)])
def test_slew_to_limit_requires_refresh_afterwards(direction, end):
    motor, transport = controller(position=SimulatedSmc25.FAR_LIMIT - 400 if direction == "+" else 400)
    fast(motor, transport, speed=2000)
    commands = motor.slew_commands(direction)
    assert commands == (direction, "S")
    result = motor.slew_to_limit(direction, authorization=authorize(transport, *commands))
    assert result.poll is Smc25PollCode.HARD_LIMIT and result.position == end
    assert motor.refresh_required and not motor.homed
    relative = motor.relative_commands(100, "+")
    with pytest.raises(TrackError):
        motor.move_relative(100, "+", authorization=authorize(transport, *relative))
    motor.read_status()
    assert not motor.refresh_required


def test_slew_refuses_fast_profile_before_any_motion_frame():
    motor, transport = controller()
    fast(motor, transport, speed=6000)
    commands = motor.slew_commands("+")
    with pytest.raises(TrackError):
        motor.slew_to_limit("+", authorization=authorize(transport, *commands))
    assert b"S\r" not in transport.writes and b"+\r" not in transport.writes


def test_set_position_register_verifies_vp_and_clears_home():
    motor, transport = controller(position=0)
    home = motor.home_commands(1, direction="-")
    motor.home(1, direction="-", authorization=authorize(transport, *home))
    assert motor.homed
    commands = motor.position_register_commands(-25)
    assert commands == (f"Z{encode_smc25_position(-25)}",)
    assert motor.set_position_register(-25, authorization=authorize(transport, *commands)) == -25
    assert not motor.homed


def test_expert_frames_refuse_motion_starters_and_report_polls():
    motor, transport = controller()
    for frame in ("G", "GF", "H0", "H1", "S", "ZSSA", "ALC", "Q"):
        with pytest.raises(ValueError):
            motor.check_expert_frames((frame,))
    frames = ("@0", "CX", "W", "J10", "+", "P1200")
    results = motor.send_frames(frames, authorization=authorize(transport, *frames))
    assert [r.command for r in results] == list(frames)
    assert all(r.poll is Smc25PollCode.NORMAL for r in results)
    assert transport.position == 1000  # nothing moved


def test_stop_during_go_and_wait_aborts_monitor():
    from threading import Thread
    motor, transport = controller()
    settings = MotorSettings(10, 10, 50, 50)
    motor.apply_settings(settings, authorization=authorize(transport, *motor.settings_commands(settings)))
    commands = motor.relative_commands(1000, "+", wait=True)
    errors = []

    def run():
        try:
            motor.move_relative(1000, "+", wait=True, authorization=authorize(transport, *commands))
        except Exception as exc:
            errors.append(exc)

    worker = Thread(target=run)
    worker.start()
    while b"GF\r" not in transport.writes:
        pass
    motor.stop()
    worker.join(5)
    assert not worker.is_alive()
    assert isinstance(errors[0], TrackStopped)
    assert transport.writes[-1] in (b"Q\r", b"%\r", b"VP\r", b"VG\r")


def test_go_wait_drains_queued_poll_replies_before_reading_vp():
    class QueuingSmc25(SimulatedSmc25):
        """Answers % during GF late, after motion, one reply per unanswered poll."""

        def _advance(self):
            # Travel at half of M so the page polls while status is inhibited.
            speed = self.parameters["M"]
            self.parameters["M"] = speed // 2
            try:
                super()._advance()
            finally:
                self.parameters["M"] = speed

        def _handle(self, command):
            if command == "%" and self._inhibit_status:
                self.queued = getattr(self, "queued", 0) + 1
                return
            if command == "%" and getattr(self, "queued", 0):
                self._reply(*["5"] * self.queued)
                self.queued = 0
            super()._handle(command)

    transport = QueuingSmc25()
    transport.open()
    motor = MotorTestController(transport)
    motor.POLL_INTERVAL = 0.005
    fast(motor, transport, speed=200)
    commands = motor.relative_commands(100, "+", wait=True)
    result = motor.move_relative(100, "+", wait=True, authorization=authorize(transport, *commands))
    assert result.position == 1100
    capture = motor.drain_capture()
    assert any(step.command == "(late %)" for step in capture.steps)


def test_capture_includes_inhibited_polls():
    motor, transport = controller()
    fast(motor, transport, speed=500)
    commands = motor.relative_commands(100, "+", wait=True)
    motor.move_relative(100, "+", wait=True, authorization=authorize(transport, *commands))
    capture = motor.drain_capture()
    assert capture is not None
    assert any(step.command == "GF" for step in capture.steps)
