// Odysseus motor firmware for the Arduino Uno R4.
//
// Holds each wheel at a target speed, in RPM, with a PID controller fed by the
// wheel's quadrature encoder, and stops the motors if the Raspberry Pi goes quiet.
// The Arduino handles only the motors and their encoders; every other sensor is
// connected to the Pi.
//
// Links: the same messages travel over MQTT (Uno R4 WiFi only) and over USB
// serial, so either can drive the robot. Every outgoing message goes to both.
//
//   MQTT, to the Mosquitto broker on the Pi (see NETWORK SETTINGS below):
//     odysseus/motors/cmd      Pi -> Arduino   one text command per message
//     odysseus/motors/status   Arduino -> Pi   the status JSON below
//     odysseus/motors/events   Arduino -> Pi   event, error and fault JSON
//     odysseus/motors/online   Arduino -> Pi   retained "1" while connected; the
//                                              broker sets "0" when the link drops
//   Losing WiFi or the broker stops both motors.
//
//   USB serial: 115200 baud, one message per line ('\n', '\r' ignored).
//
//   Pi -> Arduino (text)
//     SET <left> <right>   target wheel speeds in RPM, -MAX_RPM..MAX_RPM; positive is forward
//     STOP                 stop both motors; they coast to a halt
//     ESTOP                emergency stop: brake both motors and refuse SET until RESUME
//     RESUME               release the emergency stop; the motors coast, targets stay 0
//
//   Arduino -> Pi (one JSON object per line)
//     {"motors":{"left":<rpm>,"right":<rpm>},"encoders":{"left":<count>,"right":<count>}}
//         every STATUS_INTERVAL_MS. motors: measured wheel speed in RPM.
//         encoders: cumulative signed counts since reset, COUNTS_PER_WHEEL_REV per turn.
//     {"event":"ready"}           after a reset; the counts restart at 0. Over MQTT
//                                 it is sent on the first connection after the reset
//     {"event":"watchdog_stop"}   motors stopped: no command for COMMAND_TIMEOUT_MS
//     {"event":"estop"}           emergency stop engaged (also sent again for a repeated ESTOP)
//     {"event":"resumed"}         emergency stop released
//     {"error":"<reason>"}        the last line was rejected:
//                                 unknown_command, out_of_range, line_too_long, or
//                                 estopped (a SET while the emergency stop is engaged)
//     A reset clears the emergency stop; {"event":"ready"} says so.
//     {"fault":"<reason>","wheel":"left"|"right"}
//                                 both motors stopped; the next SET starts again:
//                                 wrong_direction  the wheel turns against its target:
//                                                  an encoder or motor is wired reversed
//                                 no_speed         near full duty but the wheel does not turn:
//                                                  stalled, or no encoder signal

#include "motor.h"
#include "encoder.h"
#include "speed_controller.h"

#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

// Only the Uno R4 WiFi has a radio; the Minima builds with USB serial alone.
#if defined(ARDUINO_UNOR4_WIFI)
#define ODYSSEUS_HAS_WIFI 1
#include <ArduinoMqttClient.h>
#include <WiFiS3.h>
#else
#define ODYSSEUS_HAS_WIFI 0
#endif

using namespace odysseus;

// ============================================================
// PIN CONFIGURATION
// ============================================================

// Left motor
constexpr uint8_t LEFT_IN1 = 6;
constexpr uint8_t LEFT_IN2 = 7;
constexpr uint8_t LEFT_EN = 5;  // PWM

// Right motor
constexpr uint8_t RIGHT_IN1 = 9;
constexpr uint8_t RIGHT_IN2 = 10;
constexpr uint8_t RIGHT_EN = 3;  // PWM

// Encoders. Every pin needs its own external interrupt; on the Uno R4 these
// use IRQ0, IRQ3, IRQ9 and IRQ2. Pin 13 is avoided because it drives the LED.
constexpr uint8_t LEFT_ENC_A = 2;
constexpr uint8_t LEFT_ENC_B = 12;
constexpr uint8_t RIGHT_ENC_A = 8;
constexpr uint8_t RIGHT_ENC_B = A3;

