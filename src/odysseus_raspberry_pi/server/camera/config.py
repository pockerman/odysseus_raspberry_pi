from pathlib import Path

import cv2

# (width, height) of the frames captured from the Pi camera
SCREEN_SIZE = (640, 480)

# JPEG quality, 0 to 100, of the camera frames and of generated frames
JPEG_QUALITY = 80

# JPEG encoding parameters passed to cv2.imencode
ENCODE_PARAMS = [cv2.IMWRITE_JPEG_QUALITY, JPEG_QUALITY]

# Frames per second captured from the Pi camera
CAMERA_FRAMERATE = 15

# Camera mounting rotation in degrees, one of 0, 90, 180, 270. The camera does
# 0 and 180 itself; 90 and 270 cost a decode and re-encode of every frame.
CAMERA_ROTATION = 0

# Seconds the camera keeps running after the last viewer leaves
CAMERA_IDLE_STOP_S = 5.0

# Camera tools to try, in order: rpicam-vid on Raspberry Pi OS Bookworm and
# later, libcamera-vid on older releases
CAMERA_COMMANDS = ("rpicam-vid", "libcamera-vid")

# The generated square path of /odysseus/camera/square-path, see square_path.py

# Seconds between switching to the next side of the square
SQUARE_PATH_PERIOD = 5.0

# Seconds between two frames of the stream
SQUARE_PATH_FRAME_TIME = 0.05

# The side of the square, as a fraction of the frame height
SQUARE_PATH_SIDE = 0.5

# The width of the line, as a fraction of the frame height
SQUARE_PATH_LINE_WIDTH = 0.035

# The JPEG files of the four sides, side_0.jpg to side_3.jpg. Regenerate them
# after changing the settings above with
#   python -m odysseus_raspberry_pi.server.camera.square_path
SQUARE_PATH_IMAGES_DIR = Path(__file__).resolve().parent.parent / "static" / "square_path"
