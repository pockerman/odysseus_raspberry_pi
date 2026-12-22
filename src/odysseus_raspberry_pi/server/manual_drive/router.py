import logging

from fastapi import APIRouter
from pydantic import BaseModel, Field

from odysseus_raspberry_pi.control import MotorCMD, MotorCMDType, percent_to_duty
from odysseus_raspberry_pi.server.arduino import get_arduino_serial_comm

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/odysseus/manual-drive", tags=["drive"])


class DriveCommand(BaseModel):
    left_speed: int = Field(ge=-100, le=100)
    right_speed: int = Field(ge=-100, le=100)


@router.post("/drive")
def drive(cmd: DriveCommand):
    """
    Send a motor command with the given left/right wheel speeds, in percent
    of full speed, to the Arduino over serial. The Arduino stops the motors
    if no command arrives for 1 s, so the page repeats commands while driving.
    """
    logger.info("Received drive command: left_speed=%d, right_speed=%d", cmd.left_speed, cmd.right_speed)

    arduino = get_arduino_serial_comm()
    if arduino is None:
        return {"status": "arduino not connected"}

    left = percent_to_duty(cmd.left_speed)
    right = percent_to_duty(cmd.right_speed)
    arduino.set_motor_speed(MotorCMD(l=left, r=right, cmd_type=MotorCMDType.SET))
    return {"status": "ok"}
