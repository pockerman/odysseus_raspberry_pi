"""
The server's one link to the Arduino, over MQTT (the default) or USB serial.

Configuration (environment variables):

    ODYSSEUS_ARDUINO_LINK   "mqtt" or "serial"                          (mqtt)
    ODYSSEUS_MQTT_HOST      broker address                              (localhost)
    ODYSSEUS_MQTT_PORT      broker MQTT port                            (1883)
    ODYSSEUS_MQTT_USERNAME  broker user                                 (none)
    ODYSSEUS_MQTT_PASSWORD  broker password                             (none)
    ODYSSEUS_ARDUINO_PORT   serial device, for the serial link          (/dev/ttyACM0)
"""

import logging
import os
import threading

from serial import SerialException

from odysseus_raspberry_pi.comm import ArduinoLink, ArduinoMqttComm, ArduinoSerialComm

logger = logging.getLogger(__name__)

ARDUINO_LINK = os.environ.get("ODYSSEUS_ARDUINO_LINK", "mqtt").strip().lower()

MQTT_HOST = os.environ.get("ODYSSEUS_MQTT_HOST", "localhost")
MQTT_PORT = int(os.environ.get("ODYSSEUS_MQTT_PORT", "1883"))
MQTT_USERNAME = os.environ.get("ODYSSEUS_MQTT_USERNAME") or None
MQTT_PASSWORD = os.environ.get("ODYSSEUS_MQTT_PASSWORD") or None

# An Uno R4 appears as /dev/ttyACM0. A path under /dev/serial/by-id/ survives
# other USB devices being plugged in, and can be set here.
ARDUINO_SERIAL_PORT = os.environ.get("ODYSSEUS_ARDUINO_PORT", "/dev/ttyACM0")
ARDUINO_BAUDRATE = 115200

_arduino: ArduinoLink | None = None
_lock = threading.Lock()


def _open_serial() -> ArduinoLink | None:
    try:
        return ArduinoSerialComm(port=ARDUINO_SERIAL_PORT, baudrate=ARDUINO_BAUDRATE)
    except SerialException:
        logger.warning("Could not open serial connection to the Arduino on %s", ARDUINO_SERIAL_PORT)
        return None


def peek_arduino_link() -> ArduinoLink | None:
    """
    The link if it has been built, without building or reopening it. For code
    that polls often and only reads what the Arduino sent, such as the pose
    tracker; latest_status() tells whether that is still fresh.
    """
    with _lock:
        return _arduino


def get_arduino_link() -> ArduinoLink | None:
    """
    Return the shared link to the Arduino, building it on first use, or None
    while the Arduino cannot be reached.

    The MQTT link is built once and reconnects on its own; it counts as reachable
    while both the Pi and the Arduino are connected to the broker. The serial link
    is rebuilt if it failed, e.g. after the Arduino was unplugged.
    """
    global _arduino
    with _lock:
        if ARDUINO_LINK == "serial":
            if _arduino is not None and not _arduino.is_open:
                logger.warning("Serial link to the Arduino was lost; reopening %s", ARDUINO_SERIAL_PORT)
                _arduino.close()
                _arduino = None
            if _arduino is None:
                _arduino = _open_serial()
            return _arduino

        if _arduino is None:
            if ARDUINO_LINK != "mqtt":
                logger.warning("Unknown ODYSSEUS_ARDUINO_LINK %r; using mqtt", ARDUINO_LINK)
            logger.info("Connecting to the Arduino through the MQTT broker at %s:%d", MQTT_HOST, MQTT_PORT)
            _arduino = ArduinoMqttComm(
                host=MQTT_HOST, port=MQTT_PORT, username=MQTT_USERNAME, password=MQTT_PASSWORD
            )
        return _arduino if _arduino.is_open else None
