"""Dead reckoning from encoder counts and the IMU's heading."""

import math

import pytest

from odysseus_raspberry_pi.navigation import Odometry, wrap_angle

# 1000 counts per turn of a wheel 1/pi m across: 1 mm per count.
COUNTS_PER_REV = 1000
DIAMETER = 1 / math.pi
BASE = 0.2


@pytest.fixture
def odo():
    return Odometry(COUNTS_PER_REV, DIAMETER, BASE, max_counts_per_update=10_000)


def drive(odo, left_mm, right_mm, steps=100, imu=None, start=(0, 0)):
    """Move both wheels by these distances in ``steps`` equal updates."""
    odo.update(*start, imu(0) if imu else None)
    for i in range(1, steps + 1):
        odo.update(
            start[0] + round(left_mm * i / steps),
            start[1] + round(right_mm * i / steps),
            imu(i / steps) if imu else None,
        )
    return odo.pose


def test_first_update_only_sets_the_baseline(odo):
    pose = odo.update(5000, 7000)
    assert (pose.x_m, pose.y_m, pose.heading_rad, pose.distance_m) == (0, 0, 0, 0)


def test_straight_ahead(odo):
    pose = drive(odo, 1000, 1000)
    assert pose.x_m == pytest.approx(1.0)
    assert pose.y_m == pytest.approx(0.0)
    assert pose.heading_rad == pytest.approx(0.0)
    assert pose.distance_m == pytest.approx(1.0)


def test_reversing_counts_towards_distance(odo):
    pose = drive(odo, -500, -500)
    assert pose.x_m == pytest.approx(-0.5)
    assert pose.distance_m == pytest.approx(0.5)


def test_turn_on_the_spot_from_encoders(odo):
    # A quarter turn left: each wheel travels a quarter of the circle of diameter BASE.
    quarter = round(1000 * math.pi * BASE / 4)
    pose = drive(odo, -quarter, quarter)
    assert pose.heading_deg == pytest.approx(90, abs=0.2)
    assert math.hypot(pose.x_m, pose.y_m) == pytest.approx(0, abs=1e-3)
    assert pose.heading_source == "encoders"


def test_arc_ends_where_geometry_says(odo):
    # A quarter circle to the left of radius 1 m.
    r = 1.0
    left = round(1000 * (r - BASE / 2) * math.pi / 2)
    right = round(1000 * (r + BASE / 2) * math.pi / 2)
    pose = drive(odo, left, right, steps=200)
    assert pose.x_m == pytest.approx(r, abs=0.005)
    assert pose.y_m == pytest.approx(r, abs=0.005)
    assert pose.heading_deg == pytest.approx(90, abs=0.2)


def test_imu_heading_measures_the_turn(odo):
    # The wheels slip and claim no turn, but the IMU saw a quarter turn left
    # (its heading falls, since it grows clockwise).
    pose = drive(odo, 0, 0, imu=lambda f: 100 - 90 * f)
    assert pose.heading_deg == pytest.approx(90)
    assert pose.heading_source == "imu"


def test_imu_heading_sign_can_be_flipped():
    odo = Odometry(COUNTS_PER_REV, DIAMETER, BASE, imu_heading_sign=1)
    pose = drive(odo, 0, 0, imu=lambda f: 100 - 90 * f)
    assert pose.heading_deg == pytest.approx(-90)


def test_imu_heading_wraps_through_north(odo):
    # 350 -> 10 degrees clockwise is a 20 degree right turn, not 340 left.
    pose = drive(odo, 0, 0, steps=2, imu=lambda f: (350 + 20 * f) % 360)
    assert pose.heading_deg == pytest.approx(-20)


def test_driving_straight_while_imu_shows_a_turn_draws_an_arc(odo):
    pose = drive(odo, 1000, 1000, steps=200, imu=lambda f: 360 - 90 * f)
    radius = 1.0 / (math.pi / 2)
    assert pose.x_m == pytest.approx(radius, abs=0.005)
    assert pose.y_m == pytest.approx(radius, abs=0.005)


def test_falls_back_to_encoders_when_imu_drops_out(odo):
    odo.update(0, 0, 10.0)
    odo.update(100, 100, None)
    assert odo.pose.heading_source == "encoders"


def test_counter_reset_does_not_move_the_robot():
    odo = Odometry(COUNTS_PER_REV, DIAMETER, BASE)  # max jump: one wheel turn
    drive(odo, 500, 500, start=(200_000, 200_000))
    before = odo.pose
    after = odo.update(0, 0)  # the Arduino restarted
    assert (after.x_m, after.y_m) == (before.x_m, before.y_m)
    pose = odo.update(100, 100)  # and counting resumes from 0
    assert pose.x_m == pytest.approx(before.x_m + 0.1)


def test_reset_makes_here_the_origin(odo):
    drive(odo, 300, 500)
    odo.reset()
    pose = odo.update(10_000, 10_000)
    assert (pose.x_m, pose.y_m, pose.heading_rad, pose.distance_m) == (0, 0, 0, 0)
    assert odo.update(10_100, 10_100).x_m == pytest.approx(0.1)


def test_heading_stays_within_half_a_turn(odo):
    pose = drive(odo, 0, 0, imu=lambda f: (360 - 270 * f) % 360)
    assert pose.heading_deg == pytest.approx(-90)


@pytest.mark.parametrize("angle, wrapped", [(0, 0), (math.pi * 1.5, -math.pi / 2), (-math.pi * 1.5, math.pi / 2)])
def test_wrap_angle(angle, wrapped):
    assert wrap_angle(angle) == pytest.approx(wrapped)


@pytest.mark.parametrize("args", [(0, 0.06, 0.15), (1000, -1, 0.15), (1000, 0.06, 0)])
def test_rejects_nonsense_geometry(args):
    with pytest.raises(ValueError):
        Odometry(*args)
