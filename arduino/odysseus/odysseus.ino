// Odysseus motor firmware for the Arduino Uno R4.
//
// Drives the two DC motors through the L298N H-bridge on commands from the
// Raspberry Pi, and stops them if the Pi goes quiet.
//
// Serial protocol: 115200 baud, one ASCII message per line ('\n', '\r' ignored).
//
//   Pi -> Arduino
//     SET <left> <right>   signed PWM duty per motor, -255..255 (0 stops that motor)
//     STOP                 stop both motors
//
//   Arduino -> Pi
//     READY                                          once, after a reset
//     STATUS <ms> <left> <right> <front_cm> <rear_cm>  every STATUS_INTERVAL_MS
//     WATCHDOG STOP                                  motors stopped: no command for COMMAND_TIMEOUT_MS
//     ERROR <reason> [<detail>]                      the last line was rejected
//
// <ms> is millis(). <left> and <right> are the signed duties being applied.
// A distance of -1.0 means no echo was received.
//
// The HC-SR04 sensors are still read here for now; they move to the Pi in a
// later step, after which STATUS will carry wheel encoder ticks instead.

#include "motor.h"
#include "hc_sr04_sensor.h"

#include <stdio.h>
#include <string.h>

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

// Front ultrasonic
constexpr uint8_t FRONT_TRIG = 11;
constexpr uint8_t FRONT_ECHO = 12;

// Rear ultrasonic
constexpr uint8_t REAR_TRIG = 13;
constexpr uint8_t REAR_ECHO = A0;

// ============================================================
// SETTINGS
// ============================================================

constexpr unsigned long SERIAL_BAUD = 115200;

// Stop both motors if no valid command arrives within this time.
// The Pi must therefore repeat commands while driving.
constexpr unsigned long COMMAND_TIMEOUT_MS = 1000;

// How often STATUS is sent.
constexpr unsigned long STATUS_INTERVAL_MS = 200;

// Pause between the two ultrasonic readings, against crosstalk.
constexpr unsigned long SONAR_GAP_MS = 5;

constexpr int MAX_DUTY = 255;

// Longest accepted line, without the terminator. "SET -255 -255" is 13.
constexpr size_t MAX_LINE_LENGTH = 31;

// ============================================================
// DEVICES AND STATE
// ============================================================

Motor left_motor("left", LEFT_IN1, LEFT_IN2, LEFT_EN);
Motor right_motor("right", RIGHT_IN1, RIGHT_IN2, RIGHT_EN);

HCSR04_UltrasonicSensor front_sensor(FRONT_TRIG, FRONT_ECHO);
HCSR04_UltrasonicSensor rear_sensor(REAR_TRIG, REAR_ECHO);

int left_command = 0;
int right_command = 0;

unsigned long last_command_time = 0;
unsigned long last_status_time = 0;

// ============================================================
// MOTOR CONTROL
// ============================================================

// Positive is forward, negative is backward, zero stops the motor.
void setMotor(Motor& motor, int duty)
{
    if (duty > 0)
        motor.forward(static_cast<uint8_t>(duty));
    else if (duty < 0)
        motor.backward(static_cast<uint8_t>(-duty));
    else
        motor.stop();
}

void setMotors(int left, int right)
{
    left_command = left;
    right_command = right;

    setMotor(left_motor, left);
    setMotor(right_motor, right);
}

void stopMotors()
{
    setMotors(0, 0);
}

// ============================================================
// COMMANDS
// ============================================================

void processLine(const char* line)
{
    if (line[0] == '\0')
        return;

    if (strcmp(line, "STOP") == 0)
    {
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
        if (left < -MAX_DUTY || left > MAX_DUTY || right < -MAX_DUTY || right > MAX_DUTY)
        {
            Serial.print("ERROR OUT_OF_RANGE ");
            Serial.println(line);
            return;
        }

        setMotors(left, right);
        last_command_time = millis();
        return;
    }

    Serial.print("ERROR UNKNOWN_COMMAND ");
    Serial.println(line);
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
                Serial.println("ERROR LINE_TOO_LONG");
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

void sendStatus(unsigned long now)
{
    // Each reading can block for up to 30 ms when there is no echo.
    float front_distance = front_sensor.distance_cm();
    delay(SONAR_GAP_MS);
    float rear_distance = rear_sensor.distance_cm();

    Serial.print("STATUS ");
    Serial.print(now);
    Serial.print(' ');
    Serial.print(left_command);
    Serial.print(' ');
    Serial.print(right_command);
    Serial.print(' ');
    Serial.print(front_distance, 1);
    Serial.print(' ');
    Serial.println(rear_distance, 1);
}

// ============================================================
// WATCHDOG
// ============================================================

void checkWatchdog(unsigned long now)
{
    if (now - last_command_time <= COMMAND_TIMEOUT_MS)
        return;

    if (!left_motor.is_stopped() || !right_motor.is_stopped())
    {
        stopMotors();
        Serial.println("WATCHDOG STOP");
    }
}

// ============================================================
// SETUP AND LOOP
// ============================================================

void setup()
{
    left_motor.begin();
    right_motor.begin();
    front_sensor.begin();
    rear_sensor.begin();

    Serial.begin(SERIAL_BAUD);

    last_command_time = millis();
    last_status_time = last_command_time;

    Serial.println("READY");
}

void loop()
{
    readSerial();

    unsigned long now = millis();

    checkWatchdog(now);

    if (now - last_status_time >= STATUS_INTERVAL_MS)
    {
        last_status_time = now;
        sendStatus(now);
    }
}
