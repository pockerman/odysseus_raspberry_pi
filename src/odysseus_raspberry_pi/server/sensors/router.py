from fastapi import APIRouter

router = APIRouter(prefix="/odysseus/sensors", tags=["sensors"])


@router.get("/distance")
def distance():
    """
    Front/rear obstacle distances, in centimeters.

    The HC-SR04 sensors are being moved from the Arduino to the Raspberry Pi
    and are not read by anything yet, so no distances are available.
    """
    return {"status": "unavailable", "detail": "distance sensors are not connected to the Pi yet"}
