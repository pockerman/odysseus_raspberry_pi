"""
Live video from the Pi camera, shared by every viewer.

One ``rpicam-vid`` process (the camera tool that ships with Raspberry Pi OS)
captures MJPEG and writes it to its stdout; a thread splits that into JPEG
frames and keeps the latest. Each viewer's stream waits for the next frame, so
any number of browsers can watch at once while the camera is opened only once.
The camera starts with the first viewer and stops a few seconds after the last
one leaves.

This avoids picamera2, whose libcamera bindings come only with the system
Python and cannot be installed into the server's virtualenv.

Where no camera tool is installed (a development PC) or the camera fails, the
stream shows a "Camera unavailable" frame instead.
"""

import logging
import shutil
import subprocess
import threading
import time
from collections import deque
from collections.abc import AsyncIterator, Callable, Iterator

import cv2
import numpy as np
from starlette.concurrency import run_in_threadpool

from odysseus_raspberry_pi.server.camera.config import (
    CAMERA_COMMANDS,
    CAMERA_FRAMERATE,
    CAMERA_IDLE_STOP_S,
    CAMERA_ROTATION,
    ENCODE_PARAMS,
    JPEG_QUALITY,
    SCREEN_SIZE,
)

logger = logging.getLogger(__name__)

_SOI = b"\xff\xd8"  # JPEG start of image
_EOI = b"\xff\xd9"  # JPEG end of image

_ROTATE_MAP = {
    90: cv2.ROTATE_90_CLOCKWISE,
    270: cv2.ROTATE_90_COUNTERCLOCKWISE,
}

# How long a viewer waits for a frame before it is shown the unavailable frame.
_FRAME_TIMEOUT_S = 2.0
# Pause before restarting a camera process that exited.
_RESTART_DELAY_S = 2.0


def split_jpegs(buffer: bytearray) -> list[bytes]:
    """
    Remove every complete JPEG from the front of ``buffer`` and return them in
    order. An incomplete one at the end stays in the buffer for the next read.
    Inside a JPEG's data 0xFF is always escaped, so 0xFF 0xD9 marks its end.
    """
    frames = []
    while True:
        start = buffer.find(_SOI)
        if start < 0:
            # Keep a trailing 0xFF: it may be the first half of the next marker.
            del buffer[: len(buffer) - 1 if buffer.endswith(b"\xff") else len(buffer)]
            return frames
        end = buffer.find(_EOI, start + 2)
        if end < 0:
            del buffer[:start]
            return frames
        frames.append(bytes(buffer[start : end + 2]))
        del buffer[: end + 2]


def mjpeg_part(jpeg: bytes) -> bytes:
    """One part of a multipart/x-mixed-replace stream with boundary "frame"."""
    return (
        b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
        + str(len(jpeg)).encode()
        + b"\r\n\r\n"
        + jpeg
        + b"\r\n"
    )


