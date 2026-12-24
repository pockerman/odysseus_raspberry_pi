"""
Dead reckoning: where the robot is, from its wheel encoders and its IMU.

The pose is (x, y, heading) in a frame fixed where the robot stood at the last
reset: x points the way the robot was facing, y to its left, and the heading is
counter-clockwise positive, seen from above.

Each update takes the cumulative encoder counts and, if available, the IMU's
heading:

- the distance driven is the mean of the two wheels' distances;
- the turn is the change in the IMU's heading, which wheel slip does not
  disturb; without an IMU reading it is the difference between the wheels'
  distances divided by the wheel base.

Both drift over time, since nothing measures the absolute position; correcting
that is the localization's job (doc/architecture.md, G3).
"""

import math
from dataclasses import dataclass


@dataclass(frozen=True)
class Pose:
    x_m: float
    y_m: float
    heading_rad: float  # counter-clockwise from the start direction, -pi..pi
    distance_m: float  # total path length driven, forward or back
    heading_source: str  # "imu" or "encoders": what measured the last turn

    @property
    def heading_deg(self) -> float:
        return math.degrees(self.heading_rad)


def wrap_angle(angle_rad: float) -> float:
    """The same angle in -pi..pi."""
    return math.atan2(math.sin(angle_rad), math.cos(angle_rad))


class Odometry:
    """
    :param counts_per_rev: encoder counts per wheel revolution; must match
        COUNTS_PER_WHEEL_REV in arduino/odysseus/odysseus.ino
    :param wheel_diameter_m: wheel diameter in meters
    :param wheel_base_m: distance between the two wheels' contact points, in meters
    :param imu_heading_sign: -1 if the IMU's heading grows clockwise seen from
        above (the BNO055 mounted flat, Z up), 1 if it grows counter-clockwise
    :param max_counts_per_update: a jump larger than this between two updates
        is not motion but a reset of the counts (the Arduino restarted); the
        pose then stays where it is
    """

    def __init__(
        self,
        counts_per_rev: float,
        wheel_diameter_m: float,
        wheel_base_m: float,
        imu_heading_sign: int = -1,
        max_counts_per_update: int | None = None,
    ):
        if counts_per_rev <= 0 or wheel_diameter_m <= 0 or wheel_base_m <= 0:
            raise ValueError("counts_per_rev, wheel_diameter_m and wheel_base_m must be positive")
        if imu_heading_sign not in (-1, 1):
            raise ValueError("imu_heading_sign must be -1 or 1")
        self.meters_per_count = math.pi * wheel_diameter_m / counts_per_rev
        self.wheel_base_m = wheel_base_m
        self.imu_heading_sign = imu_heading_sign
        # Default: a full wheel turn between two updates, far more than the
        # 0.1 turn the wheels can make at MAX_RPM in 50 ms.
        self.max_counts_per_update = (
            max_counts_per_update if max_counts_per_update is not None else int(counts_per_rev)
        )
        self.reset()

    def reset(self) -> None:
        """Make the current position the origin, facing along x."""
        self._x = 0.0
        self._y = 0.0
        self._heading = 0.0
        self._distance = 0.0
        self._source = "encoders"
        self._last_counts: tuple[int, int] | None = None
        self._last_imu_heading: float | None = None

    @property
    def pose(self) -> Pose:
        return Pose(self._x, self._y, self._heading, self._distance, self._source)

    def update(self, left_count: int, right_count: int, imu_heading_deg: float | None = None) -> Pose:
        """
        Advance the pose to these cumulative encoder counts.

        :param imu_heading_deg: the IMU's heading now, in degrees, or None if
            there is no fresh IMU reading
        """
        last_counts = self._last_counts
        last_imu = self._last_imu_heading
        self._last_counts = (left_count, right_count)
        self._last_imu_heading = imu_heading_deg
        if last_counts is None:
            return self.pose

        d_left = left_count - last_counts[0]
        d_right = right_count - last_counts[1]
        if max(abs(d_left), abs(d_right)) > self.max_counts_per_update:
            # The counts restarted from 0; start counting again from here.
            return self.pose

        left_m = d_left * self.meters_per_count
        right_m = d_right * self.meters_per_count
        distance = (left_m + right_m) / 2.0

        if imu_heading_deg is not None and last_imu is not None:
            change_deg = (imu_heading_deg - last_imu + 180.0) % 360.0 - 180.0
            turn = self.imu_heading_sign * math.radians(change_deg)
            self._source = "imu"
        else:
            turn = (right_m - left_m) / self.wheel_base_m
            self._source = "encoders"

        # Move along the mean heading of the step, which is exact for an arc's
        # chord direction and good enough for the step's length.
        mid = self._heading + turn / 2.0
        self._x += distance * math.cos(mid)
        self._y += distance * math.sin(mid)
        self._heading = wrap_angle(self._heading + turn)
        self._distance += abs(distance)
        return self.pose
