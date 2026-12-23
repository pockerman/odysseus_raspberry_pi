"""The drive and status endpoints, called directly with a fake serial link."""

import time

import pytest

import odysseus_raspberry_pi.server.arduino as arduino_module
from odysseus_raspberry_pi.control import MAX_RPM
from odysseus_raspberry_pi.server.manual_drive import router
from odysseus_raspberry_pi.server.manual_drive.router import DriveCommand, drive, estop, resume, status


@pytest.fixture(autouse=True)
def no_estop():
    router._estop.clear()
    yield
    router._estop.clear()


@pytest.fixture
def robot(link, monkeypatch):
    comm, port = link
    monkeypatch.setattr(arduino_module, "_arduino", comm)
    return comm, port


def wait_for(predicate, timeout=1.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.005)
    return False


def test_drive_converts_percent_to_rpm(robot):
    _, port = robot
    assert drive(DriveCommand(left_speed=100, right_speed=-50)) == {"status": "ok"}
    assert port.written == [f"SET {MAX_RPM} {-MAX_RPM // 2}\n".encode()]


def test_releasing_the_stick_sends_stop(robot):
    _, port = robot
    drive(DriveCommand(left_speed=0, right_speed=0))
    assert port.written == [b"STOP\n"]


def test_fault_blocks_motion_until_the_stick_is_released(robot):
    comm, port = robot
    port.feed('{"fault":"no_speed","wheel":"left"}')
    assert wait_for(lambda: comm.fault is not None)

    reply = drive(DriveCommand(left_speed=50, right_speed=50))
    assert reply == {"status": "fault", "fault": {"reason": "no_speed", "wheel": "left"}}
    assert port.written == [b"STOP\n"]

    drive(DriveCommand(left_speed=0, right_speed=0))
    assert comm.fault is None
    assert drive(DriveCommand(left_speed=50, right_speed=50)) == {"status": "ok"}
    assert port.written[-1] == f"SET {MAX_RPM // 2} {MAX_RPM // 2}\n".encode()


def test_status_reports_target_measured_and_encoders(robot):
    comm, port = robot
    assert status()["status"] == "no data"

    drive(DriveCommand(left_speed=50, right_speed=50))
    port.feed('{"motors":{"left":58.2,"right":61.0},"encoders":{"left":1500,"right":1490}}')
    assert wait_for(lambda: comm.latest_status() is not None)

    assert status() == {
        "status": "ok",
        "max_rpm": MAX_RPM,
        "estop": False,
        "target": {"left": MAX_RPM // 2, "right": MAX_RPM // 2},
        "fault": None,
        "motors": {"left": 58.2, "right": 61.0},
        "encoders": {"left": 1500, "right": 1490},
    }


def test_endpoints_report_a_missing_arduino(monkeypatch):
    monkeypatch.setattr(router, "get_arduino_serial_comm", lambda: None)
    assert drive(DriveCommand(left_speed=10, right_speed=10)) == {"status": "arduino not connected"}
    assert status() == {"status": "arduino not connected", "estop": False}


def test_estop_brakes_and_blocks_driving_until_resume(robot):
    comm, port = robot
    drive(DriveCommand(left_speed=50, right_speed=50))
    assert estop() == {"status": "estopped"}
    assert port.written[-1] == b"ESTOP\n"
    assert comm.last_command.is_stop
    assert status()["estop"] is True

    port.feed('{"event":"estop"}')
    assert wait_for(lambda: comm.estopped)
    sent = len(port.written)
    assert drive(DriveCommand(left_speed=50, right_speed=50)) == {"status": "estopped"}
    assert len(port.written) == sent, "nothing is sent while the Arduino reports it is estopped"

    assert resume() == {"status": "ok"}
    assert port.written[-1] == b"RESUME\n"
    assert status()["estop"] is False
    assert drive(DriveCommand(left_speed=50, right_speed=50)) == {"status": "ok"}
    assert port.written[-1] == f"SET {MAX_RPM // 2} {MAX_RPM // 2}\n".encode()


def test_estop_is_re_engaged_after_an_arduino_reset(robot):
    comm, port = robot
    estop()
    port.feed('{"event":"estop"}')
    assert wait_for(lambda: comm.estopped)
    port.feed('{"event":"ready"}')
    assert wait_for(lambda: not comm.estopped)

    assert drive(DriveCommand(left_speed=50, right_speed=50)) == {"status": "estopped"}
    assert port.written[-1] == b"ESTOP\n"


def test_estop_latches_even_without_an_arduino(monkeypatch):
    monkeypatch.setattr(router, "get_arduino_serial_comm", lambda: None)
    assert estop() == {"status": "estopped", "arduino": "not connected"}
    assert drive(DriveCommand(left_speed=50, right_speed=50)) == {"status": "estopped"}
    assert status() == {"status": "arduino not connected", "estop": True}
