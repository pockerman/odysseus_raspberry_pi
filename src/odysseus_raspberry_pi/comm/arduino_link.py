"""
What the Pi knows about the Arduino that drives the motors, whatever the link.

The Arduino firmware (``arduino/odysseus``) speaks one protocol over USB serial
and over MQTT: text commands in, JSON messages out. ArduinoLink keeps the state
those messages describe; ArduinoSerialComm and ArduinoMqttComm move the bytes.
"""

import json
import logging
import threading
import time
from dataclasses import dataclass

from odysseus_raspberry_pi.control import MotorCMD

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ArduinoStatus:
    """
    One status message from the Arduino firmware (``arduino/odysseus``):
    ``{"motors": {"left": <rpm>, "right": <rpm>}, "encoders": {"left": <count>, "right": <count>}}``.
    """

    left_rpm: float
    right_rpm: float
    left_count: int
    right_count: int


@dataclass(frozen=True)
class ArduinoFault:
    """The Arduino stopped both motors because a wheel misbehaved."""

    reason: str  # "wrong_direction" or "no_speed"
    wheel: str  # "left" or "right"


def _number(value, kind, line):
    # bool is an int in Python, but never a valid speed or count.
    if isinstance(value, bool) or not isinstance(value, kind):
        raise ValueError(f"Malformed status message from Arduino: {line!r}")
    return value


def parse_status_message(message: dict, line: str = "") -> ArduinoStatus:
    """
    Turn a decoded status message into an ArduinoStatus.

    :raises ValueError: If a field is missing or has the wrong type
    """
    try:
        motors, encoders = message["motors"], message["encoders"]
        return ArduinoStatus(
            left_rpm=float(_number(motors["left"], (int, float), line)),
            right_rpm=float(_number(motors["right"], (int, float), line)),
            left_count=_number(encoders["left"], int, line),
            right_count=_number(encoders["right"], int, line),
        )
    except (KeyError, TypeError) as e:
        raise ValueError(f"Malformed status message from Arduino: {line!r}") from e


def parse_status_line(line: str) -> ArduinoStatus:
    """
    Parse one status line sent by the Arduino.

    :raises ValueError: If the line is not a well-formed status message
    """
    try:
        message = json.loads(line)
    except json.JSONDecodeError as e:
        raise ValueError(f"Malformed status message from Arduino: {line!r}") from e
    if not isinstance(message, dict):
        raise ValueError(f"Malformed status message from Arduino: {line!r}")
    return parse_status_message(message, line)


class ArduinoLink:
    """
    State and commands shared by every link to the Arduino.

    Commands are lines produced by ``MotorCMD.__str__``, e.g. ``"SET 60 -60\\n"``,
    giving target wheel speeds in RPM, plus ``ESTOP`` and ``RESUME``. The Arduino
    sends a JSON status message on its own every 50 ms; subclasses hand every
    message to ``_handle_line`` and the latest status is kept, so callers never wait.

    The Arduino stops the motors if no command arrives for 1 s, so a caller that
    wants the robot to keep moving must keep sending commands. It also stops them,
    and reports a fault, if a wheel turns the wrong way or does not turn.

    Subclasses implement ``_send(line)``, ``is_open`` and ``close()``.
    """

    def __init__(self):
        self._write_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._latest_status: ArduinoStatus | None = None
        self._latest_status_at = 0.0
        self._fault: ArduinoFault | None = None
        self._estopped = False
        self._last_command = MotorCMD.stop()

    @property
    def is_open(self) -> bool:
        """Whether commands can currently reach the Arduino."""
        raise NotImplementedError

    def close(self) -> None:
        raise NotImplementedError

    def _send(self, line: str) -> None:
        """Deliver one command line, with its trailing newline, to the Arduino."""
        raise NotImplementedError

    @property
    def last_command(self) -> MotorCMD:
        """The last command sent, i.e. the current target speeds."""
        with self._state_lock:
            return self._last_command

    @property
    def fault(self) -> ArduinoFault | None:
        """The last fault the Arduino reported, until clear_fault() is called."""
        with self._state_lock:
            return self._fault

    def clear_fault(self) -> None:
        with self._state_lock:
            self._fault = None

    @property
    def estopped(self) -> bool:
        """Whether the Arduino last reported its emergency stop as engaged."""
        with self._state_lock:
            return self._estopped

    def set_motor_speed(self, cmd: MotorCMD) -> None:
        """
        Send a motor command to the Arduino.

        :param cmd: The command giving the left/right target speeds in RPM
        """
        with self._write_lock:
            self._send(str(cmd))
            with self._state_lock:
                self._last_command = cmd

    def stop(self) -> None:
        """
        Send a stop command, halting both motors.
        """
        self.set_motor_speed(MotorCMD.stop())

    def emergency_stop(self) -> None:
        """
        Brake both motors and make the Arduino refuse SET until resume().
        """
        self._write_line("ESTOP\n")

    def resume(self) -> None:
        """
        Release the emergency stop. The targets stay 0 until the next SET.
        """
        self._write_line("RESUME\n")

    def _write_line(self, line: str) -> None:
        with self._write_lock:
            self._send(line)
            with self._state_lock:
                self._last_command = MotorCMD.stop()

    def latest_status(self, max_age_s: float = 1.0) -> ArduinoStatus | None:
        """
        Return the most recent status from the Arduino, or None if none arrived
        within the last ``max_age_s`` seconds.
        """
        with self._state_lock:
            if self._latest_status is None or time.monotonic() - self._latest_status_at > max_age_s:
                return None
            return self._latest_status

    def _set_estopped(self, value: bool) -> None:
        with self._state_lock:
            self._estopped = value

    def _stopped_by_arduino(self) -> None:
        # The Arduino zeroed its targets on its own; keep last_command in step.
        with self._state_lock:
            self._last_command = MotorCMD.stop()

    def _handle_line(self, line: str) -> None:
        if not line:
            return
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            logger.debug("Arduino sent a line that is not JSON: %r", line)
            return
        if not isinstance(message, dict):
            logger.debug("Arduino sent JSON that is not an object: %r", line)
            return

        if "motors" in message:
            try:
                status = parse_status_message(message, line)
            except ValueError as e:
                logger.warning("%s", e)
                return
            with self._state_lock:
                self._latest_status = status
                self._latest_status_at = time.monotonic()
        elif "fault" in message:
            fault = ArduinoFault(reason=str(message["fault"]), wheel=str(message.get("wheel", "")))
            logger.error("Arduino stopped the motors: %s on the %s wheel", fault.reason, fault.wheel)
            with self._state_lock:
                self._fault = fault
            self._stopped_by_arduino()
        elif message.get("event") == "ready":
            logger.info("Arduino reset and ready")
            self._set_estopped(False)
            self._stopped_by_arduino()
        elif message.get("event") == "estop":
            logger.warning("Arduino emergency stop engaged")
            self._set_estopped(True)
            self._stopped_by_arduino()
        elif message.get("event") == "resumed":
            logger.info("Arduino emergency stop released")
            self._set_estopped(False)
        elif message.get("event") == "watchdog_stop":
            logger.warning("Arduino stopped the motors: no command for 1 s")
            self._stopped_by_arduino()
        elif message.get("event") == "mqtt_connected":
            # The Arduino stops the motors before every connection attempt.
            logger.info("Arduino connected to the MQTT broker")
            self._stopped_by_arduino()
        elif "event" in message:
            logger.warning("Arduino: %s", message["event"])
        elif "error" in message:
            logger.warning("Arduino rejected a command: %s", message["error"])
        else:
            logger.debug("Arduino: %s", line)
