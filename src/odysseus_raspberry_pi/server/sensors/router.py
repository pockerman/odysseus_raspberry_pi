from fastapi import APIRouter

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
