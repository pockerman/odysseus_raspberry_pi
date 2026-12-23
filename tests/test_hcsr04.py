"""HCSR04 against a fake gpiozero sensor."""

import time

from odysseus_raspberry_pi.sensors import HCSR04


class FakeDistanceSensor:
    def __init__(self, echo, trigger, max_distance, queue_len):
        self.args = dict(echo=echo, trigger=trigger, max_distance=max_distance, queue_len=queue_len)
        self.distance = max_distance  # meters, like gpiozero
        self.last_echo_at = 0.0
        self.closed = False

    def echo(self, meters):
        self.distance = meters
        self.last_echo_at = time.monotonic()

    def close(self):
        self.closed = True


def make(**kwargs):
    return HCSR04(trigger_pin=20, echo_pin=21, sensor_factory=FakeDistanceSensor, **kwargs)


def test_pins_and_range_reach_gpiozero():
    sensor = make(max_distance_cm=150, queue_len=5)
    assert sensor._sensor.args == dict(echo=21, trigger=20, max_distance=1.5, queue_len=5)


def test_reports_centimeters():
    sensor = make()
    sensor._sensor.echo(0.42)
    assert abs(sensor.distance_cm() - 42.0) < 1e-9


def test_unavailable_before_the_first_echo():
    assert make().distance_cm() is None


def test_unavailable_once_echoes_stop():
    sensor = make(stale_after_s=0.05)
    sensor._sensor.echo(1.0)
    assert sensor.distance_cm() == 100.0
    time.sleep(0.08)
    assert sensor.distance_cm() is None


def test_close_closes_the_gpio():
    sensor = make()
    sensor.close()
    assert sensor._sensor.closed
