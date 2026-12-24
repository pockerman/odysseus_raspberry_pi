# Odysseus Robot

This set of notes describes the design of Odysseus.

## Hardware

- Arduino board
- Raspberry Pi
- L298 H-bridge
- BNO055 IMU (WCMCU-055 board) on the Pi's I2C bus


## Motor control

The two DC brushed motors are driven by an Arduino Uno R4 through an L298 H-bridge. Each motor has a quadrature
encoder, and the Arduino holds each wheel at a target speed with its own PID controller. The Arduino handles only
the motors and their encoders; every other sensor connects to the Raspberry Pi.

The firmware is the sketch in `arduino/odysseus/`. Open that folder in the Arduino IDE, or build it with

```bash
arduino-cli compile -b arduino:renesas_uno:minima arduino/odysseus   # or arduino:renesas_uno:unor4wifi
```

### Wiring

| Signal | Pin |
|--------|-----|
| Left motor IN1, IN2, EN (PWM) | 6, 7, 5 |
| Right motor IN1, IN2, EN (PWM) | 9, 10, 3 |
| Left encoder A, B | 2, 12 |
| Right encoder A, B | 8, A3 |

Every encoder pin needs its own external interrupt; on the Uno R4 these four use IRQ0, IRQ3, IRQ9 and IRQ2.
Pin 13 is avoided because it drives the on-board LED. The encoder inputs have the internal pull-ups enabled.

### Before the first run

These values in `odysseus.ino` are placeholders and must be set for the actual motors:

- `ENCODER_LINES_PER_MOTOR_REV` and `GEAR_RATIO`. Their product, times 4, is the encoder counts per wheel turn.
  To check it, turn a wheel exactly once by hand and read the count on the manual drive page.
- `LEFT_ENC_REVERSED` and `RIGHT_ENC_REVERSED`. Drive forward at low speed: each count should increase. If one
  decreases, flip its flag. If a wheel itself turns backwards, swap that motor's IN1 and IN2.
- `MAX_RPM`. It must stay below what the wheels reach at full duty on the floor, and match `MAX_RPM` in
  `control/motor_cmd.py`.
- The gains in `GAINS`. The feedforward `kf` assumes full duty gives about twice `MAX_RPM`.

### Speed control

Every 20 ms the Arduino measures each wheel's speed from the change in its encoder count, smooths it, and sets
the duty from a feedforward term plus a PID correction (`speed_controller.h`). A target of 0 stops the motor
outright. The integral is not allowed to wind up while the output is saturated.

Two faults stop both motors and are reported to the Pi:

- `wrong_direction`: a wheel turns against its target for 300 ms. An encoder or a motor is wired reversed, which
  would otherwise make the controller run the motor at full duty.
- `no_speed`: a wheel stays below 5 RPM at more than 90% duty for 1 s. The wheel is stalled, or its encoder gives no signal.

After a fault the Pi refuses motion commands until the joystick is released.

### Links: MQTT and USB serial

The Pi and the Arduino use the same messages over two links, and the Arduino accepts commands from both and sends
every message on both:

