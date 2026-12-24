"""
Deploy the Odysseus web server (FastAPI app in odysseus_raspberry_pi.server)
on the Raspberry Pi and run it as a systemd service.

Usage (from the repository root):

    ODYSSEUS_PI_HOST=odysseus.local ODYSSEUS_PI_USER=pi \
        uv run pyinfra inventory.py deploy/deploy_web_server.py

Configuration (environment variables, all optional):

    ODYSSEUS_REMOTE_DIR         where the code lives on the Pi   (/home/odysseus)
    ODYSSEUS_WEB_SERVICE_NAME   systemd unit name                (odysseus-web)
    ODYSSEUS_WEB_HOST           address uvicorn binds to         (0.0.0.0)
    ODYSSEUS_WEB_PORT           port uvicorn listens on          (8000)
    ODYSSEUS_SKIP_SYNC          "true" to skip the code sync     (false)
    ODYSSEUS_ARDUINO_LINK       "mqtt" or "serial"               (mqtt)
    ODYSSEUS_MQTT_USERNAME      broker user for the server       (MQTT_USERNAME in .env.js)
    ODYSSEUS_MQTT_PASSWORD      broker password for the server   (MQTT_PASSWORD in .env.js)

Robot settings read by the server, such as ODYSSEUS_WHEEL_DIAMETER_M or
ODYSSEUS_IMU_MODE (see ROBOT_SETTINGS below and doc/notes.md), are passed on to
the service when they are set while deploying, e.g.

    ODYSSEUS_WHEEL_DIAMETER_M=0.068 ODYSSEUS_WHEEL_BASE_M=0.142 ./deploy.sh <pi-host> <pi-user>

Settings not given fall back to the server's defaults, so give all the ones you
changed at every deploy.

The settings are written to a root-only file that systemd hands to the
service, so the MQTT password never appears in the unit or on the command line.
"""

import os
import re
from io import StringIO
from pathlib import Path

from pyinfra import host, local
from pyinfra.operations import files, server, systemd

remote_dir = os.environ.get("ODYSSEUS_REMOTE_DIR", "/home/odysseus")
service_name = os.environ.get("ODYSSEUS_WEB_SERVICE_NAME", "odysseus-web")
web_host = os.environ.get("ODYSSEUS_WEB_HOST", "0.0.0.0")
web_port = int(os.environ.get("ODYSSEUS_WEB_PORT", "8000"))
skip_sync = os.environ.get("ODYSSEUS_SKIP_SYNC", "false").lower() == "true"
ssh_user = host.data.ssh_user
arduino_link = os.environ.get("ODYSSEUS_ARDUINO_LINK", "mqtt")
env_file = f"/etc/odysseus/{service_name}.env"

# The browser-side MQTT client imports this file; it holds credentials so it
# is git-ignored and excluded from the code sync. Upload it separately.
ENV_JS = "src/odysseus_raspberry_pi/server/static/js/.env.js"


def _env_js_value(key: str) -> str | None:
    # .env.js holds lines such as `MQTT_USERNAME: "robot",`.
    if not Path(ENV_JS).is_file():
        return None
    match = re.search(rf'{key}\s*:\s*["\']([^"\']*)["\']', Path(ENV_JS).read_text())
    return match.group(1) if match else None


mqtt_username = os.environ.get("ODYSSEUS_MQTT_USERNAME") or _env_js_value("MQTT_USERNAME")
mqtt_password = os.environ.get("ODYSSEUS_MQTT_PASSWORD") or _env_js_value("MQTT_PASSWORD")

# ---------------------------------------------------------------------------
# 1. Code + Python dependencies
# ---------------------------------------------------------------------------

# System packages, incl. rpicam-vid for the camera stream
local.include("deploy/base_packages.py")

if not skip_sync:
    # Syncs src/, pyproject.toml, uv.lock and runs `uv sync`. The service is
    # restarted below, so make sure sync_code.py does not restart anything.
    os.environ["ODYSSEUS_REMOTE_DIR"] = remote_dir
    os.environ["ODYSSEUS_SERVICE_NAME"] = ""
    local.include("deploy/sync_code.py")

if Path(ENV_JS).is_file():
    files.put(
        name="Upload web client .env.js",
        src=ENV_JS,
        dest=f"{remote_dir}/{ENV_JS}",
        mode="644",
    )
else:
    host.noop(f"{ENV_JS} not found locally; MQTT in the web UI will not work")