// Set to true for an encoder that counts down while its wheel drives forward.
constexpr bool LEFT_ENC_REVERSED = false;
constexpr bool RIGHT_ENC_REVERSED = true;

// ============================================================
// MOTOR AND ENCODER DATA: CHECK THESE FOR YOUR MOTORS
// ============================================================

// Encoder lines (pulses per channel) per motor-shaft revolution, and the
// gearbox ratio between the motor shaft and the wheel. The values here are
// placeholders for a typical 11-line Hall encoder on a 30:1 gear motor.
constexpr float ENCODER_LINES_PER_MOTOR_REV = 11.0f;
constexpr float GEAR_RATIO = 30.0f;

// Every edge of both channels is counted, so 4 counts per line.
constexpr float COUNTS_PER_WHEEL_REV = 4.0f * ENCODER_LINES_PER_MOTOR_REV * GEAR_RATIO;

// Largest accepted target speed. Keep it below what the wheels reach at full
// duty on the floor, so the controller has headroom. Must match MAX_RPM on the Pi.
constexpr int MAX_RPM = 120;

// ============================================================
// NETWORK SETTINGS: FILL THESE IN BEFORE UPLOADING
// ============================================================

// Do not commit real values: revert these lines before `git commit`.
// Set MQTT_ENABLED to false to drive over USB serial only.
constexpr bool MQTT_ENABLED = true;
const char WIFI_SSID[] = "your-wifi-name";
const char WIFI_PASSWORD[] = "your-wifi-password";
const char MQTT_BROKER[] = "192.168.1.10";  // the Pi's IP address or hostname
constexpr uint16_t MQTT_PORT = 1883;
const char MQTT_USERNAME[] = "your-mqtt-user";
const char MQTT_PASSWORD[] = "your-mqtt-password";
const char MQTT_CLIENT_ID[] = "odysseus-arduino";

const char TOPIC_CMD[] = "odysseus/motors/cmd";
const char TOPIC_STATUS[] = "odysseus/motors/status";
const char TOPIC_EVENTS[] = "odysseus/motors/events";
const char TOPIC_ONLINE[] = "odysseus/motors/online";

// How long to wait between connection attempts. An attempt blocks the loop
// for a few seconds, so the motors are stopped before each one.
constexpr unsigned long NETWORK_RETRY_MS = 10000;

// The broker marks the Arduino offline about 1.5 keep-alives after it goes quiet.
constexpr unsigned long MQTT_KEEP_ALIVE_MS = 2000;

// ============================================================
// CONTROL SETTINGS
// ============================================================

constexpr unsigned long SERIAL_BAUD = 115200;

// Stop both motors if no valid command arrives within this time.
// The Pi must therefore repeat commands while driving.
constexpr unsigned long COMMAND_TIMEOUT_MS = 1000;

// Speed control loop period.
constexpr unsigned long CONTROL_INTERVAL_MS = 20;

// How often the status line is sent.
constexpr unsigned long STATUS_INTERVAL_MS = 50;

// Smoothing of the measured speed, 0..1: 1 uses each raw sample as it is.
constexpr float SPEED_FILTER_ALPHA = 0.5f;

constexpr int MAX_DUTY = 255;

// Fault detection, so a wrong encoder direction or a missing encoder signal
// cannot leave a motor running at full duty.
constexpr float FAULT_MIN_RPM = 5.0f;
constexpr float FAULT_HIGH_DUTY = 0.9f * MAX_DUTY;
constexpr unsigned long WRONG_DIRECTION_FAULT_MS = 300;
constexpr unsigned long NO_SPEED_FAULT_MS = 1000;

// Starting gains, to be tuned on the robot. kf maps a target speed straight
// to a duty, assuming full duty gives about 2 * MAX_RPM with no load.
const SpeedController::Gains GAINS = {
    static_cast<float>(MAX_DUTY) / (2.0f * MAX_RPM),  // kf
    1.0f,                                               // kp
    4.0f,                                               // ki
    0.0f,                                               // kd
};

