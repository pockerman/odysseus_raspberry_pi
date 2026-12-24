"""The IMU reader, the pose tracker and their endpoints, with fakes for the hardware."""

import time

import pytest

import odysseus_raspberry_pi.server.imu as imu_module
import odysseus_raspberry_pi.server.pose as pose_module
from odysseus_raspberry_pi.navigation import Odometry
from odysseus_raspberry_pi.sensors import Calibration
from odysseus_raspberry_pi.server.imu import ImuReader, ImuReading
from odysseus_raspberry_pi.server.pose import PoseTracker


def wait_for(predicate, timeout=1.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.005)
    return False


class FakeImu:
    address = 0x28
    mode = 0x08

    def __init__(self):
        self.heading = 45.0
        self.failing = False
        self.closed = False
        self.chip_mode = 0x08

    def operating_mode(self):
        self._check()
        return self.chip_mode

    def _check(self):
        if self.failing:
            raise OSError(121, "Remote I/O error")

    def euler(self):
        self._check()
        return (self.heading, 1.5, -2.0)

    def gyro(self):
        self._check()
        return (0.0, 0.0, 12.5)

    def linear_acceleration(self):
        self._check()
        return (0.1, 0.0, 0.0)

    def calibration(self):
        self._check()
        return Calibration(system=0, gyro=3, accel=1, mag=0)

    def close(self):
        self.closed = True


@pytest.fixture
def fake_imu():
    return FakeImu()


@pytest.fixture
def reader(fake_imu):
    r = ImuReader(imu_factory=lambda: fake_imu, interval_s=0.002, retry_s=0.05, max_failures=3, mode_name="imu")
    yield r
    r.close()


# -- IMU reader ------------------------------------------------------------


def test_reader_keeps_the_latest_reading(reader, fake_imu):
    assert wait_for(lambda: reader.latest() is not None)
    fake_imu.heading = 90.0
    assert wait_for(lambda: reader.latest().heading_deg == 90.0)
    reading = reader.latest()
    assert reading.gyro_dps == (0.0, 0.0, 12.5)
    assert reading.calibration.gyro == 3
    assert reader.address == 0x28


def test_reader_goes_stale_and_reopens_after_repeated_failures(reader, fake_imu):
    assert wait_for(lambda: reader.latest() is not None)
    fake_imu.failing = True
    assert wait_for(lambda: fake_imu.closed)
    assert reader.errors >= 3
    assert wait_for(lambda: reader.latest(max_age_s=0.02) is None)
    fake_imu.failing = False
    assert wait_for(lambda: reader.latest(max_age_s=0.02) is not None)


def test_reader_restarts_an_imu_that_fell_back_to_config_mode():
    imus = []

    def factory():
        imus.append(FakeImu())
        return imus[-1]

    r = ImuReader(imu_factory=factory, interval_s=0.002, retry_s=10, mode_check_s=0.01)
    try:
        assert wait_for(lambda: r.latest() is not None)
        imus[0].chip_mode = 0x00  # the chip reset: config mode, all zeros
        assert wait_for(lambda: len(imus) == 2)
        assert imus[0].closed
        assert wait_for(lambda: r.latest() is not None)
    finally:
        r.close()


def test_reader_retries_when_the_imu_is_missing():
    attempts = []

    def factory():
        attempts.append(1)
        if len(attempts) < 3:
            raise OSError(2, "No such file or directory: '/dev/i2c-1'")
        return FakeImu()

    r = ImuReader(imu_factory=factory, interval_s=0.002, retry_s=0.01)
    try:
        assert wait_for(lambda: r.latest() is not None)
        assert len(attempts) == 3
    finally:
        r.close()


# -- pose tracker ----------------------------------------------------------


class FakeLink:
    def __init__(self):
        self.status = None

    def latest_status(self, max_age_s=1.0):
        return self.status


class Status:
    def __init__(self, left, right):
        self.left_count, self.right_count = left, right


class FakeReader:
    def __init__(self):
        self.reading = None

    def latest(self, max_age_s=0.5):
        return self.reading


def reading(heading):
    return ImuReading(heading, 0.0, 0.0, (0.0, 0.0, 0.0), (0.0, 0.0, 0.0), Calibration(0, 3, 0, 0), time.monotonic())


