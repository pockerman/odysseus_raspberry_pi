"""ObstacleGuard with a fake front sensor and the fake serial link."""

import time

import pytest

from odysseus_raspberry_pi.control import MotorCMD, MotorCMDType
from odysseus_raspberry_pi.server.obstacle import ObstacleGuard, moves_forward


class FakeFront:
    def __init__(self, distance=None):
        self.distance = distance
        self.closed = False

    def distance_cm(self):
        return self.distance

    def close(self):
        self.closed = True


def wait_for(predicate, timeout=1.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.005)
    return False


@pytest.fixture
def front():
    return FakeFront()


@pytest.fixture
def guard(front, link):
    comm, _ = link
    g = ObstacleGuard(stop_cm=20, sensor_factory=lambda: front, link_getter=lambda: comm, interval_s=0.005)
    yield g
    g.close()


def cmd(l, r):
    return MotorCMD(l, r, MotorCMDType.SET)


@pytest.mark.parametrize(
    "l, r, forward",
    [(60, 60, True), (60, 0, True), (60, -30, True), (-60, -60, False), (60, -60, False), (-60, 60, False), (0, 0, False)],
)
def test_moves_forward(l, r, forward):
    assert moves_forward(cmd(l, r)) is forward


def test_blocks_only_forward_motion_near_an_obstacle(guard, front):
    front.distance = 15.0
    assert wait_for(guard.obstacle)
    assert guard.blocks(cmd(60, 60))
    assert not guard.blocks(cmd(-60, -60))
    assert not guard.blocks(cmd(60, -60))

    front.distance = 25.0
    assert wait_for(lambda: not guard.obstacle())
    assert not guard.blocks(cmd(60, 60))


def test_stops_a_robot_already_driving_forward(guard, front, link):
    comm, port = link
    comm.set_motor_speed(cmd(60, 60))
    front.distance = 10.0
    assert wait_for(lambda: b"STOP\n" in port.written)
    assert comm.last_command.is_stop


def test_leaves_a_reversing_robot_alone(guard, front, link):
    comm, port = link
    comm.set_motor_speed(cmd(-60, -60))
    front.distance = 10.0
    assert wait_for(guard.obstacle)
    time.sleep(0.05)
    assert port.written == [b"SET -60 -60\n"]


def test_unavailable_sensor_blocks_nothing(link):
    comm, port = link

    def broken():
        raise RuntimeError("no GPIO")

    g = ObstacleGuard(sensor_factory=broken, link_getter=lambda: comm, interval_s=0.005, retry_s=60)
    try:
        time.sleep(0.03)
        assert g.distance_cm() is None and not g.available
        assert not g.blocks(cmd(60, 60))
    finally:
        g.close()


def test_retries_opening_the_sensor(link):
    comm, _ = link
    attempts = []
    sensor = FakeFront(50.0)

    def flaky():
        attempts.append(1)
        if len(attempts) == 1:
            raise RuntimeError("not yet")
        return sensor

    g = ObstacleGuard(sensor_factory=flaky, link_getter=lambda: comm, interval_s=0.005, retry_s=0.02)
    try:
        assert wait_for(lambda: g.distance_cm() == 50.0)
        assert len(attempts) == 2
    finally:
        g.close()
    assert sensor.closed
