"""
The front HC-SR04, and a guard that stops the robot before it drives into an obstacle.

Configuration (environment variables):

    ODYSSEUS_FRONT_TRIG_GPIO   BCM pin wired to TRIG                           (20, physical pin 38)
    ODYSSEUS_FRONT_ECHO_GPIO   BCM pin wired to ECHO, through the divider      (21, physical pin 40)
    ODYSSEUS_OBSTACLE_STOP_CM  closer than this, forward motion is refused     (20)
"""

import logging
import os
import threading
import time
from collections.abc import Callable

from odysseus_raspberry_pi.comm import ArduinoLink
from odysseus_raspberry_pi.control import MotorCMD
from odysseus_raspberry_pi.sensors import HCSR04
from odysseus_raspberry_pi.server.arduino import get_arduino_link

logger = logging.getLogger(__name__)

FRONT_TRIG_GPIO = int(os.environ.get("ODYSSEUS_FRONT_TRIG_GPIO", "20"))
FRONT_ECHO_GPIO = int(os.environ.get("ODYSSEUS_FRONT_ECHO_GPIO", "21"))
OBSTACLE_STOP_CM = float(os.environ.get("ODYSSEUS_OBSTACLE_STOP_CM", "20"))


def moves_forward(cmd: MotorCMD) -> bool:
    """
    True if the command carries the robot forward. Turning on the spot (left = -right)
    and reversing do not, so the robot can always back or turn away from an obstacle.
    """
    return cmd.l + cmd.r > 0


def _front_sensor() -> HCSR04:
    return HCSR04(trigger_pin=FRONT_TRIG_GPIO, echo_pin=FRONT_ECHO_GPIO)


class ObstacleGuard:
    """
    Reads the front sensor on its own thread and, whenever an obstacle is closer
    than ``stop_cm`` while the robot is commanded forward, stops the motors at
    once, without waiting for the next drive command. If the sensor cannot be
    opened, opening is retried every ``retry_s`` seconds.

    While the sensor is unavailable nothing is blocked: the page says so, and the
    robot drives as it did without a sensor.
    """

    def __init__(
        self,
        stop_cm: float = OBSTACLE_STOP_CM,
        sensor_factory: Callable[[], HCSR04] = _front_sensor,
        link_getter: Callable[[], ArduinoLink | None] = get_arduino_link,
        interval_s: float = 0.05,
        retry_s: float = 10.0,
    ):
        self.stop_cm = stop_cm
        self._sensor_factory = sensor_factory
        self._link_getter = link_getter
        self._interval_s = interval_s
        self._retry_s = retry_s
        self._sensor: HCSR04 | None = None
        self._distance_cm: float | None = None
        self._lock = threading.Lock()
        self._stopping = threading.Event()
        self._thread = threading.Thread(target=self._run, name="obstacle-guard", daemon=True)
        self._thread.start()

    @property
    def available(self) -> bool:
        with self._lock:
            return self._sensor is not None and self._distance_cm is not None

    def distance_cm(self) -> float | None:
        """The latest front distance in cm, or None while the sensor is unavailable."""
        with self._lock:
            return self._distance_cm

    def obstacle(self) -> bool:
        """Whether something is closer than ``stop_cm``."""
        distance = self.distance_cm()
        return distance is not None and distance < self.stop_cm

    def blocks(self, cmd: MotorCMD) -> bool:
        """Whether the command must be refused: it moves forward towards an obstacle."""
        return moves_forward(cmd) and self.obstacle()

    def close(self) -> None:
        self._stopping.set()
        self._thread.join(timeout=2.0)
        if self._sensor is not None:
            self._sensor.close()

    def _open_sensor(self) -> None:
        try:
            sensor = self._sensor_factory()
        except Exception as e:  # gpiozero raises several types when there is no usable GPIO
            logger.warning("Front distance sensor unavailable (%s); retrying in %.0f s", e, self._retry_s)
            return
        logger.info("Front distance sensor ready on TRIG GPIO%d, ECHO GPIO%d", FRONT_TRIG_GPIO, FRONT_ECHO_GPIO)
        with self._lock:
            self._sensor = sensor

    def _run(self) -> None:
        next_open = 0.0
        was_obstacle = False
        while not self._stopping.is_set():
            if self._sensor is None and time.monotonic() >= next_open:
                self._open_sensor()
                next_open = time.monotonic() + self._retry_s

            distance = self._sensor.distance_cm() if self._sensor is not None else None
            with self._lock:
                self._distance_cm = distance

            obstacle = distance is not None and distance < self.stop_cm
            if obstacle != was_obstacle:
                if obstacle:
                    logger.warning("Obstacle %.0f cm ahead; forward motion blocked", distance)
                else:
                    logger.info("Path ahead clear")
                was_obstacle = obstacle
            if obstacle:
                link = self._link_getter()
                if link is not None and moves_forward(link.last_command):
                    link.stop()

            self._stopping.wait(self._interval_s)


_guard: ObstacleGuard | None = None
_guard_lock = threading.Lock()


def get_obstacle_guard() -> ObstacleGuard:
    """The shared guard, started on first use."""
    global _guard
    with _guard_lock:
        if _guard is None:
            _guard = ObstacleGuard()
        return _guard
