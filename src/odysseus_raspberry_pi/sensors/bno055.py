"""
Bosch BNO055 IMU (the WCMCU-055 board) on the Raspberry Pi's I2C bus.

The driver talks to the chip's registers directly through an smbus2-style bus:
check the chip id, reset, pick units, choose a fusion mode, read the data
registers. Wiring: VCC to 3.3 V, GND, ATX (SDA) to GPIO2 (pin 3), LRX (SCL) to
GPIO3 (pin 5); the board's S0 and S1 pads must both be bridged to ground (I2C).
"""

from __future__ import annotations

import struct
import time
from dataclasses import dataclass

# The address is 0x28 when the board's I2C (address select) pad is low,
# 0x29 when it is high.
ADDRESSES = (0x28, 0x29)
CHIP_ID = 0xA0

# Registers on page 0.
REG_CHIP_ID = 0x00
REG_PAGE_ID = 0x07
REG_ACC_DATA = 0x08  # accelerometer x, y, z
REG_MAG_DATA = 0x0E  # magnetometer x, y, z
REG_GYR_DATA = 0x14  # gyroscope x, y, z
REG_EUL_DATA = 0x1A  # heading, roll, pitch
REG_QUA_DATA = 0x20  # quaternion w, x, y, z
REG_LIA_DATA = 0x28  # linear acceleration (gravity removed) x, y, z
REG_GRV_DATA = 0x2E  # gravity vector x, y, z
REG_TEMP = 0x34
REG_CALIB_STAT = 0x35
REG_ST_RESULT = 0x36
REG_SYS_STATUS = 0x39
REG_SYS_ERR = 0x3A
REG_UNIT_SEL = 0x3B
REG_OPR_MODE = 0x3D
REG_PWR_MODE = 0x3E
REG_SYS_TRIGGER = 0x3F
REG_CALIB_OFFSETS = 0x55  # 22 bytes, 0x55 to 0x6A
CALIB_OFFSETS_LENGTH = 22

# Operating modes. The fusion modes (IMU, NDOF) combine the raw sensors on
# the chip itself.
MODE_CONFIG = 0x00
MODE_ACCONLY = 0x01
MODE_MAGONLY = 0x02
MODE_GYROONLY = 0x03
MODE_AMG = 0x07  # all three raw sensors, no fusion
MODE_IMU = 0x08  # accelerometer + gyroscope fusion, relative heading
MODE_COMPASS = 0x09
MODE_NDOF = 0x0C  # all three sensors fused, absolute heading

POWER_NORMAL = 0x00
TRIGGER_RESET = 0x20
TRIGGER_EXTERNAL_CRYSTAL = 0x80

# Scale factors with the default units (UNIT_SEL = 0).
ACC_LSB_PER_MS2 = 100.0
MAG_LSB_PER_UT = 16.0
GYR_LSB_PER_DPS = 16.0
EUL_LSB_PER_DEG = 16.0
QUA_LSB = float(1 << 14)

# Datasheet timings, with some margin.
BOOT_TIME_S = 0.7
TO_CONFIG_S = 0.025
FROM_CONFIG_S = 0.01


@dataclass(frozen=True)
class Calibration:
    """Each value runs from 0 (not calibrated) to 3 (fully calibrated)."""

    system: int
    gyro: int
    accel: int
    mag: int

    @classmethod
    def from_byte(cls, value: int) -> Calibration:
        return cls(
            system=(value >> 6) & 0x03,
            gyro=(value >> 4) & 0x03,
            accel=(value >> 2) & 0x03,
            mag=value & 0x03,
        )

    @property
    def fully_calibrated(self) -> bool:
        return min(self.system, self.gyro, self.accel, self.mag) == 3


