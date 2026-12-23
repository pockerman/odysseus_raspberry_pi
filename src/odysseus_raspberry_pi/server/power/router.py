import subprocess

from fastapi import APIRouter

from odysseus_raspberry_pi.server.arduino import get_arduino_link

router = APIRouter(prefix="/odysseus", tags=["power"])


@router.post("/power-off")
def power_off():
    """
    Stop the motors and shut down the Raspberry Pi
    """
    arduino = get_arduino_link()
    if arduino is not None:
        arduino.stop()

    #subprocess.Popen(["sudo", "shutdown", "-h", "now"])
    return {"status": "powering off"}
