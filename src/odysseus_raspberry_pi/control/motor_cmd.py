from enum import StrEnum
from typing import Self

# Largest target wheel speed, in RPM, in either direction. Must match MAX_RPM
# in arduino/odysseus/odysseus.ino, which rejects anything larger.
MAX_RPM = 120


class MotorCMDType(StrEnum):
    SET = "SET"
    STOP = "STOP"


def percent_to_rpm(percent: float) -> int:
    """
    Convert a speed in percent of full speed, -100 to 100, into a target wheel
    speed in RPM, -MAX_RPM to MAX_RPM. Values outside the range are clamped.
    """
    percent = max(-100.0, min(100.0, percent))
    return round(percent * MAX_RPM / 100)


class MotorCMD:
    """
    A command for both motors, serialised as one line of the Arduino protocol:
    ``SET <left> <right>`` or ``STOP``. ``l`` and ``r`` are target wheel speeds
    in RPM, -MAX_RPM to MAX_RPM; the Arduino's PID controllers hold them.
    """

    @classmethod
    def stop(cls) -> Self:
        return cls(l=0, r=0, cmd_type=MotorCMDType.STOP)

    def __init__(self, l: int = 0, r: int = 0, cmd_type: MotorCMDType = MotorCMDType.STOP):
        for name, rpm in (("l", l), ("r", r)):
            if not -MAX_RPM <= rpm <= MAX_RPM:
                raise ValueError(f"{name}={rpm} RPM is outside -{MAX_RPM}..{MAX_RPM}")
        self.cmd_type: MotorCMDType = MotorCMDType(cmd_type)
        if self.cmd_type == MotorCMDType.STOP:
            l = r = 0
        self.l: int = l
        self.r: int = r

    @property
    def is_stop(self) -> bool:
        return self.l == 0 and self.r == 0

    def __str__(self):
        if self.cmd_type == MotorCMDType.STOP:
            return "STOP\n"
        return f"SET {self.l} {self.r}\n"
