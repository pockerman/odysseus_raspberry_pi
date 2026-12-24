from fastapi import APIRouter

from odysseus_raspberry_pi.server.imu import get_imu_reader
from odysseus_raspberry_pi.server.obstacle import get_obstacle_guard

router = APIRouter(prefix="/odysseus/sensors", tags=["sensors"])


@router.get("/distance")
def distance():
    """
    Obstacle distances, in centimeters. Only the front HC-SR04 is fitted; rear_cm
    stays null. ``obstacle`` is true when forward motion is being refused.
    """
    guard = get_obstacle_guard()
    front_cm = guard.distance_cm()
    if front_cm is None:
        return {
            "status": "unavailable",
            "detail": "the front distance sensor is not answering",
            "front_cm": None,
            "rear_cm": None,
            "obstacle": False,
            "stop_cm": guard.stop_cm,
        }
    return {
        "status": "ok",
        "front_cm": round(front_cm, 1),
        "rear_cm": None,
        "obstacle": front_cm < guard.stop_cm,
        "stop_cm": guard.stop_cm,
    }


@router.get("/imu")
def imu():
    """
    The latest IMU reading: orientation in degrees, turn rates in degrees per
    second, acceleration without gravity in m/s², and the calibration of each
    sensor from 0 (none) to 3 (full). ``errors`` counts failed I2C reads since
    the server started.
    """
    reader = get_imu_reader()
    reading = reader.latest()
    if reading is None:
        return {
            "status": "unavailable",
            "detail": "the IMU is not answering",
            "mode": reader.mode_name,
            "errors": reader.errors,
        }
    calibration = reading.calibration
    return {
        "status": "ok",
        "mode": reader.mode_name,
        "heading_deg": round(reading.heading_deg, 1),
        "roll_deg": round(reading.roll_deg, 1),
        "pitch_deg": round(reading.pitch_deg, 1),
        "gyro_dps": [round(v, 1) for v in reading.gyro_dps],
        "linear_accel_ms2": [round(v, 2) for v in reading.linear_accel_ms2],
        "calibration": {
            "system": calibration.system,
            "gyro": calibration.gyro,
            "accel": calibration.accel,
            "mag": calibration.mag,
        },
        "errors": reader.errors,
    }
