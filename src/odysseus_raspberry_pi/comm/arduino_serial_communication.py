import logging
import threading

import serial

from .arduino_link import ArduinoLink

logger = logging.getLogger(__name__)


class ArduinoSerialComm(ArduinoLink):
    """
    USB serial link to the Arduino: commands are written as lines, and a background
    thread reads the Arduino's JSON lines. See ArduinoLink for the protocol.
    """

    def __init__(self, port: str, baudrate: int = 115200, timeout: float = 0.1, serial_factory=serial.Serial):
        """
        Open the serial connection to the Arduino and start reading from it.

        :param port: Serial device path the Arduino is connected to, e.g. "/dev/ttyACM0"
        :param baudrate: Baud rate, must match the Arduino sketch
        :param timeout: Read timeout, in seconds; bounds how long close() waits for the reader
        :param serial_factory: Callable that opens the port; replaced in tests
        """
        super().__init__()
        self.serial = serial_factory(port=port, baudrate=baudrate, timeout=timeout)
        self._closing = threading.Event()
        self._reader = threading.Thread(target=self._read_loop, name="arduino-serial-reader", daemon=True)
        self._reader.start()

    @property
    def is_open(self) -> bool:
        """False once the port has been closed or the reader has failed, e.g. after an unplug."""
        return self._reader.is_alive() and not self._closing.is_set()

    def _send(self, line: str) -> None:
        self.serial.write(line.encode())

    def close(self) -> None:
        """
        Stop the reader thread and close the serial connection.
        """
        self._closing.set()
        self._reader.join(timeout=2.0)
        self.serial.close()

    def _read_loop(self) -> None:
        while not self._closing.is_set():
            try:
                raw = self.serial.readline()
            except (serial.SerialException, OSError, TypeError) as e:
                # pyserial raises TypeError when the port is closed under it.
                if not self._closing.is_set():
                    logger.error("Serial link to the Arduino failed: %s", e)
                return
            if raw:
                self._handle_line(raw.decode(errors="replace").strip())
