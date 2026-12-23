import logging
import threading

import paho.mqtt.client as mqtt

from .arduino_link import ArduinoLink

logger = logging.getLogger(__name__)

# Must match the topics in arduino/odysseus/odysseus.ino.
TOPIC_CMD = "odysseus/motors/cmd"
TOPIC_STATUS = "odysseus/motors/status"
TOPIC_EVENTS = "odysseus/motors/events"
TOPIC_ONLINE = "odysseus/motors/online"


def _default_client_factory(client_id: str) -> mqtt.Client:
    return mqtt.Client(callback_api_version=mqtt.CallbackAPIVersion.VERSION2, client_id=client_id)


class ArduinoMqttComm(ArduinoLink):
    """
    MQTT link to the Arduino through the broker on the Pi. See ArduinoLink for the protocol.

    Commands are published to ``odysseus/motors/cmd``, one per message; the Arduino
    publishes its status and its events, errors and faults to their own topics, and a
    retained ``odysseus/motors/online`` that is "1" while it is connected and that the
    broker sets to "0" when the Arduino drops off.

    paho reconnects to the broker on its own, so one instance lasts the life of the
    process. ``is_open`` is true only while both the Pi and the Arduino are connected.
    """

    def __init__(
        self,
        host: str = "localhost",
        port: int = 1883,
        username: str | None = None,
        password: str | None = None,
        client_id: str = "odysseus-pi",
        client_factory=_default_client_factory,
    ):
        """
        Start connecting to the broker in the background; this does not wait for it.

        :param host: Broker address; the broker runs on the Pi itself
        :param port: Broker MQTT port
        :param username: Broker user, or None for none
        :param password: Broker password
        :param client_id: MQTT client id; must differ from the Arduino's
        :param client_factory: Builds the paho client from a client id; replaced in tests
        """
        super().__init__()
        self._broker_connected = threading.Event()
        self._arduino_online = threading.Event()
        self._closed = False

        self.client = client_factory(client_id)
        if username:
            self.client.username_pw_set(username, password)
        self.client.on_connect = self._on_connect
        self.client.on_disconnect = self._on_disconnect
        self.client.on_message = self._on_message
        self.client.reconnect_delay_set(min_delay=1, max_delay=5)
        self.client.connect_async(host, port, keepalive=10)
        self.client.loop_start()

    @property
    def broker_connected(self) -> bool:
        return self._broker_connected.is_set()

    @property
    def arduino_online(self) -> bool:
        """Whether the Arduino's retained online flag says it is connected to the broker."""
        return self._arduino_online.is_set()

    @property
    def is_open(self) -> bool:
        return not self._closed and self.broker_connected and self.arduino_online

    def _send(self, line: str) -> None:
        payload = line.strip()
        # An emergency stop or resume must arrive; a lost SET is replaced 250 ms later.
        qos = 1 if payload in ("ESTOP", "RESUME", "STOP") else 0
        self.client.publish(TOPIC_CMD, payload, qos=qos)

    def close(self) -> None:
        """
        Disconnect from the broker and stop the network thread.
        """
        self._closed = True
        self.client.disconnect()
        self.client.loop_stop()

    def _on_connect(self, client, userdata, flags, reason_code, properties=None) -> None:
        if reason_code.is_failure:
            logger.error("MQTT broker refused the connection: %s", reason_code)
            return
        logger.info("Connected to the MQTT broker")
        self._broker_connected.set()
        # Subscribing here renews the subscriptions after every reconnect.
        client.subscribe([(TOPIC_STATUS, 0), (TOPIC_EVENTS, 1), (TOPIC_ONLINE, 1)])

    def _on_disconnect(self, client, userdata, flags, reason_code, properties=None) -> None:
        self._broker_connected.clear()
        if not self._closed:
            logger.warning("Lost the MQTT broker (%s); reconnecting", reason_code)

    def _on_message(self, client, userdata, message) -> None:
        payload = message.payload.decode(errors="replace").strip()
        if message.topic == TOPIC_ONLINE:
            self._set_online(payload == "1")
        elif message.topic in (TOPIC_STATUS, TOPIC_EVENTS):
            self._handle_line(payload)

    def _set_online(self, online: bool) -> None:
        was_online = self._arduino_online.is_set()
        if online:
            self._arduino_online.set()
        else:
            self._arduino_online.clear()
        if online != was_online:
            # Either way the Arduino stopped the motors: it does so when it loses the link.
            self._stopped_by_arduino()
            if online:
                logger.info("Arduino is online over MQTT")
            else:
                logger.warning("Arduino went offline over MQTT")
