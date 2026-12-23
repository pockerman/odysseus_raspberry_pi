import threading
import time

import pytest

from odysseus_raspberry_pi.comm import ArduinoFault, ArduinoStatus, parse_status_line
from odysseus_raspberry_pi.control import MotorCMD, MotorCMDType

STATUS = '{"motors":{"left":%s,"right":%s},"encoders":{"left":%s,"right":%s}}'


def wait_for(predicate, timeout=1.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.005)
    return False


def test_parse_status_line():
    assert parse_status_line(STATUS % ("12.5", "-3.0", "1234", "-56")) == ArduinoStatus(12.5, -3.0, 1234, -56)


def test_parse_status_line_accepts_integer_speeds():
    assert parse_status_line(STATUS % ("0", "7", "0", "0")) == ArduinoStatus(0.0, 7.0, 0, 0)


@pytest.mark.parametrize(
    "line",
    [
        STATUS % ("1.0", "2.0", "3.5", "4"),  # count is not an integer
        STATUS % ('"1"', "2.0", "3", "4"),  # speed is a string
        STATUS % ("true", "2.0", "3", "4"),  # speed is a boolean
        '{"motors":{"left":1.0,"right":2.0}}',  # no encoders
        '{"motors":{"left":1.0},"encoders":{"left":1,"right":2}}',  # no right motor
        '{"motors":[1,2],"encoders":{"left":1,"right":2}}',
        "[1, 2]",
        "STATUS 1234 120 -80",  # the previous text format
        "{not json",
    ],
)
def test_parse_status_line_rejects_malformed(line):
    with pytest.raises(ValueError):
        parse_status_line(line)


def test_commands_are_written_as_protocol_lines(link):
    comm, port = link
    comm.set_motor_speed(MotorCMD(l=100, r=-100, cmd_type=MotorCMDType.SET))
    assert comm.last_command.l == 100
    comm.stop()
    assert port.written == [b"SET 100 -100\n", b"STOP\n"]
    assert comm.last_command.is_stop


def test_reader_keeps_the_latest_status_and_skips_other_lines(link):
    comm, port = link
    assert comm.latest_status() is None

    for line in [
        '{"event":"ready"}',
        STATUS % ("1.0", "2.0", "10", "20"),
        '{"event":"watchdog_stop"}',
        '{"error":"unknown_command"}',
        "garbage",
        STATUS % ("bad", "2.0", "10", "20"),
        STATUS % ("30.5", "-4.0", "300", "-400"),
    ]:
        port.feed(line)

    assert wait_for(lambda: comm.latest_status() == ArduinoStatus(30.5, -4.0, 300, -400))
    assert comm.fault is None


def test_fault_is_kept_until_cleared(link):
    comm, port = link
    port.feed('{"fault":"wrong_direction","wheel":"right"}')
    assert wait_for(lambda: comm.fault is not None)
    assert comm.fault == ArduinoFault(reason="wrong_direction", wheel="right")

    port.feed(STATUS % ("0", "0", "0", "0"))
    assert wait_for(lambda: comm.latest_status() is not None)
    assert comm.fault is not None

    comm.clear_fault()
    assert comm.fault is None


@pytest.mark.parametrize(
    "line", ['{"event":"watchdog_stop"}', '{"event":"ready"}', '{"fault":"no_speed","wheel":"left"}']
)
def test_target_is_zeroed_when_the_arduino_stops_on_its_own(link, line):
    comm, port = link
    comm.set_motor_speed(MotorCMD(l=60, r=-30, cmd_type=MotorCMDType.SET))
    port.feed(line)
    assert wait_for(lambda: comm.last_command.is_stop)


def test_status_older_than_max_age_is_not_returned(link):
    comm, port = link
    port.feed(STATUS % ("0", "0", "0", "0"))
    assert wait_for(lambda: comm.latest_status() is not None)

    time.sleep(0.05)
    assert comm.latest_status(max_age_s=0.01) is None


def test_concurrent_writes_are_not_interleaved(link):
    comm, port = link

    def send_many():
        for _ in range(200):
            comm.set_motor_speed(MotorCMD(l=1, r=1, cmd_type=MotorCMDType.SET))

    threads = [threading.Thread(target=send_many) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(port.written) == 800
    assert set(port.written) == {b"SET 1 1\n"}


def test_link_reports_closed_after_close(link):
    comm, port = link
    assert comm.is_open
    comm.close()
    assert not comm.is_open
    assert port.closed


def test_estop_and_resume_are_sent_and_tracked(link):
    comm, port = link
    comm.set_motor_speed(MotorCMD(l=60, r=60, cmd_type=MotorCMDType.SET))
    comm.emergency_stop()
    assert port.written[-1] == b"ESTOP\n"
    assert comm.last_command.is_stop

    port.feed('{"event":"estop"}')
    assert wait_for(lambda: comm.estopped)
    comm.resume()
    assert port.written[-1] == b"RESUME\n"
    port.feed('{"event":"resumed"}')
    assert wait_for(lambda: not comm.estopped)


def test_reset_clears_the_reported_estop(link):
    comm, port = link
    port.feed('{"event":"estop"}')
    assert wait_for(lambda: comm.estopped)
    port.feed('{"event":"ready"}')
    assert wait_for(lambda: not comm.estopped)
