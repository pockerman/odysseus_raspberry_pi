import queue

import pytest

from odysseus_raspberry_pi.comm import ArduinoSerialComm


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
