from pyinfra.operations import apt, server
apt.packages(
name="Install python pip and i2c tools",
packages=["python3-pip", "python3-smbus", "i2c-tools"],
_sudo=True,
)

# The web server streams the Pi camera with rpicam-vid. Raspberry Pi OS ships it
# (rpicam-apps, or rpicam-apps-lite on Lite); install the lite one only if missing,
# since the two packages replace each other.
server.shell(
    name="Install rpicam-vid for the camera stream if missing",
    commands=["command -v rpicam-vid || command -v libcamera-vid || apt-get install -y rpicam-apps-lite"],
    _sudo=True,
)