// Longest accepted line, without the terminator. "SET -120 -120" is 13.
constexpr size_t MAX_LINE_LENGTH = 31;

// Longest outgoing message; the status message is about 90 characters.
constexpr size_t MAX_MESSAGE_LENGTH = 128;

// ============================================================
// DEVICES AND STATE
// ============================================================

Motor left_motor("left", LEFT_IN1, LEFT_IN2, LEFT_EN);
Motor right_motor("right", RIGHT_IN1, RIGHT_IN2, RIGHT_EN);

QuadratureEncoder left_encoder(LEFT_ENC_A, LEFT_ENC_B, LEFT_ENC_REVERSED);
QuadratureEncoder right_encoder(RIGHT_ENC_A, RIGHT_ENC_B, RIGHT_ENC_REVERSED);

// One wheel: its motor, encoder, controller, target and latest measurement.
struct Wheel
{
    const char* name;
    Motor& motor;
    QuadratureEncoder& encoder;
    SpeedController controller;
    int target_rpm;
    float measured_rpm;
    long last_count;
    unsigned long wrong_direction_since;  // 0 while the condition is absent
    unsigned long no_speed_since;
};

Wheel left_wheel{"left", left_motor, left_encoder, SpeedController(GAINS, MAX_DUTY), 0, 0.0f, 0, 0, 0};
Wheel right_wheel{"right", right_motor, right_encoder, SpeedController(GAINS, MAX_DUTY), 0, 0.0f, 0, 0, 0};

unsigned long last_command_time = 0;
unsigned long last_control_time = 0;
unsigned long last_status_time = 0;

// Emergency stop: motors braked, SET refused, until RESUME or a reset.
bool estopped = false;

void onLeftEncoder() { left_encoder.update(); }
void onRightEncoder() { right_encoder.update(); }

#if ODYSSEUS_HAS_WIFI
WiFiClient wifi_client;
MqttClient mqtt_client(wifi_client);
bool mqtt_was_connected = false;
bool ready_published = false;
unsigned long last_network_attempt = 0;
bool network_attempted = false;
#endif

// ============================================================
// OUTGOING MESSAGES
// ============================================================

bool mqttConnected()
{
#if ODYSSEUS_HAS_WIFI
    return MQTT_ENABLED && mqtt_client.connected();
#else
    return false;
#endif
}

void publish(const char* topic, const char* payload, bool retain = false, uint8_t qos = 0)
{
#if ODYSSEUS_HAS_WIFI
    if (!mqttConnected())
        return;
    mqtt_client.beginMessage(topic, static_cast<unsigned long>(strlen(payload)), retain, qos);
    mqtt_client.print(payload);
    mqtt_client.endMessage();
#else
    (void)topic;
    (void)payload;
    (void)retain;
    (void)qos;
#endif
}

// Sends one message on both links: a line on USB serial, and a message on
// MQTT if it is connected.
void emit(const char* topic, const char* json)
{
    Serial.println(json);
    publish(topic, json);
}

void emitEvent(const char* event)
{
    char buffer[MAX_MESSAGE_LENGTH];
    snprintf(buffer, sizeof(buffer), "{\"event\":\"%s\"}", event);
    emit(TOPIC_EVENTS, buffer);
}

// ============================================================
// MOTOR CONTROL
// ============================================================

// Positive is forward, negative is backward, zero stops the motor.
void setDuty(Motor& motor, int duty)
{
    if (duty > 0)
        motor.forward(static_cast<uint8_t>(duty));
    else if (duty < 0)
        motor.backward(static_cast<uint8_t>(-duty));
    else
        motor.stop();
}

void setTargets(int left_rpm, int right_rpm)
{
    left_wheel.target_rpm = left_rpm;
    right_wheel.target_rpm = right_rpm;
}

void clearFaultTimers(Wheel& wheel)
{
    wheel.wrong_direction_since = 0;
    wheel.no_speed_since = 0;
}

