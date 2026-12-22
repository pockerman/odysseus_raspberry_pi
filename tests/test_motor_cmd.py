import pytest

from odysseus_raspberry_pi.control import MAX_RPM, MotorCMD, MotorCMDType, percent_to_rpm


def test_set_command_matches_firmware_format():
    assert str(MotorCMD(l=60, r=-45, cmd_type=MotorCMDType.SET)) == "SET 60 -45\n"


def test_stop_command_has_no_arguments():
    assert str(MotorCMD.stop()) == "STOP\n"
    assert MotorCMD.stop().is_stop


@pytest.mark.parametrize("rpm", [MAX_RPM + 1, -MAX_RPM - 1])
def test_out_of_range_speed_is_rejected(rpm):
    with pytest.raises(ValueError):
        MotorCMD(l=rpm, r=0, cmd_type=MotorCMDType.SET)


@pytest.mark.parametrize(
    ("percent", "rpm"),
    [(0, 0), (100, MAX_RPM), (-100, -MAX_RPM), (50, MAX_RPM // 2), (150, MAX_RPM), (-150, -MAX_RPM)],
)
def test_percent_to_rpm(percent, rpm):
    assert percent_to_rpm(percent) == rpm