class BNO055:
    """Reads a BNO055 through an smbus2-style bus object.

    ``bus`` needs read_byte_data, write_byte_data, read_i2c_block_data and
    write_i2c_block_data, which smbus2.SMBus provides.
    """

    def __init__(self, bus, address: int | None = None) -> None:
        self._bus = bus
        self.address = address if address is not None else self._find_address()
        self._mode = MODE_CONFIG

    # -- low level -----------------------------------------------------------

    def _read_byte(self, register: int) -> int:
        return self._bus.read_byte_data(self.address, register)

    def _write_byte(self, register: int, value: int) -> None:
        self._bus.write_byte_data(self.address, register, value)

    def _read_block(self, register: int, length: int) -> bytes:
        return bytes(self._bus.read_i2c_block_data(self.address, register, length))

    def _read_vector(self, register: int, count: int, scale: float) -> tuple[float, ...]:
        raw = struct.unpack(f"<{count}h", self._read_block(register, 2 * count))
        return tuple(value / scale for value in raw)

    def _find_address(self) -> int:
        for address in ADDRESSES:
            try:
                if self._bus.read_byte_data(address, REG_CHIP_ID) == CHIP_ID:
                    return address
            except OSError:
                continue
        raise RuntimeError(
            "No BNO055 found at 0x28 or 0x29. Check the wiring and the S0/S1 "
            "jumpers, and run 'i2cdetect -y 1'."
        )

    def _wait_for_chip(self, timeout_s: float = 2.0) -> None:
        # While it boots, the chip does not answer, so reads raise OSError.
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            try:
                if self._read_byte(REG_CHIP_ID) == CHIP_ID:
                    return
            except OSError:
                pass
            time.sleep(0.01)
        raise RuntimeError("The BNO055 did not come back after a reset.")

    # -- set up --------------------------------------------------------------

    def begin(self, mode: int = MODE_NDOF, external_crystal: bool = False) -> None:
        """Reset the chip and start it in ``mode``."""
        self._wait_for_chip()
        self.set_mode(MODE_CONFIG)
        self._write_byte(REG_SYS_TRIGGER, TRIGGER_RESET)
        time.sleep(BOOT_TIME_S)
        self._wait_for_chip()

        self._write_byte(REG_PWR_MODE, POWER_NORMAL)
        time.sleep(0.01)
        self._write_byte(REG_PAGE_ID, 0)
        # m/s^2, degrees per second, degrees, Celsius.
        self._write_byte(REG_UNIT_SEL, 0x00)
        # Only use the external 32.768 kHz crystal if it is soldered on.
        self._write_byte(
            REG_SYS_TRIGGER, TRIGGER_EXTERNAL_CRYSTAL if external_crystal else 0x00
        )
        time.sleep(0.01)
        self.set_mode(mode)

    def close(self) -> None:
        """Close the bus, if it can be closed."""
        close = getattr(self._bus, "close", None)
        if close is not None:
            close()

    def set_mode(self, mode: int, attempts: int = 3) -> None:
        """
        Switch the operating mode and check that the chip took it: a write lost
        on the bus would otherwise leave it in config mode, reading all zeros.

        :raises RuntimeError: If the chip is still in another mode after ``attempts`` tries
        """
        for _ in range(attempts):
            self._write_byte(REG_OPR_MODE, mode)
            time.sleep(TO_CONFIG_S if mode == MODE_CONFIG else FROM_CONFIG_S)
            if self.operating_mode() == mode:
                self._mode = mode
                return
        raise RuntimeError(f"The BNO055 did not switch to mode 0x{mode:02x}.")

    @property
    def mode(self) -> int:
        """The mode this driver last set."""
        return self._mode

    def operating_mode(self) -> int:
        """The mode the chip reports it is in. It falls back to config mode (0) after a reset."""
        return self._read_byte(REG_OPR_MODE) & 0x0F

    def self_test(self) -> dict[str, bool]:
        """The power-on self test: True means that part passed."""
        result = self._read_byte(REG_ST_RESULT)
        return {
            "accel": bool(result & 0x01),
            "mag": bool(result & 0x02),
            "gyro": bool(result & 0x04),
            "mcu": bool(result & 0x08),
        }

    def status(self) -> tuple[int, int]:
        """(system status, system error). Status 5 means fusion is running."""
        return self._read_byte(REG_SYS_STATUS), self._read_byte(REG_SYS_ERR)

    # -- data ----------------------------------------------------------------

    def acceleration(self) -> tuple[float, float, float]:
        """m/s^2, including gravity."""
        return self._read_vector(REG_ACC_DATA, 3, ACC_LSB_PER_MS2)

    def magnetic(self) -> tuple[float, float, float]:
        """Micro tesla."""
        return self._read_vector(REG_MAG_DATA, 3, MAG_LSB_PER_UT)

    def gyro(self) -> tuple[float, float, float]:
        """Degrees per second."""
        return self._read_vector(REG_GYR_DATA, 3, GYR_LSB_PER_DPS)

    def euler(self) -> tuple[float, float, float]:
        """(heading, roll, pitch) in degrees. Needs a fusion mode."""
        return self._read_vector(REG_EUL_DATA, 3, EUL_LSB_PER_DEG)

    def quaternion(self) -> tuple[float, float, float, float]:
        """(w, x, y, z), unit length. Needs a fusion mode."""
        return self._read_vector(REG_QUA_DATA, 4, QUA_LSB)

    def linear_acceleration(self) -> tuple[float, float, float]:
        """m/s^2 with gravity removed. Needs a fusion mode."""
        return self._read_vector(REG_LIA_DATA, 3, ACC_LSB_PER_MS2)

    def gravity(self) -> tuple[float, float, float]:
        """The gravity vector in m/s^2. Needs a fusion mode."""
        return self._read_vector(REG_GRV_DATA, 3, ACC_LSB_PER_MS2)

    def temperature(self) -> int:
        """Degrees Celsius."""
        return struct.unpack("<b", bytes([self._read_byte(REG_TEMP)]))[0]

    # -- calibration ---------------------------------------------------------

    def calibration(self) -> Calibration:
        return Calibration.from_byte(self._read_byte(REG_CALIB_STAT))

    def calibration_offsets(self) -> bytes:
        """The 22 offset bytes, to save once the sensor is calibrated."""
        mode = self._mode
        self.set_mode(MODE_CONFIG)
        try:
            return self._read_block(REG_CALIB_OFFSETS, CALIB_OFFSETS_LENGTH)
        finally:
            self.set_mode(mode)

    def set_calibration_offsets(self, offsets: bytes) -> None:
        """Restore offsets saved by calibration_offsets()."""
        if len(offsets) != CALIB_OFFSETS_LENGTH:
            raise ValueError(f"expected {CALIB_OFFSETS_LENGTH} bytes, got {len(offsets)}")
        mode = self._mode
        self.set_mode(MODE_CONFIG)
        try:
            self._bus.write_i2c_block_data(self.address, REG_CALIB_OFFSETS, list(offsets))
        finally:
            self.set_mode(mode)


def open_bno055(
    bus_number: int = 1,
    address: int | None = None,
    mode: int = MODE_IMU,
    external_crystal: bool = False,
) -> BNO055:
    """
    Open I2C bus ``bus_number``, find the BNO055 and start it in ``mode``.

    :raises OSError: If the bus cannot be opened or the chip stops answering
    :raises RuntimeError: If no BNO055 answers
    """
    # Imported here so the rest of the code loads on machines without I2C.
    from smbus2 import SMBus

    bus = SMBus(bus_number)
    try:
        imu = BNO055(bus, address)
        imu.begin(mode, external_crystal=external_crystal)
    except Exception:
        bus.close()
        raise
    return imu