void emergencyStop()
{
    estopped = true;
    clearFaultTimers(left_wheel);
    clearFaultTimers(right_wheel);
    setTargets(0, 0);
    left_wheel.motor.brake();
    right_wheel.motor.brake();
    left_wheel.controller.reset();
    right_wheel.controller.reset();
}

void stopMotors()
{
    clearFaultTimers(left_wheel);
    clearFaultTimers(right_wheel);
    setTargets(0, 0);
    left_wheel.motor.stop();
    right_wheel.motor.stop();
    left_wheel.controller.reset();
    right_wheel.controller.reset();
}

// Tracks how long `active` has held, starting at `now`; true once it has
// held for `limit_ms`. 0 in `since` means not active, so 1 stands in for 0.
bool heldFor(unsigned long& since, bool active, unsigned long now, unsigned long limit_ms)
{
    if (!active)
    {
        since = 0;
        return false;
    }
    if (since == 0)
        since = now == 0 ? 1 : now;
    return now - since >= limit_ms;
}

// Returns the fault reason for the wheel, or nullptr if there is none.
const char* checkFault(Wheel& wheel, float duty, unsigned long now)
{
    const float target = static_cast<float>(wheel.target_rpm);
    const bool wrong_direction = target * wheel.measured_rpm < 0.0f && fabsf(wheel.measured_rpm) > FAULT_MIN_RPM;
    const bool no_speed = fabsf(duty) >= FAULT_HIGH_DUTY && fabsf(wheel.measured_rpm) < FAULT_MIN_RPM;

    if (heldFor(wheel.wrong_direction_since, wrong_direction, now, WRONG_DIRECTION_FAULT_MS))
        return "wrong_direction";
    if (heldFor(wheel.no_speed_since, no_speed, now, NO_SPEED_FAULT_MS))
        return "no_speed";
    return nullptr;
}

void reportFault(const Wheel& wheel, const char* reason)
{
    char buffer[MAX_MESSAGE_LENGTH];
    snprintf(buffer, sizeof(buffer), "{\"fault\":\"%s\",\"wheel\":\"%s\"}", reason, wheel.name);
    emit(TOPIC_EVENTS, buffer);
}

// Measures the wheel's speed over the last dt_s seconds and sets the duty.
// Returns a fault reason, without changing the duty, or nullptr if all is well.
const char* controlWheel(Wheel& wheel, float dt_s, unsigned long now)
{
    const long count = wheel.encoder.count();
    const float raw_rpm = (count - wheel.last_count) / COUNTS_PER_WHEEL_REV / dt_s * 60.0f;
    wheel.last_count = count;
    wheel.measured_rpm += SPEED_FILTER_ALPHA * (raw_rpm - wheel.measured_rpm);

    // Keep measuring, but leave the brakes on.
    if (estopped)
        return nullptr;

    // A zero target stops the motor outright rather than holding it at zero
    // speed, so it does not hum or creep.
    if (wheel.target_rpm == 0)
    {
        wheel.motor.stop();
        wheel.controller.reset();
        clearFaultTimers(wheel);
        return nullptr;
    }

    const float duty = wheel.controller.update(static_cast<float>(wheel.target_rpm), wheel.measured_rpm, dt_s);

    const char* fault = checkFault(wheel, duty, now);
    if (fault == nullptr)
        setDuty(wheel.motor, static_cast<int>(lroundf(duty)));
    return fault;
}

// ============================================================
// COMMANDS
// ============================================================

void sendError(const char* reason)
{
    char buffer[MAX_MESSAGE_LENGTH];
    snprintf(buffer, sizeof(buffer), "{\"error\":\"%s\"}", reason);
    emit(TOPIC_EVENTS, buffer);
}

