"""
The BNO055 IMU, read on its own thread so callers never wait on the I2C bus.

Configuration (environment variables):

    ODYSSEUS_IMU_BUS       I2C bus number                                       (1)
    ODYSSEUS_IMU_ADDRESS   0x28 or 0x29; empty tries both                        (empty)
    ODYSSEUS_IMU_MODE      "imu": accelerometer + gyro, heading relative to start;
                           "ndof": adds the magnetometer, heading from magnetic
                           north, but disturbed by the motors                    (imu)
    ODYSSEUS_IMU_CRYSTAL   1 if the board's 32.768 kHz crystal is soldered on    (0)
"""

import logging
import os
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

from odysseus_raspberry_pi.sensors import BNO055, Calibration, open_bno055
from odysseus_raspberry_pi.sensors.bno055 import MODE_IMU, MODE_NDOF

logger = logging.getLogger(__name__)

IMU_MODES = {"imu": MODE_IMU, "ndof": MODE_NDOF}

IMU_BUS = int(os.environ.get("ODYSSEUS_IMU_BUS", "1"))
_address = os.environ.get("ODYSSEUS_IMU_ADDRESS", "").strip()
IMU_ADDRESS = int(_address, 0) if _address else None
IMU_MODE_NAME = os.environ.get("ODYSSEUS_IMU_MODE", "imu").strip().lower()
if IMU_MODE_NAME not in IMU_MODES:
    logger.warning("Unknown ODYSSEUS_IMU_MODE %r; using imu", IMU_MODE_NAME)
    IMU_MODE_NAME = "imu"
IMU_CRYSTAL = os.environ.get("ODYSSEUS_IMU_CRYSTAL", "0").strip() in ("1", "true", "yes")


@dataclass(frozen=True)
class ImuReading:
    heading_deg: float  # 0..360, clockwise seen from above when mounted Z up
    roll_deg: float
    pitch_deg: float
    gyro_dps: tuple[float, float, float]  # turn rates about x, y, z, degrees per second
    linear_accel_ms2: tuple[float, float, float]  # acceleration with gravity removed
    calibration: Calibration
    at: float  # time.monotonic() when it was read


def _open_imu() -> BNO055:
    return open_bno055(
        bus_number=IMU_BUS, address=IMU_ADDRESS, mode=IMU_MODES[IMU_MODE_NAME], external_crystal=IMU_CRYSTAL
    )


class ImuReader:
    """
    Reads the IMU every ``interval_s`` seconds and keeps the latest reading.

    If the IMU cannot be opened, or ``max_failures`` reads in a row fail (the
    BNO055's clock stretching can upset the Pi's I2C), it is closed and opened
    again after ``retry_s`` seconds. Failed reads are counted, so bus trouble
    shows on the page.

    Every ``mode_check_s`` seconds the reader also checks that the chip is still
    in its operating mode. A chip that reset (a power dip, a loose wire) falls
    back to config mode, where every reading is 0; it is then started again.
    """

    def __init__(
        self,
        imu_factory: Callable[[], BNO055] = _open_imu,
        interval_s: float = 0.02,
        retry_s: float = 10.0,
        max_failures: int = 25,
        mode_name: str = IMU_MODE_NAME,
        mode_check_s: float = 1.0,
    ):
        self.mode_name = mode_name
        self._imu_factory = imu_factory
        self._interval_s = interval_s
        self._retry_s = retry_s
        self._max_failures = max_failures
        self._mode_check_s = mode_check_s
        self._imu: BNO055 | None = None
        self._reading: ImuReading | None = None
        self._errors = 0
        self._lock = threading.Lock()
        self._stopping = threading.Event()
        self._thread = threading.Thread(target=self._run, name="imu-reader", daemon=True)
        self._thread.start()

    @property
    def address(self) -> int | None:
        imu = self._imu
        return imu.address if imu is not None else None

    @property
    def errors(self) -> int:
        """Failed reads since the server started."""
        with self._lock:
            return self._errors

    def latest(self, max_age_s: float = 0.5) -> ImuReading | None:
        """The latest reading, or None if there is none from the last ``max_age_s`` seconds."""
        with self._lock:
            reading = self._reading
        if reading is None or time.monotonic() - reading.at > max_age_s:
            return None
        return reading

    def close(self) -> None:
        self._stopping.set()
        self._thread.join(timeout=2.0)
        self._close_imu()

    def _close_imu(self) -> None:
        imu, self._imu = self._imu, None
        if imu is not None:
            try:
                imu.close()
            except OSError:
                pass

    def _open(self) -> None:
        try:
            imu = self._imu_factory()
        except (OSError, RuntimeError, ImportError) as e:
            logger.warning("IMU unavailable (%s); retrying in %.0f s", e, self._retry_s)
            return
        logger.info("IMU ready at 0x%02x in %s mode", imu.address, self.mode_name)
        self._imu = imu

    def _read(self, imu: BNO055) -> ImuReading:
        heading, roll, pitch = imu.euler()
        return ImuReading(
            heading_deg=heading,
            roll_deg=roll,
            pitch_deg=pitch,
            gyro_dps=imu.gyro(),
            linear_accel_ms2=imu.linear_acceleration(),
            calibration=imu.calibration(),
            at=time.monotonic(),
        )

    def _run(self) -> None:
        next_open = 0.0
        next_mode_check = 0.0
        failures = 0
        while not self._stopping.is_set():
            if self._imu is None and time.monotonic() >= next_open:
                self._open()
                next_open = time.monotonic() + self._retry_s
                failures = 0

            imu = self._imu
            if imu is not None and time.monotonic() >= next_mode_check:
                next_mode_check = time.monotonic() + self._mode_check_s
                try:
                    lost_mode = imu.operating_mode() != imu.mode
                except OSError:
                    lost_mode = False  # counted by the read below
                if lost_mode:
                    logger.warning("IMU left %s mode (it reset?); starting it again", self.mode_name)
                    self._close_imu()
                    with self._lock:
                        self._reading = None
                    next_open = 0.0
                    imu = None

            if imu is not None:
                try:
                    reading = self._read(imu)
                except OSError:
                    failures += 1
                    with self._lock:
                        self._errors += 1
                    if failures >= self._max_failures:
                        logger.warning("IMU stopped answering; reopening in %.0f s", self._retry_s)
                        self._close_imu()
                        next_open = time.monotonic() + self._retry_s
                else:
                    failures = 0
                    with self._lock:
                        self._reading = reading

            self._stopping.wait(self._interval_s)


_reader: ImuReader | None = None
_reader_lock = threading.Lock()


def get_imu_reader() -> ImuReader:
    """The shared reader, started on first use."""
    global _reader
    with _reader_lock:
        if _reader is None:
            _reader = ImuReader()
        return _reader
