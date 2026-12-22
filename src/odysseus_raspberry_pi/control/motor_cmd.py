from enum import StrEnum
from typing import Self

# Largest PWM duty the Arduino accepts, in either direction.
MAX_DUTY = 255


class MotorCMDType(StrEnum):
    SET = "SET"
    STOP = "STOP"


def percent_to_duty(percent: float) -> int:
    """
    Convert a speed in percent of full speed, -100 to 100, into the signed PWM
    duty the Arduino expects, -255 to 255. Values outside the range are clamped.
    """
    percent = max(-100.0, min(100.0, percent))
    return round(percent * MAX_DUTY / 100)


class MotorCMD:
    """
    A command for both motors, serialised as one line of the Arduino protocol:
    ``SET <left> <right>`` or ``STOP``. ``l`` and ``r`` are signed PWM duties,
    -255 to 255.
    """

    @classmethod
    def stop(cls) -> Self:
        return cls(l=0, r=0, cmd_type=MotorCMDType.STOP)

    def __init__(self, l: int = 0, r: int = 0, cmd_type: MotorCMDType = MotorCMDType.STOP):
        for name, duty in (("l", l), ("r", r)):
            if not -MAX_DUTY <= duty <= MAX_DUTY:
                raise ValueError(f"{name}={duty} is outside -{MAX_DUTY}..{MAX_DUTY}")
        self.l: int = l
        self.r: int = r
        self.cmd_type: MotorCMDType = MotorCMDType(cmd_type)

    def __str__(self):
        if self.cmd_type == MotorCMDType.STOP:
            return "STOP\n"
        return f"SET {self.l} {self.r}\n"
