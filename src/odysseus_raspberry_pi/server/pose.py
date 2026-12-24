"""
The robot's pose, estimated from the wheel encoders and the IMU on a thread of
its own (see navigation/odometry.py).

Configuration (environment variables). The defaults are placeholders: measure
the robot and set them.

    ODYSSEUS_WHEEL_DIAMETER_M        wheel diameter, in meters                       (0.065)
    ODYSSEUS_WHEEL_BASE_M            distance between the wheels, in meters          (0.15)
    ODYSSEUS_ENCODER_COUNTS_PER_REV  counts per wheel turn; must match
                                     COUNTS_PER_WHEEL_REV in odysseus.ino            (1320)
    ODYSSEUS_IMU_HEADING_SIGN        -1 if the IMU's heading grows clockwise (the
                                     board flat, Z up), 1 if counter-clockwise       (-1)
"""

import os
import threading
from collections.abc import Callable

from odysseus_raspberry_pi.comm import ArduinoLink
from odysseus_raspberry_pi.navigation import Odometry, Pose
from odysseus_raspberry_pi.server.arduino import get_arduino_link, peek_arduino_link
from odysseus_raspberry_pi.server.imu import ImuReader, get_imu_reader

WHEEL_DIAMETER_M = float(os.environ.get("ODYSSEUS_WHEEL_DIAMETER_M", "0.065"))
WHEEL_BASE_M = float(os.environ.get("ODYSSEUS_WHEEL_BASE_M", "0.15"))
ENCODER_COUNTS_PER_REV = float(os.environ.get("ODYSSEUS_ENCODER_COUNTS_PER_REV", "1320"))
IMU_HEADING_SIGN = int(os.environ.get("ODYSSEUS_IMU_HEADING_SIGN", "-1"))


def _odometry() -> Odometry:
    return Odometry(
        counts_per_rev=ENCODER_COUNTS_PER_REV,
        wheel_diameter_m=WHEEL_DIAMETER_M,
        wheel_base_m=WHEEL_BASE_M,
        imu_heading_sign=IMU_HEADING_SIGN,
    )


class PoseTracker:
    """
    Every ``interval_s`` seconds, feeds the Arduino's latest encoder counts and
    the IMU's latest heading to the odometry. While no fresh encoder counts
    arrive, the pose stays where it is.
    """

    def __init__(
        self,
        odometry: Odometry | None = None,
        link_getter: Callable[[], ArduinoLink | None] = peek_arduino_link,
        imu_getter: Callable[[], ImuReader | None] = get_imu_reader,
        interval_s: float = 0.05,
    ):
        self._odometry = odometry if odometry is not None else _odometry()
        self._link_getter = link_getter
        self._imu_getter = imu_getter
        self._interval_s = interval_s
        self._encoders_fresh = False
        self._lock = threading.Lock()
        self._stopping = threading.Event()
        self._thread = threading.Thread(target=self._run, name="pose-tracker", daemon=True)
        self._thread.start()

    def pose(self) -> Pose:
        with self._lock:
            return self._odometry.pose

    @property
    def tracking(self) -> bool:
        """Whether encoder counts are arriving, so the pose follows the robot."""
        with self._lock:
            return self._encoders_fresh

    def reset(self) -> None:
        """Make the robot's current position the origin, facing along x."""
        with self._lock:
            self._odometry.reset()

    def close(self) -> None:
        self._stopping.set()
        self._thread.join(timeout=2.0)

    def step(self) -> None:
        """One update; the thread calls this every interval."""
        link = self._link_getter()
        status = link.latest_status(max_age_s=0.5) if link is not None else None
        imu = self._imu_getter()
        reading = imu.latest() if imu is not None else None
        with self._lock:
            self._encoders_fresh = status is not None
            if status is not None:
                self._odometry.update(
                    status.left_count,
                    status.right_count,
                    reading.heading_deg if reading is not None else None,
                )

    def _run(self) -> None:
        while not self._stopping.is_set():
            self.step()
            self._stopping.wait(self._interval_s)


_tracker: PoseTracker | None = None
_tracker_lock = threading.Lock()


def get_pose_tracker() -> PoseTracker:
    """The shared tracker, started on first use."""
    global _tracker
    with _tracker_lock:
        if _tracker is None:
            get_arduino_link()  # make sure the link exists; the tracker only peeks at it
            _tracker = PoseTracker()
        return _tracker