@pytest.fixture
def tracker_parts():
    link, imu = FakeLink(), FakeReader()
    # 1 mm per count, wheels 0.2 m apart.
    odo = Odometry(counts_per_rev=1000, wheel_diameter_m=1 / 3.141592653589793, wheel_base_m=0.2)
    tracker = PoseTracker(odometry=odo, link_getter=lambda: link, imu_getter=lambda: imu, interval_s=10)
    yield tracker, link, imu
    tracker.close()


def test_tracker_follows_encoders_and_imu(tracker_parts):
    tracker, link, imu = tracker_parts
    link.status, imu.reading = Status(0, 0), reading(0.0)
    tracker.step()
    link.status, imu.reading = Status(500, 500), reading(0.0)
    tracker.step()
    assert tracker.tracking
    assert tracker.pose().x_m == pytest.approx(0.5)
    imu.reading = reading(270.0)  # a quarter turn left
    tracker.step()
    assert tracker.pose().heading_deg == pytest.approx(90)
    assert tracker.pose().heading_source == "imu"


def test_tracker_pauses_without_encoder_data(tracker_parts):
    tracker, link, _ = tracker_parts
    link.status = Status(0, 0)
    tracker.step()
    link.status = None
    tracker.step()
    assert not tracker.tracking
    assert tracker.pose().x_m == 0


def test_tracker_without_a_link_or_imu():
    tracker = PoseTracker(odometry=Odometry(1000, 0.06, 0.15), link_getter=lambda: None, imu_getter=lambda: None, interval_s=10)
    try:
        tracker.step()
        assert not tracker.tracking
    finally:
        tracker.close()


def test_tracker_reset(tracker_parts):
    tracker, link, _ = tracker_parts
    link.status = Status(0, 0)
    tracker.step()
    link.status = Status(300, 300)
    tracker.step()
    tracker.reset()
    assert tracker.pose().x_m == 0
    link.status = Status(400, 400)
    tracker.step()  # new baseline
    link.status = Status(500, 500)
    tracker.step()
    assert tracker.pose().x_m == pytest.approx(0.1)


# -- endpoints -------------------------------------------------------------


def test_imu_endpoint(monkeypatch):
    from odysseus_raspberry_pi.server.sensors.router import imu

    class Reader(FakeReader):
        mode_name = "imu"
        errors = 2

    fake = Reader()
    monkeypatch.setattr(imu_module, "_reader", fake)
    assert imu() == {"status": "unavailable", "detail": "the IMU is not answering", "mode": "imu", "errors": 2}
    fake.reading = ImuReading(
        123.456, -1.04, 2.06, (0.0, 0.0, 12.34), (0.123, 0.0, -0.5), Calibration(1, 3, 2, 0), time.monotonic()
    )
    assert imu() == {
        "status": "ok",
        "mode": "imu",
        "heading_deg": 123.5,
        "roll_deg": -1.0,
        "pitch_deg": 2.1,
        "gyro_dps": [0.0, 0.0, 12.3],
        "linear_accel_ms2": [0.12, 0.0, -0.5],
        "calibration": {"system": 1, "gyro": 3, "accel": 2, "mag": 0},
        "errors": 2,
    }


def test_pose_endpoints(monkeypatch, tracker_parts):
    from odysseus_raspberry_pi.server.navigation.router import pose, reset_pose

    tracker, link, _ = tracker_parts
    monkeypatch.setattr(pose_module, "_tracker", tracker)
    assert pose()["status"] == "no encoder data"
    link.status = Status(0, 0)
    tracker.step()
    link.status = Status(234, 234)
    tracker.step()
    assert pose() == {
        "status": "ok",
        "x_m": 0.234,
        "y_m": 0.0,
        "heading_deg": 0.0,
        "distance_m": 0.234,
        "heading_source": "encoders",
    }
    assert reset_pose()["x_m"] == 0.0


def test_page_has_the_imu_and_position_panels():
    from pathlib import Path

    import odysseus_raspberry_pi.server as server

    html = (Path(server.__file__).parent / "templates" / "manual_drive_view.html").read_text()
    for element in ('id="imuHeading"', 'id="imuCalibration"', 'id="pathCanvas"', 'id="poseResetBtn"'):
        assert element in html
    for url in ("/odysseus/sensors/imu", "/odysseus/pose", "/odysseus/pose/reset"):
        assert url in html
