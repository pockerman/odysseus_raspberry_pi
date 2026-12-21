# Odysseus architecture

This document describes how Odysseus is built: what each board does, how the software is split up, and how the
parts talk to each other. It covers both the code as it is today and the design it is moving towards. Every section
says which of the two it describes.

- **Current** means the code in this repository, as of December 2026.
- **Target** means the intended design. Items marked *proposed* are recommendations that have not been decided yet.

The mathematics of the kinematics and the Extended Kalman Filter is in [notes.md](notes.md). Installation is in
[installation.md](installation.md).

## Contents

1. [Goals](#1-goals)
2. [Hardware](#2-hardware)
3. [Current software](#3-current-software)
4. [Target software](#4-target-software)
5. [Serial link between the boards](#5-serial-link-between-the-boards)
6. [Safety](#6-safety)
7. [How each goal is met](#7-how-each-goal-is-met)
8. [Deployment](#8-deployment)
9. [Gaps between current and target](#9-gaps-between-current-and-target)
10. [Suggested order of work](#10-suggested-order-of-work)
11. [Open decisions](#11-open-decisions)

## 1. Goals

Odysseus is an indoor, two-wheel, differential-drive robot. It should:

| # | Goal | Status |
|---|------|--------|
| G1 | Follow a line using an IR sensor | Not started |
| G2 | Detect obstacles on its path using HC-SR04 sensors and a camera | Distances are displayed only; nothing reacts to them |
| G3 | Localize itself using an IMU and wheel encoders | EKF code exists but does not run |
| G4 | Create a map of the room it is left in | Not started |
| G5 | Be controlled remotely via a web application | Manual drive, camera and distance views exist |

## 2. Hardware

### Division of responsibility

**The Arduino handles the two motors and their wheel encoders, and nothing else. Every other sensor connects to the
Raspberry Pi.**

This keeps the firmware small and its timing predictable: counting encoder pulses and driving PWM are not disturbed
by, for example, waiting up to 30 ms for an ultrasonic echo. It also puts all the sensor data used for decisions in one place.

```mermaid
flowchart LR
    subgraph pi["Raspberry Pi 5"]
        sw["Odysseus software"]
    end
    subgraph uno["Arduino Uno R4"]
        fw["Motor firmware"]
    end
    cam["Pi camera"] -->|CSI| pi
    son["HC-SR04 front and rear"] -->|GPIO| pi
    ir["IR line sensor"] -->|GPIO| pi
    imu["IMU"] -->|I2C| pi
    pi <-->|USB serial| uno
    uno -->|PWM and direction| bridge["L298N H-bridge"]
    bridge --> motors["2 DC motors"]
    motors --- enc["Wheel encoders"]
    enc -->|pulses| uno
```

The diagram shows the target wiring. In the current code, the HC-SR04 sensors are still read by the Arduino, and
there is no code for the encoders, the IR sensor or the IMU.

### Electrical constraints

- **The Pi's GPIO pins accept 3.3 V only.** A standard HC-SR04 powered from 5 V returns a 5 V echo signal, so each echo
  line needs a voltage divider or level shifter. The same applies to any other sensor with 5 V outputs.
- **The Pi has no analogue inputs.** Use an IR sensor with digital outputs, or put an ADC between the sensor and the Pi.
- **`RPi.GPIO` does not work on the Pi 5**, because GPIO is handled by the new RP1 chip. Use `gpiozero` with the `lgpio` backend.
- **Encoder inputs need interrupt-capable pins** on the Uno R4. `main.ino` currently uses pin 3, one of the usual
  interrupt pins, for the right motor's enable signal. The pin plan has to be revisited when the encoders are added.

## 3. Current software

One process runs on the Pi: a FastAPI application served by uvicorn. It opens the serial port to the Arduino and the
camera directly.

```mermaid
flowchart LR
    browser["Browser"] -->|HTTP| web
    subgraph pi["Raspberry Pi 5"]
        web["FastAPI application"] --> comm["ArduinoSerialComm"]
        web --> camera["Picamera2 or mock"]
    end
    comm <-->|USB serial, 115200 baud| uno["Arduino sketch"]
    uno --> motors["Motors"]
    uno --> sonar["HC-SR04 front and rear"]
```

### Modules in `src/odysseus_raspberry_pi`

| Module | Purpose | State |
|--------|---------|-------|
| `server/` | Web application: pages, camera stream, drive, distance and power-off endpoints | In use |
| `comm/` | `ArduinoSerialComm`, a wrapper around `pyserial` | In use |
| `control/motor_cmd.py` | `MotorCMD`, the motor command and its text format | In use |
| `control/pid.py` | PID controller | Not used by anything |
| `services/sensors/` | Parses distances out of the Arduino's `STATUS` line | In use; to be replaced when the sensors move to the Pi |
| `utils/` | Extended Kalman Filter, motion and observation models, GPIO mock | Not used by the server |
| `main.py` | Entry point of the earlier multi-process design | Broken: imports `processes.master_process`, which no longer exists |

### HTTP endpoints

| Endpoint | Purpose |
|----------|---------|
| `GET /` | Home page |
| `GET /odysseus/manual-drive` | Joystick page with camera and distance chart |
| `POST /odysseus/manual-drive/drive` | Set `left_speed` and `right_speed`, each from -100 to 100 |
| `GET /odysseus/sensors/distance` | Front and rear distances in cm |
| `GET /odysseus/camera` | Live camera as an MJPEG stream |
| `GET /odysseus/camera/view` | Page showing the camera stream |
| `GET /odysseus/camera/open` | Redirects to the camera page |
| `GET /odysseus/camera/square-path` | Generated square path stream; needs no camera |
| `POST /odysseus/power-off` | Stops the motors. The actual shutdown command is commented out |

### Arduino sketches

There are two sketches, and neither can be used as it stands:

- **`arduino/main.ino`** has the better design: a command watchdog, periodic status and validated commands. It does not
  compile, because it calls `distanceCm()` and `isStopped()` while the classes define `distance_cm()` and `is_stopped()`.
  Its command format also differs from the one the Pi sends.
- **`arduino/odisseus_motors/odisseus_motors.ino`** understands what the Pi sends, but assigns the same three pins to both
  motors and has no watchdog.

### Design in `notes.md`

The "Software Architecture & Design" section of [notes.md](notes.md) describes an earlier design with a
`MasterProcess` and one process per device. That code was removed. This document replaces that section.

## 4. Target software

### Services (proposed)

The Pi software is split into a few services, each a separate process managed by systemd. They exchange messages
through the Mosquitto MQTT broker, for which a deployment script already exists. A separate process per service means
that a slow camera frame cannot delay the motors, and that a service that crashes can be restarted on its own.

```mermaid
flowchart TB
    browser["Browser"] <-->|HTTP| web["Web service"]
    web <--> bus(("MQTT broker"))
    sensors["Sensor service"] --> bus
    vision["Vision service"] --> bus
    bus <--> nav["Navigation service"]
    bus <--> behave["Behaviour service"]
    bus <--> motion["Motion service"]
    vision -->|video| web
    motion <-->|USB serial| uno["Arduino Uno R4"]
```

| Service | Owns | Responsibility |
|---------|------|----------------|
| Motion | Serial port | The only sender of motor commands. Chooses which command source is active, enforces obstacle stops, publishes encoder data |
| Sensor | GPIO and I2C | Reads the HC-SR04, IR and IMU, and publishes timestamped readings |
| Vision | Camera | Captures frames once, detects obstacles, serves the video stream |
| Navigation | Pose and map | Estimates the pose with the EKF and builds the map |
| Behaviour | Operating mode | Runs line following and exploration, and requests motion |
| Web | HTTP | Serves pages and turns user input into messages |

Two rules keep this manageable:

1. **Each hardware device has exactly one owner.** No other service opens the serial port, the camera or a GPIO pin.
2. **Video does not go through MQTT.** The broker carries small messages; frames go directly from the vision service to the web service.

### Messages (proposed)

Payloads are JSON. Each contains a timestamp `t`, taken from the Pi's monotonic clock, so that consumers can ignore stale data.

| Topic | Publisher | Content | Rate |
|-------|-----------|---------|------|
| `odysseus/cmd/manual` | Web | Left and right speed, -100 to 100 | 10 Hz while driving |
| `odysseus/cmd/auto` | Behaviour | Left and right speed, -100 to 100 | 20 Hz while active |
| `odysseus/cmd/stop` | Any | Stop immediately | On event |
| `odysseus/mode/set` | Web, Behaviour | `idle`, `manual`, `line` or `explore` | On event |
| `odysseus/mode` | Motion | Active mode, retained | On change |
| `odysseus/wheels` | Motion | Encoder ticks, left and right | 20 Hz |
| `odysseus/sensors/distance` | Sensor | Front and rear distance in cm; `null` if there is no echo | 10 Hz |
| `odysseus/sensors/line` | Sensor | State of each IR element | 50 Hz |
| `odysseus/sensors/imu` | Sensor | Angular velocity and acceleration | 50 Hz |
| `odysseus/vision/obstacle` | Vision | Whether an obstacle is seen, and its bearing | 5 to 10 Hz |
| `odysseus/pose` | Navigation | x, y, heading and covariance | 20 Hz |
| `odysseus/map` | Navigation | Occupancy grid, retained | 1 Hz or slower |

The rates are starting points to be tuned on the robot. Commands must never be published as retained messages, since a
restarted service would then act on an old command.

### Operating modes

Only one source may drive the robot at a time. The motion service holds the mode and ignores commands from any other source.

```mermaid
stateDiagram-v2
    [*] --> Idle
    Idle --> Manual: user drives
    Idle --> Line: start line following
    Idle --> Explore: start mapping
    Line --> Manual: user takes over
    Explore --> Manual: user takes over
    Manual --> Idle: stop
    Line --> Idle: stop or line lost
    Explore --> Idle: stop or map complete
```

A stop request returns the robot to `Idle` from every mode. The user can always take over from an autonomous mode; the
reverse requires going through `Idle`.

## 5. Serial link between the boards

The link is USB serial at 115200 baud, with one ASCII message per line.

### Current

The two sides do not agree on a protocol:

| | Pi (`MotorCMD`, `distance_sensor.py`) | `odisseus_motors.ino` | `main.ino` |
|---|---|---|---|
| Set speeds | `set 80,60` | `set 80,60` | `SET 80 60` |
| Stop | `stop 0,0` | `stop 0,0` | `STOP` |
| Request status | `status` | `status` | Not supported; sent every 200 ms |
| Status values | 4: two PWM, two distances | 4: two PWM, two distances | 6: two PWM, two RPM placeholders, two distances |

There are three further problems on the Pi side:

- **Replies pile up.** `odisseus_motors.ino` answers every command with a `STATUS` line, but `drive` never reads it. The next distance
  request then reads the oldest waiting line, so the distances shown can be out of date.
- **There is no locking.** FastAPI runs the drive and distance endpoints in different threads that share one serial port,
  so replies can be mixed up.
- **Speed units differ.** The web application sends -100 to 100, and the sketches treat the value as a PWM duty from
  -255 to 255. Full joystick deflection therefore gives only about 39% duty.

### Target (proposed)

The protocol below is based on `main.ino`, without the distances and with encoder ticks added.

| Direction | Message | Meaning |
|-----------|---------|---------|
| Pi to Arduino | `SET <left> <right>` | Signed PWM duty for each motor, -255 to 255 |
| Pi to Arduino | `STOP` | Stop both motors |
| Arduino to Pi | `READY` | Sent once after a reset |
| Arduino to Pi | `STATUS <ms> <left_pwm> <right_pwm> <left_ticks> <right_ticks>` | Sent every 50 ms |
| Arduino to Pi | `WATCHDOG STOP` | Motors stopped because no command arrived |
| Arduino to Pi | `ERROR <reason>` | The message was not understood |

- Ticks are cumulative signed counts, so a lost line does not lose distance. `<ms>` is the Arduino's `millis()`, which gives
  exact intervals for computing speed. After `READY`, the Pi resets its reference for both.
- One thread in the motion service reads the port continuously and keeps the latest status. Another sends commands.
- The motion service converts -100 to 100 into PWM duty. This is the only place where that conversion happens.
- On the Pi, use the stable path under `/dev/serial/by-id/`. The code is currently fixed to `/dev/ttyUSB0`, whereas an Uno R4
  normally appears as `/dev/ttyACM0`.

## 6. Safety

Stopping must not depend on Wi-Fi, the browser or any single process. There are three layers:

| Layer | Where | Trigger | Current state |
|-------|-------|---------|---------------|
| Command watchdog | Arduino | No valid command for a set time, 1000 ms in `main.ino` | Only in the sketch that does not compile |
| Command expiry | Motion service | Active source silent for about 300 ms | Missing |
| Obstacle stop | Motion service | Obstacle too close in the direction of travel, or distance data stale | Missing |

- **The watchdog needs repeated commands.** The joystick page sends a command only when the stick moves. It must resend
  while the stick is held, or the watchdog will stop the robot mid-drive.
- **The obstacle stop applies in every mode**, manual included, and only blocks motion towards the obstacle, so the robot can back away.
- **The stopping distance must be measured.** `config.json` has a value of 15 cm, but no code uses it.
- **The web application has no login.** It listens on all interfaces, so anyone on the network can drive the robot. Use it only
  on a trusted network until authentication is added.
- **Broker credentials are in the repository.** `static/js/.env.js` is listed in `.gitignore` but is still tracked, so its password is
  in the git history. Change the password and untrack the file. In the target design the browser talks only to the web
  service, so it needs no broker credentials.

## 7. How each goal is met

This section describes the target.

### G1: Line following

The sensor service publishes the state of the IR elements. The behaviour service converts it to an offset from the line and
feeds it to a PID controller, which sets the difference between the wheel speeds around a constant base speed. If the
line is lost for longer than a short timeout, the robot stops. A single IR element can only follow the edge of a line;
three or more give a usable offset.

`control/pid.py` needs correcting first. It stores the accumulated error and the previous error in the same variable, so
the derivative term is wrong, and the integral ignores the time step.

### G2: Obstacle detection

The HC-SR04 sensors give the distance and are the basis for the obstacle stop. The two sensors are triggered one after
the other to avoid crosstalk. The camera adds what sonar misses, such as thin or soft objects and things outside the
beam. Camera detections slow the robot down or change its path, and do not replace the sonar stop.

### G3: Localization

The state is the pose $(x, y, \theta)$. Encoder ticks provide the motion prediction, and the IMU's angular velocity
corrects the heading, which is where wheel slip hurts most. Both drift over time, because neither measures absolute
position. Correcting the drift needs an outside reference, such as matching sonar readings against the map or using the
camera to recognize markers.

The EKF code is a starting point only:

- `ExtendedKalmanFilter` calls methods and arguments that `MotionModel` and `ObservationModel` do not have.
- `MotionModel` uses undefined variables whenever the robot is turning.
- Some matrix products use `*`, which is element-wise for NumPy arrays.
- The equations need checking against the usual unicycle model. With $\theta$ counterclockwise, angular velocity is
  $\omega = (v_r - v_l)/b$, where $b$ is the distance between the wheels, and the turning radius is $v/\omega$. The notes have the
  opposite sign and use $v/2\omega$.

### G4: Room mapping

The navigation service keeps an occupancy grid, for example with 5 cm cells, and updates it from each sonar reading
at the estimated pose. The behaviour service explores by driving towards unknown areas.

This is the goal with the most risk. An HC-SR04 has a wide beam and misses surfaces hit at an angle, and only two of them
are fitted, so the robot has to turn to scan. Expect a rough outline of the room. If that is not good enough, a small 2D
lidar connected to the Pi would be the most effective upgrade.

### G5: Web control

The existing FastAPI application stays, along with its pages. Its endpoints publish and subscribe to messages rather than
opening the serial port and camera. New pages are needed to select the mode and to show the pose and the map. A WebSocket would suit joystick commands better than one HTTP
request per movement.

## 8. Deployment

**Current.** Deployment uses [pyinfra](https://pyinfra.com/) over SSH from a development machine.

| Script | Purpose | State |
|--------|---------|-------|
| `deploy/deploy_web_server.py` | Installs packages, syncs the code, creates the `odysseus-web` systemd service and checks it responds | Main route |
| `deploy/sync_code.py`, `raspberry_pi_sync.sh` | Syncs code and Python dependencies only | Usable once the host and user are set |
| `deploy/deploy_mqtt.py` | Installs and configures Mosquitto on ports 1883 and 9001 | Broken: `mqtt_username` is not defined |
| `deploy/update_odysseus.py` | Older sync script | Broken: syntax error |
| `deploy/deploy_all.py` | Runs the other scripts | Broken, because it includes the two above |

```bash
ODYSSEUS_PI_HOST=odysseus.local ODYSSEUS_PI_USER=pi \
    uv run pyinfra inventory.py deploy/deploy_web_server.py
```

The Arduino sketch is uploaded by hand.

**Target.** Each service in section 4 gets its own systemd unit, all created from one template. Units start after Mosquitto and
restart on failure. Settings such as pins, thresholds and ports are read from `config.json`; today the server ignores that file
and has its own constants.

**Development without the robot.** The camera falls back to a mock when `picamera2` is not installed, and the drive and distance
endpoints report `arduino not connected`. New hardware code should offer a mock in the same way, so that every service can run on a laptop.

## 9. Gaps between current and target

| Area | Current | Target |
|------|---------|--------|
| HC-SR04 | Read by the Arduino | Read by the Pi |
| Encoders | No code | Counted by the Arduino, sent in `STATUS` |
| IR sensor and IMU | No code | Read by the Pi |
| Arduino sketch | Two, neither usable | One, with the watchdog |
| Serial protocol | Differs between the two sides | One protocol, with tests on the Pi side |
| Camera | Every viewer opens the camera, so a second viewer is likely to fail | One capture shared by all viewers |
| Processes | One | One per service |
| MQTT | Broker configuration and an unused browser client | Message bus between services |
| Configuration | Constants in code | `config.json` |
| Tests | One manual I2C scan | Automated tests for the protocol, PID, EKF and mode logic |
| Old code | `main.py`, `gpio_mock.py`, unused templates; the `odysseus-raspberry-pi` command points to a missing function | Removed or replaced |

## 10. Suggested order of work

1. **Drive safely.** Merge the sketches into one that compiles, agree the serial protocol, add the watchdog and make the joystick resend commands.
2. **Move the HC-SR04 sensors to the Pi** and add the obstacle stop. This removes sonar code from the Arduino.
3. **Add the encoders** and publish wheel ticks. Use them to calibrate the wheels.
4. **Split into services** over MQTT, starting with motion and sensors.
5. **Follow a line** (G1). It needs only the IR sensor, the PID and the obstacle stop.
6. **Localize** (G3): add the IMU, then correct and test the EKF.
7. **Map the room** (G4), which depends on a reliable pose.

Camera obstacle detection (G2) can be added at any time after step 4.

## 11. Open decisions

| Decision | Recommendation |
|----------|----------------|
| Several services over MQTT, or one process with threads | Services over MQTT, introduced at step 4 |
| Speed control loop on the Arduino or on the Pi | Start with PWM duty from the Pi. If the wheels do not hold speed well, close the loop on the Arduino, which already has the motors and encoders |
| Type of IR sensor | A digital array of at least three elements that works at 3.3 V, which avoids an ADC |
| IMU model | Any I2C part with a gyroscope and a maintained Python driver |
| Correcting localization drift | Start without correction, measure the drift, then consider camera markers |
| Mapping sensor | Try the HC-SR04 first; add a 2D lidar if the map is too coarse |
| Power supply for the Pi, Arduino and motors | Not documented in the repository; needs to be written down here |
