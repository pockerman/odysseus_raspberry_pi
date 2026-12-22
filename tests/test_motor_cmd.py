import pytest

from odysseus_raspberry_pi.control import MotorCMD, MotorCMDType, percent_to_duty


def test_set_command_matches_firmware_format():
    assert str(MotorCMD(l=120, r=-80, cmd_type=MotorCMDType.SET)) == "SET 120 -80\n"


def test_stop_command_has_no_arguments():
    assert str(MotorCMD.stop()) == "STOP\n"


@pytest.mark.parametrize("duty", [256, -256])
def test_out_of_range_duty_is_rejected(duty):
    with pytest.raises(ValueError):
        MotorCMD(l=duty, r=0, cmd_type=MotorCMDType.SET)


@pytest.mark.parametrize(
    ("percent", "duty"),
    [(0, 0), (100, 255), (-100, -255), (50, 128), (-50, -128), (150, 255), (-150, -255)],
)
def test_percent_to_duty(percent, duty):
    assert percent_to_duty(percent) == duty