- **MQTT** (the default; Uno R4 WiFi only). The Arduino joins the WiFi and connects to the Mosquitto broker on the Pi
  (port 1883, password login; see `deploy/deploy_mqtt.py`). Fill in the WiFi and broker settings under
  `NETWORK SETTINGS` in `odysseus.ino` before uploading, and revert them before committing.

  | Topic | Direction | Payload |
  |-------|-----------|---------|
  | `odysseus/motors/cmd` | Pi to Arduino | One text command per message, without a newline |
  | `odysseus/motors/status` | Arduino to Pi | The status JSON, every 50 ms |
  | `odysseus/motors/events` | Arduino to Pi | Event, error and fault JSON |
  | `odysseus/motors/online` | Arduino to Pi | Retained `1` while the Arduino is connected; the broker sets `0` (the Arduino's will) when it drops |

  `ESTOP`, `RESUME` and `STOP` are published with QoS 1, `SET` with QoS 0, since the page repeats it every 250 ms.
  The Arduino also sends `{"event":"mqtt_connected"}` on every connection, and `{"event":"ready"}` on the first one
  after a reset.
- **USB serial,** 115200 baud, one message per line. Set `ODYSSEUS_ARDUINO_LINK=serial` on the Pi to use it; on the
  Arduino it always works, so it also serves for debugging from a laptop.

The server's settings are environment variables: `ODYSSEUS_ARDUINO_LINK` (`mqtt` or `serial`), `ODYSSEUS_MQTT_HOST`
(`localhost`), `ODYSSEUS_MQTT_PORT` (`1883`), `ODYSSEUS_MQTT_USERNAME`, `ODYSSEUS_MQTT_PASSWORD` and
`ODYSSEUS_ARDUINO_PORT`. `deploy/deploy_web_server.py` writes them to `/etc/odysseus/odysseus-web.env`, readable only
by root, taking the broker login from `ODYSSEUS_MQTT_USERNAME`/`ODYSSEUS_MQTT_PASSWORD` or else from `.env.js`.

- **Losing the link.** When the Arduino loses WiFi or the broker it stops both motors (an emergency stop stays
  braked) and tries to reconnect every 10 s. Each attempt blocks the Arduino for a few seconds, and it stops the
  motors first, so driving over USB serial while the WiFi is unavailable is interrupted every 10 s: set
  `MQTT_ENABLED` to `false` to drive over serial only.
- **Noticing it on the Pi.** The page shows "no data" within 1 s of the status messages stopping. The broker marks
  the Arduino offline as soon as its connection closes, but for an Arduino that hangs or loses power the broker
  takes about 3 to 10 s.
- **One Arduino per broker.** The Arduino connects as `odysseus-arduino`. A second client with that id makes the
  broker drop the first, and the two keep knocking each other off.

### Protocol

The Pi sends text commands; the Arduino sends JSON objects.

| Direction | Message | Meaning |
|-----------|---------|---------|
| Pi to Arduino | `SET <left> <right>` | Target wheel speeds, integer RPM, -`MAX_RPM` to `MAX_RPM`; positive is forward |
| Pi to Arduino | `STOP` | Stop both motors; they coast to a halt |
| Pi to Arduino | `ESTOP` | Emergency stop: brake both motors and refuse `SET` until `RESUME` |
| Pi to Arduino | `RESUME` | Release the emergency stop; the motors stay still until the next `SET` |
| Arduino to Pi | `{"motors":{"left":<rpm>,"right":<rpm>},"encoders":{"left":<count>,"right":<count>}}` | Every 50 ms: measured wheel speeds and cumulative signed encoder counts |
| Arduino to Pi | `{"event":"ready"}` | Once after a reset; the counts restart at 0 |
| Arduino to Pi | `{"event":"watchdog_stop"}` | Motors stopped because no command arrived for 1 s |
| Arduino to Pi | `{"event":"estop"}`, `{"event":"resumed"}` | The emergency stop was engaged or released |
| Arduino to Pi | `{"fault":"<reason>","wheel":"left"\|"right"}` | Motors stopped; see above |
| Arduino to Pi | `{"error":"<reason>"}` | The last line was rejected: `unknown_command`, `out_of_range`, `line_too_long`, or `estopped` (a `SET` during an emergency stop) |

For example:

```
{"motors":{"left":59.8,"right":60.4},"encoders":{"left":15872,"right":15790}}
```

- **Emergency stop.** The STOP button at the top of the manual drive page, or the space bar, calls
  `POST /odysseus/manual-drive/estop`. The Pi sends `ESTOP`, which brakes both motors by shorting them through the
  L298N (both inputs HIGH, enable full on) instead of letting them coast. The stop is latched twice:
  - **On the Arduino,** which refuses `SET` and keeps braking through `STOP` and the watchdog.
  - **On the Pi,** which refuses drive commands even while the Arduino is disconnected, and sends `ESTOP` again if
    the Arduino was reset in the meantime.

  Only the RESUME button (`POST /odysseus/manual-drive/resume`) releases it; the space bar never does.
- **Watchdog.** The Arduino stops both motors if no valid `SET` or `STOP` arrives for 1 s, so the Pi has to keep
  sending while the robot moves. The manual drive page resends the held joystick position every 250 ms.
- **Speeds.** The joystick works in percent, -100 to 100. `percent_to_rpm` in `control/motor_cmd.py` converts it to
  RPM; `MotorCMD` holds the targets and produces the line above.
- **Reading.** `ArduinoLink` (in `comm/arduino_link.py`) keeps the latest status and any fault from the messages
  that `ArduinoMqttComm` or `ArduinoSerialComm` receives on a background thread.
  `GET /odysseus/manual-drive/status` returns the targets, measured speeds, encoder counts and fault, and the manual
  drive page shows them in a table and a speed chart.
- **Serial port.** An Uno R4 appears as `/dev/ttyACM0`, the default. Set `ODYSSEUS_ARDUINO_PORT` to use another path, such as
  the stable one under `/dev/serial/by-id/`.

## Camera

The web server streams the Pi camera as MJPEG at `GET /odysseus/camera`, shown on the manual drive and camera pages.

- **Capture.** One `rpicam-vid` process (`libcamera-vid` on older Raspberry Pi OS) captures 640x480 MJPEG at
  15 fps and writes it to its stdout; `server/camera/pi_camera_stream.py` splits it into frames and keeps the
  latest. picamera2 is not used: its `libcamera` bindings come only with the system Python, not the server's
  virtualenv.
- **Viewers.** Any number of browsers share that one process. The camera starts with the first viewer and stops
  5 s after the last one leaves.
- **No video.** Where no camera tool is installed, or the camera fails, the stream shows a grey "Camera
  unavailable" frame, and a crashed `rpicam-vid` is restarted after 2 s; its last output is in the service log
  (`journalctl -u odysseus-web`).
- **Settings,** in `server/camera/config.py`: `SCREEN_SIZE`, `CAMERA_FRAMERATE`, `JPEG_QUALITY` and
  `CAMERA_ROTATION` (0 or 180 cost nothing; 90 and 270 re-encode every frame).
- **Checking the camera** on the Pi: `rpicam-hello --list-cameras` should list it. Only one program can use the
  camera at a time, so stop `odysseus-web` first, or leave the page closed for 5 s.

## Front distance sensor

An HC-SR04 ultrasonic sensor at the front, read by the Raspberry Pi through `gpiozero` with the `lgpio` backend
(`RPi.GPIO` does not work on the Pi 5).

| HC-SR04 | Raspberry Pi |
|---------|--------------|
| VCC | 5 V (physical pin 2 or 4) |
| GND | GND (e.g. physical pin 39) |
| TRIG | GPIO20 (physical pin 38) |
| ECHO | GPIO21 (physical pin 40), **through a voltage divider** |

ECHO outputs 5 V and the Pi's GPIO takes at most 3.3 V. Use a divider: 1 kΩ from ECHO to GPIO21, and 2 kΩ from
GPIO21 to GND, which gives about 3.3 V.

- **Reading.** `sensors/hcsr04.py` pings continuously and averages the last 3 readings, up to 200 cm; anything
  farther reads 200. If no echo returns for 0.5 s (a loose wire, a dead sensor) the distance is unknown rather than
  the last good value.
- **Blocking.** `server/obstacle.py` checks the distance every 50 ms. Closer than 20 cm it stops the motors if the
  robot is commanded forward, and the drive endpoint refuses forward commands with `{"status":"obstacle",...}`.
  Forward means `left + right > 0`; reversing and turning on the spot still work, so the robot can get clear.
- **No sensor.** While the sensor is unavailable nothing is blocked, the page shows "sensor unavailable", and the
  server retries opening the GPIO every 10 s.
- **Page.** The manual drive page shows the front distance, in red when it is too close, with a banner while
  forward motion is blocked. `GET /odysseus/sensors/distance` returns `front_cm`, `obstacle` and `stop_cm`.
- **Settings.** `ODYSSEUS_FRONT_TRIG_GPIO` (20), `ODYSSEUS_FRONT_ECHO_GPIO` (21) and `ODYSSEUS_OBSTACLE_STOP_CM` (20).

## IMU

A Bosch BNO055 on a WCMCU-055 board (a low-cost clone of branded BNO055 breakouts), on the Pi's I2C bus 1. The
BNO055 fuses its accelerometer, gyroscope and magnetometer on the chip, so the Pi reads finished angles.

![Wiring the WCMCU-055 IMU to the Raspberry Pi 5](imgs/imu_wiring.png)

| WCMCU-055 | Raspberry Pi |
|-----------|--------------|
| VCC | 3.3 V (physical pin 1 or 17) |
| GND | GND (e.g. physical pin 9) |
| ATX (SDA) | GPIO2 / SDA1 (physical pin 3) |
| LRX (SCL) | GPIO3 / SCL1 (physical pin 5) |

Leave I2C, INT, RES and BOOT unconnected. Power it from 3.3 V so nothing on the bus goes above the Pi's 3.3 V. Both
**S0 and S1 pads must be bridged to ground**, which selects I2C. The address is 0x28 or 0x29 (the I2C pad); the
server tries both. Mount the board flat, Z up (the printed axes), firmly on the chassis.

- **Check.** After a deploy, `i2cdetect -y 1` on the Pi should show `28` or `29`. The deploy turns I2C on with
  `raspi-config`.
- **Reading.** `sensors/bno055.py` talks to the registers with `smbus2`. `server/imu.py` reads heading, roll,
  pitch, turn rates, acceleration without gravity and the calibration every 20 ms on its own thread.
  `GET /odysseus/sensors/imu` returns the latest reading.
- **Modes.** `ODYSSEUS_IMU_MODE=imu` (the default) uses the accelerometer and gyroscope: the heading is relative to
  where the IMU started, and the motors' magnetic fields cannot disturb it. `ndof` adds the magnetometer for a
  heading from magnetic north, but needs the magnetometer calibrated on the robot (a figure eight) and can jump near
  the motors.
- **Calibration.** The page shows each part from 0 to 3. In IMU mode, leave the robot still for a few seconds after
  start-up so the gyroscope calibrates.
- **Bus errors.** The BNO055 holds the I2C clock low while it works (clock stretching), which the I2C hardware of the
  Pi 1 to 4 handles badly. Whether the Pi 5's RP1 handles it is not verified. Failed reads are counted and shown on
  the page; after 25 in a row the server reopens the IMU. If errors are frequent, slow the bus with
  `dtparam=i2c_arm_baudrate=10000` in `/boot/firmware/config.txt`, or use a software I2C bus
  (`dtoverlay=i2c-gpio,...` and `ODYSSEUS_IMU_BUS`).
- **No IMU.** The server retries every 10 s, and the pose falls back to the encoders for turns.
- **Settings.** `ODYSSEUS_IMU_BUS` (1), `ODYSSEUS_IMU_ADDRESS` (both tried), `ODYSSEUS_IMU_MODE` (imu) and
  `ODYSSEUS_IMU_CRYSTAL` (0; set 1 once the board's 32.768 kHz crystal is soldered on).

## Pose (odometry)

`navigation/odometry.py` estimates the pose by dead reckoning, and `server/pose.py` updates it every 50 ms from the
Arduino's encoder counts and the IMU's heading.

- **Frame.** The origin is where the robot stood at the last reset (server start or *Reset position* on the page):
  x points the way it was facing, y to its left, and the heading is counter-clockwise positive.
- **Distance** is the mean of the two wheels' distances: counts × π × diameter / counts per turn.
- **Turns** come from the change in the IMU's heading, which wheel slip does not disturb. Without a fresh IMU
  reading they come from the wheels: (right − left distance) / wheel base.
- **Counter resets.** A jump of more than one wheel turn between two updates is an Arduino restart, not motion; the
  pose stays put and counting resumes.
- **Drift.** Both sources drift, since nothing measures the absolute position. The EKF in `utils/` is meant to correct
  that later (doc/architecture.md, G3); it is not used yet.
- **Page.** The manual drive page shows x, y, heading and distance travelled, and draws the path seen from above,
  start direction up. `GET /odysseus/pose` returns the pose; `POST /odysseus/pose/reset` makes the current position
  the origin.
- **Settings, to measure on the robot.** The defaults are placeholders:
  - `ODYSSEUS_WHEEL_DIAMETER_M` (0.065)
  - `ODYSSEUS_WHEEL_BASE_M` (0.15), between the wheels' contact points
  - `ODYSSEUS_ENCODER_COUNTS_PER_REV` (1320); must equal `COUNTS_PER_WHEEL_REV` in `odysseus.ino`
  - `ODYSSEUS_IMU_HEADING_SIGN` (-1, for the BNO055 mounted Z up). Check: turn the robot left on the spot; the
    page's heading must grow. If it shrinks, set 1.

  Set them when deploying, e.g. `ODYSSEUS_WHEEL_DIAMETER_M=0.068 ./deploy.sh <pi-host> <pi-user>`; the deploy
  writes them to `/etc/odysseus/odysseus-web.env`.

  To check them: drive 1 m straight and compare x with a tape measure (adjust the diameter); spin on the spot ten
  times with the IMU unplugged and compare the heading (adjust the wheel base).

## Sensor Modeling

\begin{equation}
\mathbf{h} = \begin{pmatrix}
h_{sonar} \\
h_{camera} \\
h_{ir}
\end{pmatrix}
\end{equation}


Odysseus is equipped with the following three types of sensors

\begin{itemize}
	\item Ultrasound sensor
	\item Camera sensor
	\item infrared sensor
\end{itemize}

### Ultrasound Sensor Model

As mentioned previously $\mathbf{h}$ represents a vector valued function and $h_{sonar}$ is the modeled measurement from the
sonar sensor. Odysseus is using the following model

\begin{equation}
h_{sonar}(\mathbf{x}, \mathbf{v}_{sonar}) = \sqrt{(x - x_o)^2 + (y - y_o)^2} +  \mathbf{v}_{sonar}
\label{sonar_h}
\end{equation} 

where $\mathbf{v}_{sonar}$ is the error vector associated with the sonar. $x_o, y_o$ are the coordinates of the
obstacle detected by the sensor.

## Kinematics Model

The Extended Kalman Filter discussed in section \ref{extended_kalman_filter}, requires
as motion model as input in order to make a predictions about the
pose of the robot. This section discusses the kinematics model used by Odysseus.

### Unicycle model


Odysseus is using the following unicycle model in order to capture the kinematics
of the robot motion 

\begin{eqnarray}
\frac{dx}{dt} = v cos(\theta) \\
\frac{dy}{dt} = v sin(\theta) \\
\frac{d\theta}{dt} = \omega
\label{continuous_kinematic_model} 
\end{eqnarray}

where $x,y$ are are the coordinates of the reference point, $\theta$ is the yaw angle, $v$ is the input velocity and $\omega$ is the input angular velocity of the robotic platform.

The state vector $\mathbf{x}$ has three components; the $x, y$ components of the 
reference point and the orientation or yaw angle $\theta$. Mathematically, this is written as

\begin{equation}
\mathbf{x} = (x, y, \theta)
\label{state_vector}
\end{equation}

As mentioned previously, the velocity $v$ is one of the inputs that is given to the system. Namely, it is calculated according to

\begin{equation}
v = \frac{v_l + v_r}{2}
\label{odysseus_velocity}
\end{equation}

where $R$ is the wheels radius and $v_r,v_l$ are the right and left wheels velocities respectively. Both are related to the angular wheel velocities $\omega_r,$ and  $\omega_l$ respectively and the wheel radius $R$ according to equation \ref{wheel_velocity}

\begin{equation}
v_i = \omega_iR, ~~ i = r, l
\label{wheel_velocity}
\end{equation}
Similarly the second input to the system is the angular velocity of 
the robot $\omega$. This is related to $v_l$ and $v_r$ according to equation \ref{odysseus_angular_velocity}

\begin{equation}
\omega = \frac{v_l - v_r}{2L}
\label{odysseus_angular_velocity}
\end{equation}

### Discrete kinematic model

Equation \ref{continuous_kinematic_model} represents a continuous model. Odysseus, instead uses a discrete
counterpart of the model given by the equations below. 

#### Case $\omega=0$
This case translates to the situation where the heading of the robot remains the same.
In this case the model will simply update the $x$ and $y$ coordinates of the reference point 
according to the equations \ref{equ1} and \ref{equ2} respectively.

\begin{eqnarray}
x_k = x_{k-1} + (\Delta t v_k + \mathbf{w}_{1,k})cos(\theta_{k-1} + \mathbf{w}_{2,k}) \label{equ1} \\
y_k = y_{k-1} + (\Delta t v_k + \mathbf{w}_{1,k})sin(\theta_{k-1} + \mathbf{w}_{2,k}) \label{equ2}
\end{eqnarray} 

\subsubsection{Case $\omega \neq 0$}
When the $\omega$ is deemed to be non zero, then the following equations are used
in order to estimate the pose of the robot.

\begin{eqnarray}
\theta_k = \theta_{k -1} + \Delta t \omega_k + \mathbf{w}_{2,k} \\
\label{equ3}
x_k = x_{k-1} + (\frac{v_k}{2w_k} + \mathbf{w}_{1,k})(sin(\theta_k) - sin(\theta_{k-1})) \label{equ4} \\
y_k = y_{k-1} - (\frac{v_k}{2w_k} + \mathbf{w}_{1,k})(cos(\theta_{k}) - cos(\theta_{k-1})) \label{equ5}
\end{eqnarray}

Note that we first update the heading of the robot and then the $x$ and $y$ coordinates
of the reference point.

Both scenarios incorporate the error by assuming that this is additive. The error is accounted for
the linear and angular velocities. $\Delta t$ is the sampling rate. 


## State Estimation

This section discusses the state estimation algorithms 
implemented in Odysseus. 

### Extended Kalman Filter

The Extended Kalman Filter is a state estimation technique for non-linear systems. 
It is an extension of the very popular Kalman Filter (see \url{https://en.wikipedia.org/wiki/Kalman_filter}).
Just like the original Kalman Filter algorithm, the EKF has also two steps namely predict and update. 
The main difference of EKF over Kalman Filter is that it introduces a linearization of the non-linear system. 
Overall the algorithm is as follows

#### Predict

At this step an estimate of both the state vector $\mathbf{x}$ and the covariance matrix $\mathbf{P}$ is made.
This is done according to

\begin{equation}
\bar{\mathbf{x}}_k = \mathbf{f}(\hat{\mathbf{x}}_{k-1}, \mathbf{u}_k, \mathbf{w}_k)
\end{equation}

where $\mathbf{f}$ is described by equations \ref{equ1},  \ref{equ2} and \ref{equ3}. $\hat{\mathbf{x}}_{k-1}$ is the state at the previous
time step. $\mathbf{u}_k, \mathbf{w}$ are the input vector and error vector associated with the process. The covariance matrix is estimated via 

\begin{equation}
\bar{\mathbf{P}}_k = \mathbf{F}_k \mathbf{P}_{k-1} \mathbf{F}_{k}^T + \mathbf{L}_k\mathbf{Q}_k\mathbf{L}_{k}^T
\end{equation}

where $\mathbf{F}$ is the Jacobian matrix of $\mathbf{f}$ with respect to the state variables. 
$\mathbf{Q}_k$ is the covariance matrix of the error and $\mathbf{L}_k$ is the Jacobian matrix of the motion
model, i.e. $\mathbf{f}$, with respect to $\mathbf{w}$.

#### Update

The update step established the predicted state vector and covariance matrix. Overall this step is summarized by
the equations below

\begin{equation}
\mathbf{S}_k = \mathbf{H}_k \bar{\mathbf{P}}_k \mathbf{H}_{k}^T + \mathbf{M}_k\mathbf{R}_k\mathbf{M}_{k}^T
\end{equation}

\begin{equation}
\mathbf{K}_k = \bar{\mathbf{P}}_k \mathbf{H}_{k}^T\mathbf{S}_{k}^{-1}
\label{gain_matrix} 
\end{equation} 

\begin{equation}
\mathbf{x}_{k} = \bar{\mathbf{x}}_{k} + \mathbf{K}(\mathbf{z}_k - \mathbf{h}(\bar{\mathbf{x}}_k, \mathbf{v}_k))
\end{equation}

\begin{equation}
\mathbf{P}_k = (\mathbf{I} - \mathbf{K}_k\mathbf{H}_k)\bar{\mathbf{P}}_k
\end{equation}

where $\mathbf{H}$ is the Jacobian matrix of the observation model $\mathbf{h}$. $\mathbf{M}$ is the Jacobian matrix of 
the observation model with respect to the error vector $\mathbf{v}$.  $\mathbf{K}$ is the
gain matrix and $\mathbf{R}$ is the covariance matrix related to the error vector $\mathbf{v}$.
 



## Simulation Verification


\subsection{EKF Verification}
This section presents some simulation results that verify the EKF implementation on Odysseus

\subsubsection{Test 1}

In this test the following input data was used

\begin{equation}
R = 
\begin{pmatrix}
 1.0 & 0.0 \\
0.0 & 1.0 
\end{pmatrix}
\end{equation}

\begin{equation}
Q = 
\begin{pmatrix}
0.001 & 0.0 \\
0.0 & 0.001 
\end{pmatrix}
\end{equation}

The motion model $\mathbf{f}$ is according to equation \ref{odysseus_discrete} where the error vector $\mathbf{w}$ was set to zero.

The observation model function $\mathbf{h}$ was simply the identity function meaning returning the passed state vector

\begin{equation}
\mathbf{h}(\mathbf{x}, \mathbf{v}) = \mathbf{x}
\end{equation}

The error vector $\mathbf{v}$ was set to

\begin{equation}
\mathbf{v} = (0.0, 0.0)
\end{equation}

Finally, the following data was used

\begin{enumerate}
	\item $\Delta t = 0.5$
	\item $R = 2.5 cm$
	\item $v_L = v_R = 50 RPM$
	\item $L= 15 cm$ 
\end{enumerate}


\begin{figure}[!htb]
	\begin{center}
		\includegraphics[scale=0.480]{imgs/ekf_straight_motion_1.png}
	\end{center}
	\caption{ Straight motion test 1.}
	\label{ekf_straight_motion_1}
\end{figure}

\begin{figure}[!htb]
	\begin{center}
		\includegraphics[scale=0.480]{imgs/ekf_change_direction_1.png}
	\end{center}
	\caption{ Change direction test 1.}
	\label{ekf_change_direction_1}
\end{figure}

\subsubsection{Test 2}

The second simulation test uses equation \ref{sonar_h} to model the sonar measurement

\begin{figure}[!htb]
	\begin{center}
		\includegraphics[scale=0.480]{imgs/ekf_straight_motion_2.png}
	\end{center}
	\caption{ Straight motion test 2.}
	\label{ekf_straight_motion_2}
\end{figure}


## Software Architecture & Design

Odysseus is a multiprocess application. All its sensors as well as its motors run on a separate process.
These processes are

\begin{itemize}
	\item \mintinline{c++}{MasterProcess}
	\item \mintinline{c++}{WebAppProcess}
	\item \mintinline{c++}{CameraProcess}
	\item \mintinline{c++}{IRProcess}
	\item \mintinline{c++}{UltrasoundSensorProcess}
	\item \mintinline{c++}{PropulsionProcess}
	\item \mintinline{c++}{DecisionMakerProcess}
\end{itemize}

\begin{figure}[!htb]
	\begin{center}
		\includegraphics[scale=0.380]{imgs/design_1.png}
	\end{center}
	\caption{ Process inheritance diagram.}
	\label{design_1}
\end{figure}

\begin{figure}[!htb]
	\begin{center}
		\includegraphics[scale=0.480]{imgs/design_2.png}
	\end{center}
	\caption{ \mintinline{c++}{MasterProcess}.}
	\label{design_2}
\end{figure}

\begin{figure}[!htb]
	\begin{center}
		\includegraphics[scale=0.380]{imgs/design_3.png}
	\end{center}
	\caption{ Process messaging.}
	\label{design_3}
\end{figure}