def unavailable_frame(size=SCREEN_SIZE, text="Camera unavailable") -> bytes:
    """A grey JPEG with ``text`` in the middle, shown while there is no video."""
    width, height = size
    frame = np.full((height, width, 3), 60, dtype=np.uint8)
    font, scale, thickness = cv2.FONT_HERSHEY_SIMPLEX, 1.0, 2
    (text_w, text_h), _ = cv2.getTextSize(text, font, scale, thickness)
    origin = ((width - text_w) // 2, (height + text_h) // 2)
    cv2.putText(frame, text, origin, font, scale, (230, 230, 230), thickness, cv2.LINE_AA)
    _, encoded = cv2.imencode(".jpg", frame, ENCODE_PARAMS)
    return encoded.tobytes()


def rotate_jpeg(jpeg: bytes, rotation: int) -> bytes:
    """Rotate a JPEG by 90 or 270 degrees; rpicam-vid itself only does 0 and 180."""
    if rotation not in _ROTATE_MAP:
        return jpeg
    frame = cv2.imdecode(np.frombuffer(jpeg, dtype=np.uint8), cv2.IMREAD_COLOR)
    if frame is None:
        return jpeg
    _, encoded = cv2.imencode(".jpg", cv2.rotate(frame, _ROTATE_MAP[rotation]), ENCODE_PARAMS)
    return encoded.tobytes()


class CameraStream:
    """
    The shared camera: one capture process, any number of viewers.
    """

    def __init__(
        self,
        size=SCREEN_SIZE,
        framerate: int = CAMERA_FRAMERATE,
        rotation: int = CAMERA_ROTATION,
        quality: int = JPEG_QUALITY,
        idle_stop_s: float = CAMERA_IDLE_STOP_S,
        commands=CAMERA_COMMANDS,
        popen: Callable[..., subprocess.Popen] = subprocess.Popen,
        which: Callable[[str], str | None] = shutil.which,
        frame_timeout_s: float = _FRAME_TIMEOUT_S,
        restart_delay_s: float = _RESTART_DELAY_S,
    ):
        self.size = size
        self.framerate = framerate
        self.rotation = rotation
        self.quality = quality
        self.idle_stop_s = idle_stop_s
        self._commands = commands
        self._popen = popen
        self._which = which
        self._frame_timeout_s = frame_timeout_s
        self._restart_delay_s = restart_delay_s

        self._cond = threading.Condition()
        self._frame: bytes | None = None
        self._frame_seq = 0
        self._viewers = 0
        self._last_viewer_left = 0.0
        self._thread: threading.Thread | None = None
        self._process: subprocess.Popen | None = None
        self._closed = False
        self._unavailable = unavailable_frame(size)
        self.error: str | None = None  # why there is no video, if there is none

    # -- viewers -------------------------------------------------------------

    @property
    def viewers(self) -> int:
        with self._cond:
            return self._viewers

    @property
    def running(self) -> bool:
        with self._cond:
            return self._thread is not None and self._thread.is_alive()

    def frames(self) -> Iterator[bytes]:
        """
        One viewer's MJPEG stream: a multipart part per new frame, or the
        unavailable frame while none arrives. Closing the generator ends the viewer.
        """
        self.add_viewer()
        try:
            seen = -1
            while True:
                part, seen = self.next_part(seen)
                if part is None:
                    return
                yield part
        finally:
            self.remove_viewer()

    def next_part(self, seen: int) -> tuple[bytes | None, int]:
        """
        Wait for a frame newer than ``seen`` and return its multipart part and
        number; the unavailable frame if none comes in time; None once closed.
        Each viewer must have called add_viewer() first.
        """
        with self._cond:
            self._cond.wait_for(self._new_frame_after(seen), self._frame_timeout_s)
            if self._closed:
                return None, seen
            fresh = self._new_frame_after(seen)()
            frame = self._frame if fresh else self._unavailable
            return mjpeg_part(frame), self._frame_seq

    def _new_frame_after(self, seen: int):
        return lambda: self._closed or (self._frame is not None and self._frame_seq != seen)

    def add_viewer(self) -> None:
        """Count a viewer in, starting the camera if it is the first."""
        with self._cond:
            self._viewers += 1
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._capture_loop, name="camera-capture", daemon=True)
                self._thread.start()

    def remove_viewer(self) -> None:
        """Count a viewer out; the camera stops idle_stop_s after the last one."""
        with self._cond:
            self._viewers -= 1
            if self._viewers == 0:
                self._last_viewer_left = time.monotonic()

    def close(self) -> None:
        with self._cond:
            self._closed = True
            self._cond.notify_all()
            thread = self._thread
        self._stop_process()
        if thread is not None:
            thread.join(timeout=3.0)

    # -- capture -------------------------------------------------------------

    def command(self) -> list[str] | None:
        """The capture command line, or None if no camera tool is installed."""
        for name in self._commands:
            path = self._which(name)
            if path:
                width, height = self.size
                cmd = [
                    path, "--timeout", "0", "--nopreview",
                    "--codec", "mjpeg", "--quality", str(self.quality),
                    "--width", str(width), "--height", str(height),
                    "--framerate", str(self.framerate),
                    "--output", "-",
                ]
                if self.rotation == 180:
                    cmd[1:1] = ["--rotation", "180"]
                return cmd
        return None

    def _idle(self) -> bool:
        with self._cond:
            return self._closed or (
                self._viewers == 0 and time.monotonic() - self._last_viewer_left >= self.idle_stop_s
            )

    def _publish(self, jpeg: bytes) -> None:
        with self._cond:
            self._frame = jpeg
            self._frame_seq += 1
            self.error = None
            self._cond.notify_all()

    def _capture_loop(self) -> None:
        while not self._idle():
            cmd = self.command()
            if cmd is None:
                self.error = f"no camera tool found ({', '.join(self._commands)})"
                logger.warning("Camera unavailable: %s", self.error)
                return
            self._run_once(cmd)
            if not self._idle():
                time.sleep(self._restart_delay_s)
        with self._cond:
            self._frame = None  # so a restart never shows a stale frame
        logger.info("Camera stopped: no viewers")

    def _run_once(self, cmd: list[str]) -> None:
        logger.info("Starting the camera: %s", " ".join(cmd))
        try:
            process = self._popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0)
        except OSError as e:
            self.error = f"could not start {cmd[0]}: {e}"
            logger.error("Camera: %s", self.error)
            return
        with self._cond:
            self._process = process

        # rpicam-vid logs a lot to stderr; drain it so it never blocks, keeping the tail.
        stderr_tail: deque[str] = deque(maxlen=10)
        drain = threading.Thread(target=self._drain, args=(process.stderr, stderr_tail), daemon=True)
        drain.start()

        buffer = bytearray()
        try:
            while not self._idle():
                chunk = process.stdout.read(65536)
                if not chunk:
                    break
                buffer += chunk
                for jpeg in split_jpegs(buffer):
                    self._publish(rotate_jpeg(jpeg, self.rotation))
                if len(buffer) > 4 * 1024 * 1024:  # never seen an end of image: give up on this data
                    buffer.clear()
        finally:
            self._stop_process()
            drain.join(timeout=1.0)

        if not self._idle():
            self.error = f"{cmd[0]} exited with code {process.returncode}"
            logger.error("Camera: %s. Last output:\n%s", self.error, "\n".join(stderr_tail))

    @staticmethod
    def _drain(stream, tail: deque) -> None:
        for raw in iter(stream.readline, b""):
            tail.append(raw.decode(errors="replace").rstrip())

    def _stop_process(self) -> None:
        with self._cond:
            process, self._process = self._process, None
        if process is None or process.poll() is not None:
            return
        process.terminate()
        try:
            process.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


_stream: CameraStream | None = None
_stream_lock = threading.Lock()


def get_camera_stream() -> CameraStream:
    """The shared camera stream, built on first use."""
    global _stream
    with _stream_lock:
        if _stream is None:
            _stream = CameraStream()
        return _stream


async def frame_generator() -> AsyncIterator[bytes]:
    """
    An MJPEG stream of the Pi camera for one viewer.

    Async so that the viewer is counted out as soon as the browser goes away:
    Starlette cancels an async stream on disconnect, which runs the finally
    block, but leaves a plain generator suspended until it is garbage collected.
    The blocking wait for a frame runs in the thread pool.
    """
    stream = get_camera_stream()
    stream.add_viewer()
    try:
        seen = -1
        while True:
            part, seen = await run_in_threadpool(stream.next_part, seen)
            if part is None:
                return
            yield part
    finally:
        stream.remove_viewer()
