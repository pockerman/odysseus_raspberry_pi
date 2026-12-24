"""The BNO055 driver against a fake I2C bus holding the chip's registers."""

import struct

import pytest

import odysseus_raspberry_pi.sensors.bno055 as bno055
from odysseus_raspberry_pi.sensors import BNO055, Calibration


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr(bno055, "BOOT_TIME_S", 0)
    monkeypatch.setattr(bno055, "TO_CONFIG_S", 0)
    monkeypatch.setattr(bno055, "FROM_CONFIG_S", 0)
    monkeypatch.setattr(bno055.time, "sleep", lambda s: None)


class FakeBus:
    """A BNO055 at ``address``; any other address does not answer."""

    def __init__(self, address=0x28, ignores_mode=False):
        self.address = address
        self.ignores_mode = ignores_mode
        self.regs = bytearray(0x80)
        self.regs[0x00] = 0xA0
        self.writes = []
        self.closed = False

    def _check(self, address):
        if address != self.address:
            raise OSError(121, "Remote I/O error")

    def read_byte_data(self, address, register):
        self._check(address)
        return self.regs[register]

    def write_byte_data(self, address, register, value):
        self._check(address)
        self.writes.append((register, value))
        if register == 0x3D and self.ignores_mode:
            return
        if register != 0x00:
            self.regs[register] = value

    def read_i2c_block_data(self, address, register, length):
        self._check(address)
        return list(self.regs[register : register + length])

    def write_i2c_block_data(self, address, register, data):
        self._check(address)
        self.writes.append((register, tuple(data)))
        self.regs[register : register + len(data)] = bytes(data)

    def close(self):
        self.closed = True


@pytest.mark.parametrize("address", [0x28, 0x29])
def test_finds_the_chip_at_either_address(address):
    assert BNO055(FakeBus(address)).address == address


def test_no_chip_raises():
    with pytest.raises(RuntimeError, match="No BNO055"):
        BNO055(FakeBus(0x50))


def test_begin_resets_and_starts_the_mode():
    bus = FakeBus()
    BNO055(bus).begin(bno055.MODE_IMU, external_crystal=True)
    registers = [r for r, _ in bus.writes]
    assert (0x3D, 0x00) in bus.writes  # config mode first
    assert (0x3F, 0x20) in bus.writes  # reset
    assert (0x3F, 0x80) in bus.writes  # external crystal
    assert registers.index(0x3B) > bus.writes.index((0x3F, 0x20))  # units set after the reset
    assert bus.writes[-1] == (0x3D, 0x08)  # IMU mode last


def test_begin_without_crystal_keeps_the_internal_clock():
    bus = FakeBus()
    BNO055(bus).begin(bno055.MODE_NDOF)
    assert (0x3F, 0x80) not in bus.writes
    assert bus.writes[-1] == (0x3D, 0x0C)


def test_readings_are_scaled_to_units():
    bus = FakeBus()
    bus.regs[0x1A:0x20] = struct.pack("<hhh", int(90.5 * 16), -160, 84)
    bus.regs[0x14:0x1A] = struct.pack("<hhh", 0, 16, -32)
    bus.regs[0x08:0x0E] = struct.pack("<hhh", 12, -34, 981)
    bus.regs[0x28:0x2E] = struct.pack("<hhh", 50, 0, -100)
    bus.regs[0x20:0x28] = struct.pack("<hhhh", 1 << 14, 0, 0, 0)
    bus.regs[0x34] = 0xFB
    imu = BNO055(bus)
    assert imu.euler() == (90.5, -10.0, 5.25)
    assert imu.gyro() == (0.0, 1.0, -2.0)
    assert imu.acceleration() == (0.12, -0.34, 9.81)
    assert imu.linear_acceleration() == (0.5, 0.0, -1.0)
    assert imu.quaternion() == (1.0, 0.0, 0.0, 0.0)
    assert imu.temperature() == -5


def test_calibration_status():
    bus = FakeBus()
    bus.regs[0x35] = 0b11_10_01_00
    assert BNO055(bus).calibration() == Calibration(system=3, gyro=2, accel=1, mag=0)
    assert Calibration.from_byte(0xFF).fully_calibrated
    assert not Calibration.from_byte(0xFE).fully_calibrated


def test_calibration_offsets_round_trip_in_config_mode():
    bus = FakeBus()
    bus.regs[0x55:0x6B] = bytes(range(22))
    imu = BNO055(bus)
    imu.begin(bno055.MODE_IMU)
    assert imu.calibration_offsets() == bytes(range(22))
    imu.set_calibration_offsets(bytes(22))
    assert bus.regs[0x55:0x6B] == bytes(22)
    assert bus.writes[-2] == (0x55, tuple(bytes(22)))
    assert bus.writes[-1] == (0x3D, 0x08)  # back in IMU mode
    with pytest.raises(ValueError):
        imu.set_calibration_offsets(b"short")


def test_close_closes_the_bus():
    bus = FakeBus()
    BNO055(bus).close()
    assert bus.closed


def test_a_mode_the_chip_ignores_is_retried_then_refused():
    bus = FakeBus(ignores_mode=True)
    imu = BNO055(bus)
    with pytest.raises(RuntimeError, match="did not switch"):
        imu.set_mode(bno055.MODE_IMU)
    assert bus.writes.count((0x3D, 0x08)) == 3


def test_operating_mode_reports_what_the_chip_is_in():
    bus = FakeBus()
    imu = BNO055(bus)
    imu.begin(bno055.MODE_IMU)
    assert imu.operating_mode() == imu.mode == bno055.MODE_IMU
    bus.regs[0x3D] = 0x00  # the chip reset
    assert imu.operating_mode() == bno055.MODE_CONFIG
