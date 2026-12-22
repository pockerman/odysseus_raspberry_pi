from dataclasses import dataclass

from odysseus_raspberry_pi.comm import ArduinoSerialComm


@dataclass
class DistanceReading:
    """Latest obstacle distances reported by the Arduino's ultrasonic sensors, in cm; -1 means no echo."""

    front_cm: float
    rear_cm: float


def get_distance_reading(arduino: ArduinoSerialComm) -> DistanceReading:
    """
    Return the front/rear obstacle distances from the Arduino's latest STATUS.

    :param arduino: An open serial connection to the Arduino
    :raises ValueError: If no recent STATUS has been received
    """
    status = arduino.latest_status()
    if status is None:
        raise ValueError("No recent status from the Arduino")
    return DistanceReading(front_cm=status.front_cm, rear_cm=status.rear_cm)
