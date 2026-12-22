import queue
import threading
import time

import pytest

from odysseus_raspberry_pi.comm import ArduinoSerialComm, ArduinoStatus, parse_status_line
from odysseus_raspberry_pi.control import MotorCMD, MotorCMDType
from odysseus_raspberry_pi.services.sensors import get_distance_reading


class FakeSerial:
    """Stands in for serial.Serial: lines pushed with feed() are returned by readline()."""

    def __init__(self, port, baudrate, timeout):
        self.timeout = timeout
        self.lines: queue.Queue[bytes] = queue.Queue()
        self.written: list[bytes] = []
        self.closed = False

    def feed(self, line: str) -> None:
        self.lines.put(line.encode() + b"\r\n")

    def readline(self) -> bytes:
        try:
            return self.lines.get(timeout=self.timeout)
        except queue.Empty:
            return b""

    def write(self, data: bytes) -> int:
        self.written.append(data)
        return len(data)

    def close(self) -> None:
        self.closed = True


@pytest.fixture
def link():
    comm = ArduinoSerialComm(port="fake", timeout=0.01, serial_factory=FakeSerial)
    yield comm, comm.serial
    comm.close()


def wait_for(predicate, timeout=1.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.005)
    return False


def test_parse_status_line():
    assert parse_status_line("STATUS 1234 120 -80 43.2 -1.0") == ArduinoStatus(1234, 120, -80, 43.2, -1.0)


@pytest.mark.parametrize(
    "line",
    ["STATUS 120 100 43.2 185.7", "STATUS 1 2 3 4 5 6", "STATUS a 1 2 3.0 4.0", "OK 1 2"],
)
def test_parse_status_line_rejects_malformed(line):
    with pytest.raises(ValueError):
        parse_status_line(line)


def test_commands_are_written_as_protocol_lines(link):
    comm, port = link
    comm.set_motor_speed(MotorCMD(l=200, r=-200, cmd_type=MotorCMDType.SET))
    comm.stop()
    assert port.written == [b"SET 200 -200\n", b"STOP\n"]


def test_reader_keeps_the_latest_status_and_skips_other_lines(link):
    comm, port = link
    assert comm.latest_status() is None

    for line in ["READY", "STATUS 200 0 0 50.0 80.0", "WATCHDOG STOP", "garbage", "STATUS 400 10 20 30.5 -1.0"]:
        port.feed(line)

    assert wait_for(lambda: comm.latest_status() == ArduinoStatus(400, 10, 20, 30.5, -1.0))
    assert get_distance_reading(comm).front_cm == 30.5


def test_status_older_than_max_age_is_not_returned(link):
    comm, port = link
    port.feed("STATUS 200 0 0 50.0 80.0")
    assert wait_for(lambda: comm.latest_status() is not None)

    time.sleep(0.05)
    assert comm.latest_status(max_age_s=0.01) is None


def test_distance_reading_fails_without_status(link):
    comm, _ = link
    with pytest.raises(ValueError):
        get_distance_reading(comm)


def test_concurrent_writes_are_not_interleaved(link):
    comm, port = link
    threads = [
        threading.Thread(target=lambda: [comm.set_motor_speed(MotorCMD(l=1, r=1, cmd_type=MotorCMDType.SET)) for _ in range(200)])
        for _ in range(4)
    ]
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