void processLine(const char* line)
{
    if (line[0] == '\0')
        return;

    // ESTOP comes first and needs nothing else to be valid.
    if (strcmp(line, "ESTOP") == 0)
    {
        emergencyStop();
        last_command_time = millis();
        emitEvent("estop");
        return;
    }

    if (strcmp(line, "RESUME") == 0)
    {
        if (estopped)
        {
            estopped = false;
            stopMotors();
            emitEvent("resumed");
        }
        last_command_time = millis();
        return;
    }

    if (strcmp(line, "STOP") == 0)
    {
        // While estopped the motors stay braked; STOP must not release them.
        if (!estopped)
            stopMotors();
        last_command_time = millis();
        return;
    }

    int left = 0;
    int right = 0;
    int end = -1;

    // %n records where parsing stopped, so trailing text is rejected.
    if (sscanf(line, "SET %d %d %n", &left, &right, &end) == 2 && end >= 0 && line[end] == '\0')
    {
        if (left < -MAX_RPM || left > MAX_RPM || right < -MAX_RPM || right > MAX_RPM)
        {
            sendError("out_of_range");
            return;
        }

        if (estopped)
        {
            sendError("estopped");
            return;
        }

        setTargets(left, right);
        last_command_time = millis();
        return;
    }

    sendError("unknown_command");
}

// Collects characters into lines without allocating. A line that is too
// long is dropped whole, so its tail is never read as a command.
void readSerial()
{
    static char line[MAX_LINE_LENGTH + 1];
    static size_t length = 0;
    static bool overflow = false;

    while (Serial.available() > 0)
    {
        char c = static_cast<char>(Serial.read());

        if (c == '\r')
            continue;

        if (c == '\n')
        {
            if (overflow)
                sendError("line_too_long");
            else
            {
                line[length] = '\0';
                processLine(line);
            }

            length = 0;
            overflow = false;
        }
        else if (length < MAX_LINE_LENGTH)
            line[length++] = c;
        else
            overflow = true;
    }
}

// ============================================================
// STATUS
// ============================================================

// Writes value with one decimal, e.g. -12.3, without printf's float support.
void formatTenths(char* out, size_t size, float value)
{
    const long tenths = lroundf(value * 10.0f);
    const unsigned long magnitude = static_cast<unsigned long>(labs(tenths));
    snprintf(out, size, "%s%lu.%lu", tenths < 0 ? "-" : "", magnitude / 10, magnitude % 10);
}

void sendStatus()
{
    char left_rpm[16];
    char right_rpm[16];
    formatTenths(left_rpm, sizeof(left_rpm), left_wheel.measured_rpm);
    formatTenths(right_rpm, sizeof(right_rpm), right_wheel.measured_rpm);

    char buffer[MAX_MESSAGE_LENGTH];
    snprintf(buffer, sizeof(buffer), "{\"motors\":{\"left\":%s,\"right\":%s},\"encoders\":{\"left\":%ld,\"right\":%ld}}",
             left_rpm, right_rpm, left_wheel.last_count, right_wheel.last_count);
    emit(TOPIC_STATUS, buffer);
}

// ============================================================
// MQTT LINK
// ============================================================

#if ODYSSEUS_HAS_WIFI
// One MQTT message is one command, read like a serial line.
void onMqttMessage(int size)
{
    char line[MAX_LINE_LENGTH + 1];
    size_t length = 0;
    bool overflow = false;

    while (mqtt_client.available())
    {
        const char c = static_cast<char>(mqtt_client.read());
        if (c == '\r' || c == '\n')
            continue;
        if (length < MAX_LINE_LENGTH)
            line[length++] = c;
        else
            overflow = true;
    }
    (void)size;

    if (overflow)
    {
        sendError("line_too_long");
        return;
    }
    line[length] = '\0';
    processLine(line);
}

