"""
HC-SR04 ultrasonic distance sensor on the Raspberry Pi's GPIO.

The sensor's ECHO pin outputs 5 V; it must reach the Pi through a voltage
divider (e.g. 1 kOhm from ECHO, 2 kOhm to ground), or it can damage the GPIO.
"""

import threading
import time


def _gpiozero_sensor(echo: int, trigger: int, max_distance: float, queue_len: int):
    # Imported here so the rest of the code loads on machines without GPIO.
    from gpiozero import DistanceSensor

    class _TimedDistanceSensor(DistanceSensor):
        """
        DistanceSensor that records when the last echo came back. When no echo
        returns (a loose wire, a dead sensor), gpiozero keeps reporting the last
        good reading; the time lets the caller tell that from a real one.
        """

        def __init__(self, *args, **kwargs):
            self.last_echo_at = 0.0
            super().__init__(*args, **kwargs)

        def _read(self):
            value = super()._read()
            if value is not None:
                self.last_echo_at = time.monotonic()
            return value

    return _TimedDistanceSensor(
        echo=echo, trigger=trigger, max_distance=max_distance, queue_len=queue_len, partial=True
    )


class HCSR04:
    """
    One HC-SR04. gpiozero pings it continuously on a background thread and
    averages the last ``queue_len`` readings.
    """

    def __init__(
        self,
        trigger_pin: int,
        echo_pin: int,
        max_distance_cm: float = 200.0,
        queue_len: int = 3,
        stale_after_s: float = 0.5,
        sensor_factory=_gpiozero_sensor,
    ):
        """
        :param trigger_pin: BCM number of the GPIO wired to TRIG
        :param echo_pin: BCM number of the GPIO wired to ECHO, through the divider
        :param max_distance_cm: Readings are capped here; anything farther reads as this
        :param queue_len: How many readings are averaged
        :param stale_after_s: With no echo for this long the sensor counts as failed
        :param sensor_factory: Builds the gpiozero sensor; replaced in tests
        :raises Exception: Whatever gpiozero raises when the GPIO cannot be used
        """
        self.max_distance_cm = max_distance_cm
        self._stale_after_s = stale_after_s
        self._lock = threading.Lock()
        self._sensor = sensor_factory(
            echo=echo_pin, trigger=trigger_pin, max_distance=max_distance_cm / 100.0, queue_len=queue_len
        )

    def distance_cm(self) -> float | None:
        """
        The averaged distance in cm, at most ``max_distance_cm``, or None if the
        sensor has not answered within ``stale_after_s`` seconds.
        """
        with self._lock:
            if time.monotonic() - self._sensor.last_echo_at > self._stale_after_s:
                return None
            return self._sensor.distance * 100.0

    def close(self) -> None:
        with self._lock:
            self._sensor.close()
