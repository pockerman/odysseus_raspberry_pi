import logging
import os
import threading

from serial import SerialException

from odysseus_raspberry_pi.comm import ArduinoSerialComm

logger = logging.getLogger(__name__)

# An Uno R4 appears as /dev/ttyACM0. A path under /dev/serial/by-id/ survives
# other USB devices being plugged in, and can be set here.
ARDUINO_SERIAL_PORT = os.environ.get("ODYSSEUS_ARDUINO_PORT", "/dev/ttyACM0")
ARDUINO_BAUDRATE = 115200

_arduino: ArduinoSerialComm | None = None
_lock = threading.Lock()


def get_arduino_serial_comm() -> ArduinoSerialComm | None:
    """
    Return the shared ArduinoSerialComm instance, building it on first use,
    and rebuilding it if the link failed (e.g. the Arduino was unplugged).
    Returns None if the serial connection could not be opened.
    """
    global _arduino
    with _lock:
        if _arduino is not None and not _arduino.is_open:
            logger.warning("Serial link to the Arduino was lost; reopening %s", ARDUINO_SERIAL_PORT)
            _arduino.close()
            _arduino = None
        if _arduino is None:
            try:
                _arduino = ArduinoSerialComm(port=ARDUINO_SERIAL_PORT, baudrate=ARDUINO_BAUDRATE)
            except SerialException:
                logger.warning("Could not open serial connection to the Arduino on %s", ARDUINO_SERIAL_PORT)
        return _arduino