# ---------------------------------------------------------------------------
# 2. Hardware access for the service user
# ---------------------------------------------------------------------------

# dialout: serial link to the Arduino, video: Pi camera, gpio/i2c: sensors
server.shell(
    name=f"Add {ssh_user} to hardware groups",
    commands=[
        f"for g in dialout video gpio i2c; do "
        f"getent group $g >/dev/null && usermod -aG $g {ssh_user}; done; true",
    ],
    _sudo=True,
)

# The IMU is on the I2C bus, which Raspberry Pi OS leaves off. raspi-config's
# get_i2c prints 0 when it is on; do_i2c 0 turns it on now and at every boot.
server.shell(
    name="Enable the I2C bus (IMU)",
    commands=["raspi-config nonint get_i2c | grep -qx 0 || raspi-config nonint do_i2c 0"],
    _sudo=True,
)

# ---------------------------------------------------------------------------
# 3. systemd service
# ---------------------------------------------------------------------------

# Server settings passed on to the service when set while deploying.
ROBOT_SETTINGS = (
    "ODYSSEUS_FRONT_TRIG_GPIO",
    "ODYSSEUS_FRONT_ECHO_GPIO",
    "ODYSSEUS_OBSTACLE_STOP_CM",
    "ODYSSEUS_IMU_BUS",
    "ODYSSEUS_IMU_ADDRESS",
    "ODYSSEUS_IMU_MODE",
    "ODYSSEUS_IMU_CRYSTAL",
    "ODYSSEUS_IMU_HEADING_SIGN",
    "ODYSSEUS_WHEEL_DIAMETER_M",
    "ODYSSEUS_WHEEL_BASE_M",
    "ODYSSEUS_ENCODER_COUNTS_PER_REV",
)

env_lines = [f"ODYSSEUS_ARDUINO_LINK={arduino_link}"]
env_lines += [f"{name}={os.environ[name]}" for name in ROBOT_SETTINGS if os.environ.get(name)]
if mqtt_username:
    env_lines += [f"ODYSSEUS_MQTT_USERNAME={mqtt_username}", f"ODYSSEUS_MQTT_PASSWORD={mqtt_password or ''}"]
elif arduino_link == "mqtt":
    host.noop("No MQTT credentials (ODYSSEUS_MQTT_USERNAME or .env.js); the server cannot reach the Arduino")

files.directory(name="Create /etc/odysseus", path="/etc/odysseus", mode="755", user="root", group="root", _sudo=True)

files.put(
    name=f"Install {env_file}",
    src=StringIO("\n".join(env_lines) + "\n"),
    dest=env_file,
    mode="600",
    user="root",
    group="root",
    _sudo=True,
)

unit = f"""[Unit]
Description=Odysseus web server
Wants=network-online.target
After=network-online.target mosquitto.service

[Service]
Type=simple
User={ssh_user}
Group={ssh_user}
SupplementaryGroups=dialout video gpio i2c
WorkingDirectory={remote_dir}
Environment=PYTHONUNBUFFERED=1
# lgpio (the HC-SR04's GPIO backend) writes small notification files here.
Environment=LG_WD=/tmp
EnvironmentFile=-{env_file}
ExecStart={remote_dir}/.venv/bin/uvicorn odysseus_raspberry_pi.server.main:app --host {web_host} --port {web_port}
Restart=on-failure
RestartSec=3

[Install]
WantedBy=multi-user.target
"""

files.put(
    name=f"Install {service_name}.service",
    src=StringIO(unit),
    dest=f"/etc/systemd/system/{service_name}.service",
    mode="644",
    user="root",
    group="root",
    _sudo=True,
)

# Always restart so freshly synced code is picked up
systemd.service(
    name=f"Enable and restart {service_name}",
    service=f"{service_name}.service",
    running=True,
    enabled=True,
    restarted=True,
    daemon_reload=True,
    _sudo=True,
)

# ---------------------------------------------------------------------------
# 4. Smoke test
# ---------------------------------------------------------------------------

server.shell(
    name=f"Check the web server answers on port {web_port}",
    commands=[
        f"for i in $(seq 1 20); do "
        f"curl -fsS -o /dev/null http://127.0.0.1:{web_port}/ && exit 0; sleep 1; done; "
        f"systemctl status {service_name} --no-pager; "
        f"journalctl -u {service_name} -n 30 --no-pager; exit 1",
    ],
    _sudo=True,
)
