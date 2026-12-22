import logging
import threading
import time
from dataclasses import dataclass

import serial

from odysseus_raspberry_pi.control import MotorCMD

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ArduinoStatus:
    """One ``STATUS`` line sent by the Arduino firmware (``arduino/odysseus``)."""

    arduino_ms: int
    left_duty: int
    right_duty: int
    front_cm: float
    rear_cm: float


def parse_status_line(line: str) -> ArduinoStatus:
    """
    Parse ``"STATUS <ms> <left> <right> <front_cm> <rear_cm>"``.

    :raises ValueError: If the line is not a well-formed STATUS line
    """
    parts = line.split()
    if len(parts) != 6 or parts[0] != "STATUS":
        raise ValueError(f"Malformed status line from Arduino: {line!r}")
    try:
        return ArduinoStatus(
            arduino_ms=int(parts[1]),
            left_duty=int(parts[2]),
            right_duty=int(parts[3]),
            front_cm=float(parts[4]),
            rear_cm=float(parts[5]),
        )
    except ValueError as e:
        raise ValueError(f"Malformed status line from Arduino: {line!r}") from e


class ArduinoSerialComm:
    """
    Serial link between the Raspberry Pi and the Arduino that drives the motors.

    Commands are sent as lines produced by ``MotorCMD.__str__``, e.g. ``"SET 120 -80\\n"``.
    The Arduino sends ``STATUS`` on its own every 200 ms; a background thread reads
    every line and keeps the latest status, so callers never wait on the port.

    The Arduino stops the motors if no command arrives for 1 s, so a caller that
    wants the robot to keep moving must keep sending commands.
    """

    def __init__(self, port: str, baudrate: int = 115200, timeout: float = 0.1, serial_factory=serial.Serial):
        """
        Open the serial connection to the Arduino and start reading from it.

        :param port: Serial device path the Arduino is connected to, e.g. "/dev/ttyACM0"
        :param baudrate: Baud rate, must match the Arduino sketch
        :param timeout: Read timeout, in seconds; bounds how long close() waits for the reader
        :param serial_factory: Callable that opens the port; replaced in tests
        """
        self.serial = serial_factory(port=port, baudrate=baudrate, timeout=timeout)
        self._write_lock = threading.Lock()
        self._status_lock = threading.Lock()
        self._latest_status: ArduinoStatus | None = None
        self._latest_status_at = 0.0
        self._closing = threading.Event()
        self._reader = threading.Thread(target=self._read_loop, name="arduino-serial-reader", daemon=True)
        self._reader.start()

    @property
    def is_open(self) -> bool:
        """False once the port has been closed or the reader has failed, e.g. after an unplug."""
        return self._reader.is_alive() and not self._closing.is_set()

    def set_motor_speed(self, cmd: MotorCMD) -> None:
        """
        Send a motor command to the Arduino.

        :param cmd: The command describing the left/right motor duties to set
        """
        self._write(str(cmd))

    def stop(self) -> None:
        """
        Send a stop command, halting both motors.
        """
        self._write(str(MotorCMD.stop()))

    def latest_status(self, max_age_s: float = 1.0) -> ArduinoStatus | None:
        """
        Return the most recent STATUS from the Arduino, or None if none arrived
        within the last ``max_age_s`` seconds.
        """
        with self._status_lock:
            if self._latest_status is None or time.monotonic() - self._latest_status_at > max_age_s:
                return None
            return self._latest_status

    def close(self) -> None:
        """
        Stop the reader thread and close the serial connection.
        """
        self._closing.set()
        self._reader.join(timeout=2.0)
        self.serial.close()

    def _write(self, line: str) -> None:
        with self._write_lock:
            self.serial.write(line.encode())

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

    def _handle_line(self, line: str) -> None:
        if line.startswith("STATUS"):
            try:
                status = parse_status_line(line)
            except ValueError as e:
                logger.warning("%s", e)
                return
            with self._status_lock:
                self._latest_status = status
                self._latest_status_at = time.monotonic()
        elif line == "READY":
            logger.info("Arduino reset and ready")
        elif line.startswith(("WATCHDOG", "ERROR")):
            logger.warning("Arduino: %s", line)
        elif line:
            logger.debug("Arduino: %s", line)
