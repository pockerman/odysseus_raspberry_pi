import logging
import threading
from dataclasses import asdict

from fastapi import APIRouter
from pydantic import BaseModel, Field

from odysseus_raspberry_pi.control import MAX_RPM, MotorCMD, MotorCMDType, percent_to_rpm
from odysseus_raspberry_pi.server.arduino import get_arduino_link
from odysseus_raspberry_pi.server.obstacle import get_obstacle_guard

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/odysseus/manual-drive", tags=["drive"])

# Emergency stop latch. It lives here rather than in the Arduino link so that it
# survives the link being reopened; only POST /resume clears it.
_estop = threading.Event()


class DriveCommand(BaseModel):
    left_speed: int = Field(ge=-100, le=100)
    right_speed: int = Field(ge=-100, le=100)


@router.post("/drive")
def drive(cmd: DriveCommand):
    """
    Convert the left/right wheel speeds, in percent of full speed, into target
    speeds in RPM and send them to the Arduino, whose PID controllers hold them.

    The Arduino stops the motors if no command arrives for 1 s, so the page
    repeats commands while driving. After the Arduino reports a fault, motion
    commands are refused until a stop (stick released) clears it, so a held
    stick cannot restart a wheel that keeps faulting.

    Forward motion is refused, and the motors stopped, while the front sensor
    sees an obstacle closer than the stop distance; reversing and turning on
    the spot are still allowed, so the robot can get away from it.
    """
    logger.debug("Received drive command: left_speed=%d, right_speed=%d", cmd.left_speed, cmd.right_speed)

    if _estop.is_set():
        arduino = get_arduino_link()
        # Re-engage it if the Arduino was reset since, which clears its own latch.
        if arduino is not None and not arduino.estopped:
            arduino.emergency_stop()
        return {"status": "estopped"}

    arduino = get_arduino_link()
    if arduino is None:
        return {"status": "arduino not connected"}

    motor_cmd = MotorCMD(l=percent_to_rpm(cmd.left_speed), r=percent_to_rpm(cmd.right_speed), cmd_type=MotorCMDType.SET)

    if motor_cmd.is_stop:
        arduino.stop()
        arduino.clear_fault()
        return {"status": "ok"}

    fault = arduino.fault
    if fault is not None:
        arduino.stop()
        return {"status": "fault", "fault": asdict(fault)}

    guard = get_obstacle_guard()
    if guard.blocks(motor_cmd):
        arduino.stop()
        return {"status": "obstacle", "front_cm": guard.distance_cm(), "stop_cm": guard.stop_cm}

    arduino.set_motor_speed(motor_cmd)
    return {"status": "ok"}


@router.post("/estop")
def estop():
    """
    Emergency stop: brake both motors at once and refuse drive commands until
    POST /resume. Latched on the Pi even if the Arduino is not connected.
    """
    _estop.set()
    logger.warning("Emergency stop requested")
    arduino = get_arduino_link()
    if arduino is None:
        return {"status": "estopped", "arduino": "not connected"}
    arduino.emergency_stop()
    return {"status": "estopped"}


@router.post("/resume")
def resume():
    """
    Release the emergency stop. The motors stay still until the next drive command.
    """
    _estop.clear()
    logger.info("Emergency stop released")
    arduino = get_arduino_link()
    if arduino is not None:
        arduino.resume()
    return {"status": "ok"}


@router.get("/status")
def status():
    """
    Report the target and measured speed of each wheel, in RPM, and the
    cumulative encoder counts, from the Arduino's latest status.
    """
    arduino = get_arduino_link()
    if arduino is None:
        return {"status": "arduino not connected", "estop": _estop.is_set()}

    target = arduino.last_command
    fault = arduino.fault
    reply = {
        "max_rpm": MAX_RPM,
        "estop": _estop.is_set(),
        "target": {"left": target.l, "right": target.r},
        "fault": asdict(fault) if fault is not None else None,
    }

    latest = arduino.latest_status()
    if latest is None:
        return {"status": "no data", **reply}

    return {
        "status": "ok",
        **reply,
        "motors": {"left": latest.left_rpm, "right": latest.right_rpm},
        "encoders": {"left": latest.left_count, "right": latest.right_count},
    }
