"""ArduinoMqttComm against a fake paho client: no broker needed."""

from types import SimpleNamespace

import pytest

from odysseus_raspberry_pi.comm import ArduinoMqttComm, ArduinoStatus
from odysseus_raspberry_pi.comm.arduino_mqtt_communication import (
    TOPIC_CMD,
    TOPIC_EVENTS,
    TOPIC_ONLINE,
    TOPIC_STATUS,
)
from odysseus_raspberry_pi.control import MotorCMD, MotorCMDType


class FakeReasonCode:
    def __init__(self, failure=False):
        self.is_failure = failure


class FakeMqttClient:
    """Records what ArduinoMqttComm asks of paho; tests call the callbacks it set."""

    def __init__(self, client_id):
        self.client_id = client_id
        self.published = []
        self.subscribed = []
        self.credentials = None
        self.connect_args = None
        self.loop_running = False
        self.disconnected = False

    def username_pw_set(self, username, password):
        self.credentials = (username, password)

    def reconnect_delay_set(self, min_delay, max_delay):
        pass

    def connect_async(self, host, port, keepalive):
        self.connect_args = (host, port)

    def loop_start(self):
        self.loop_running = True

    def loop_stop(self):
        self.loop_running = False

    def disconnect(self):
        self.disconnected = True

    def subscribe(self, topics):
        self.subscribed.extend(topics)

    def publish(self, topic, payload, qos=0):
        self.published.append((topic, payload, qos))

    # Helpers that play the broker's part.
    def broker_up(self):
        self.on_connect(self, None, None, FakeReasonCode())

    def broker_down(self):
        self.on_disconnect(self, None, None, FakeReasonCode(True))

    def deliver(self, topic, payload):
        self.on_message(self, None, SimpleNamespace(topic=topic, payload=payload.encode()))


@pytest.fixture
def mqtt_link():
    comm = ArduinoMqttComm(host="broker", port=1883, username="u", password="p", client_factory=FakeMqttClient)
    yield comm, comm.client
    comm.close()


def online(client):
    client.broker_up()
    client.deliver(TOPIC_ONLINE, "1")


def test_connects_with_credentials_in_the_background(mqtt_link):
    _, client = mqtt_link
    assert client.connect_args == ("broker", 1883)
    assert client.credentials == ("u", "p")
    assert client.loop_running


def test_subscribes_on_every_connect(mqtt_link):
    _, client = mqtt_link
    client.broker_up()
    client.broker_up()
    topics = [t for t, _ in client.subscribed]
    assert topics.count(TOPIC_STATUS) == topics.count(TOPIC_EVENTS) == topics.count(TOPIC_ONLINE) == 2


def test_open_only_while_broker_and_arduino_are_connected(mqtt_link):
    comm, client = mqtt_link
    assert not comm.is_open
    client.broker_up()
    assert not comm.is_open
    client.deliver(TOPIC_ONLINE, "1")
    assert comm.is_open
    client.deliver(TOPIC_ONLINE, "0")
    assert not comm.is_open
    client.deliver(TOPIC_ONLINE, "1")
    client.broker_down()
    assert not comm.is_open


def test_commands_are_published_without_newline(mqtt_link):
    comm, client = mqtt_link
    online(client)
    comm.set_motor_speed(MotorCMD(60, -60, MotorCMDType.SET))
    comm.stop()
    comm.emergency_stop()
    comm.resume()
    assert client.published == [
        (TOPIC_CMD, "SET 60 -60", 0),
        (TOPIC_CMD, "STOP", 1),
        (TOPIC_CMD, "ESTOP", 1),
        (TOPIC_CMD, "RESUME", 1),
    ]


def test_status_and_events_update_the_shared_state(mqtt_link):
    comm, client = mqtt_link
    online(client)
    client.deliver(TOPIC_STATUS, '{"motors":{"left":12.5,"right":-3.0},"encoders":{"left":100,"right":-40}}')
    assert comm.latest_status() == ArduinoStatus(12.5, -3.0, 100, -40)

    comm.set_motor_speed(MotorCMD(60, 60, MotorCMDType.SET))
    client.deliver(TOPIC_EVENTS, '{"fault":"no_speed","wheel":"right"}')
    assert comm.fault.reason == "no_speed" and comm.fault.wheel == "right"
    assert comm.last_command.is_stop

    client.deliver(TOPIC_EVENTS, '{"event":"estop"}')
    assert comm.estopped
    client.deliver(TOPIC_EVENTS, '{"event":"resumed"}')
    assert not comm.estopped


def test_arduino_dropping_off_resets_the_target(mqtt_link):
    comm, client = mqtt_link
    online(client)
    comm.set_motor_speed(MotorCMD(60, 60, MotorCMDType.SET))
    client.deliver(TOPIC_ONLINE, "0")
    assert comm.last_command.is_stop


def test_close_disconnects(mqtt_link):
    comm, client = mqtt_link
    online(client)
    comm.close()
    assert client.disconnected and not client.loop_running
    assert not comm.is_open