bool connectMqtt()
{
    if (WiFi.status() != WL_CONNECTED)
    {
        WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
        if (WiFi.status() != WL_CONNECTED)
            return false;
    }

    mqtt_client.setId(MQTT_CLIENT_ID);
    mqtt_client.setUsernamePassword(MQTT_USERNAME, MQTT_PASSWORD);
    mqtt_client.setKeepAliveInterval(MQTT_KEEP_ALIVE_MS);
    mqtt_client.setCleanSession(true);

    // The broker publishes this if the Arduino vanishes without disconnecting.
    mqtt_client.beginWill(TOPIC_ONLINE, true, 1);
    mqtt_client.print("0");
    mqtt_client.endWill();

    if (!mqtt_client.connect(MQTT_BROKER, MQTT_PORT))
    {
        char buffer[MAX_MESSAGE_LENGTH];
        snprintf(buffer, sizeof(buffer), "{\"event\":\"mqtt_connect_failed\",\"code\":%d}", mqtt_client.connectError());
        Serial.println(buffer);
        return false;
    }

    mqtt_client.onMessage(onMqttMessage);
    mqtt_client.subscribe(TOPIC_CMD, 1);
    publish(TOPIC_ONLINE, "1", true, 1);
    return true;
}

// Keeps WiFi and MQTT up. Losing them stops the motors, since commands can no
// longer arrive; a reconnect attempt blocks, so the motors stop first.
void maintainMqtt(unsigned long now)
{
    if (!MQTT_ENABLED)
        return;

    if (mqtt_client.connected())
    {
        mqtt_client.poll();
        return;
    }

    if (mqtt_was_connected)
    {
        mqtt_was_connected = false;
        if (!estopped)
            stopMotors();
        Serial.println("{\"event\":\"mqtt_disconnected\"}");
    }

    if (network_attempted && now - last_network_attempt < NETWORK_RETRY_MS)
        return;
    network_attempted = true;

    // Braked motors stay braked; anything else stops while the loop is blocked.
    if (!estopped)
        stopMotors();
    const bool connected = connectMqtt();
    last_network_attempt = millis();

    if (!connected)
        return;

    mqtt_was_connected = true;
    if (!ready_published)
    {
        ready_published = true;
        publish(TOPIC_EVENTS, "{\"event\":\"ready\"}");
    }
    emitEvent("mqtt_connected");
}
#endif

// ============================================================
// WATCHDOG
// ============================================================

void checkWatchdog(unsigned long now)
{
    // Braked already; stopMotors() would release the brakes.
    if (estopped || now - last_command_time <= COMMAND_TIMEOUT_MS)
        return;

    if (left_wheel.target_rpm != 0 || right_wheel.target_rpm != 0 || !left_motor.is_stopped() ||
        !right_motor.is_stopped())
    {
        stopMotors();
        emitEvent("watchdog_stop");
    }
}

// ============================================================
// SETUP AND LOOP
// ============================================================

void attachEncoder(QuadratureEncoder& encoder, void (*handler)())
{
    encoder.begin();
    attachInterrupt(digitalPinToInterrupt(encoder.pin_a()), handler, CHANGE);
    attachInterrupt(digitalPinToInterrupt(encoder.pin_b()), handler, CHANGE);
}

void setup()
{
    left_motor.begin();
    right_motor.begin();
    attachEncoder(left_encoder, onLeftEncoder);
    attachEncoder(right_encoder, onRightEncoder);

    Serial.begin(SERIAL_BAUD);

    last_command_time = millis();
    last_control_time = last_command_time;
    last_status_time = last_command_time;

    Serial.println("{\"event\":\"ready\"}");
}

void loop()
{
    readSerial();

#if ODYSSEUS_HAS_WIFI
    maintainMqtt(millis());
#endif

    unsigned long now = millis();

    checkWatchdog(now);

    if (now - last_control_time >= CONTROL_INTERVAL_MS)
    {
        const float dt_s = (now - last_control_time) / 1000.0f;
        last_control_time = now;
        // Both wheels are always measured, so neither skips a sample.
        const char* left_fault = controlWheel(left_wheel, dt_s, now);
        const char* right_fault = controlWheel(right_wheel, dt_s, now);

        if (left_fault != nullptr || right_fault != nullptr)
        {
            stopMotors();
            if (left_fault != nullptr)
                reportFault(left_wheel, left_fault);
            if (right_fault != nullptr)
                reportFault(right_wheel, right_fault);
        }
    }

    if (now - last_status_time >= STATUS_INTERVAL_MS)
    {
        last_status_time = now;
        sendStatus();
    }
}
