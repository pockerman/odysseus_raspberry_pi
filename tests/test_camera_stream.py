"""CameraStream with a fake rpicam-vid process: no camera needed."""

import os
import subprocess
import threading
import time

import cv2
import numpy as np
import pytest

from odysseus_raspberry_pi.server.camera.pi_camera_stream import (
    CameraStream,
    mjpeg_part,
    rotate_jpeg,
    split_jpegs,
    unavailable_frame,
)


def jpeg(value=128, size=(64, 48)):
    w, h = size
    _, encoded = cv2.imencode(".jpg", np.full((h, w, 3), value, dtype=np.uint8))
    return encoded.tobytes()


class FakeProcess:
    """Stands in for rpicam-vid: the test writes MJPEG into its stdout pipe."""

    def __init__(self, cmd, **kwargs):
        self.cmd = cmd
        read_fd, self._write_fd = os.pipe()
        self.stdout = os.fdopen(read_fd, "rb", buffering=0)
        err_read, self._err_write = os.pipe()
        self.stderr = os.fdopen(err_read, "rb", buffering=0)
        self.returncode = None
        self.terminated = False

    def send(self, data: bytes):
        os.write(self._write_fd, data)

    def exit(self, code=1, message=b"camera error\n"):
        os.write(self._err_write, message)
        self._close_pipes()
        self.returncode = code

    def _close_pipes(self):
        for fd in (self._write_fd, self._err_write):
            try:
                os.close(fd)
            except OSError:
                pass

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated = True
        self._close_pipes()
        self.returncode = -15

    def wait(self, timeout=None):
        return self.returncode

    def kill(self):
        self.terminate()


class FakePopen:
    def __init__(self):
        self.processes: list[FakeProcess] = []
        self.started = threading.Event()

    def __call__(self, cmd, **kwargs):
        process = FakeProcess(cmd, **kwargs)
        self.processes.append(process)
        self.started.set()
        return process


def wait_for(predicate, timeout=2.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.005)
    return False


def make_stream(popen, which=lambda name: f"/usr/bin/{name}", **kwargs):
    kwargs.setdefault("idle_stop_s", 0.05)
    kwargs.setdefault("frame_timeout_s", 0.2)
    kwargs.setdefault("restart_delay_s", 0.01)
    return CameraStream(popen=popen, which=which, **kwargs)


def body(part: bytes) -> bytes:
    return part.split(b"\r\n\r\n", 1)[1][:-2]


@pytest.fixture
def popen():
    return FakePopen()


def test_split_jpegs_handles_frames_split_across_reads():
    a, b = jpeg(10), jpeg(200)
    data = b"junk" + a + b
    buffer = bytearray()
    found = []
    for i in range(0, len(data), 7):
        buffer += data[i : i + 7]
        found += split_jpegs(buffer)
    assert found == [a, b]
    assert buffer == bytearray()


def test_split_jpegs_keeps_a_marker_cut_in_half():
    buffer = bytearray(b"\x00\xff")
    assert split_jpegs(buffer) == []
    assert buffer == bytearray(b"\xff")


def test_mjpeg_part_has_length():
    part = mjpeg_part(b"abc")
    assert part.startswith(b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: 3\r\n\r\nabc")


def test_command_line(popen):
    stream = make_stream(popen, size=(640, 480), framerate=15, quality=80)
    assert stream.command() == [
        "/usr/bin/rpicam-vid", "--timeout", "0", "--nopreview", "--codec", "mjpeg", "--quality", "80",
        "--width", "640", "--height", "480", "--framerate", "15", "--output", "-",
    ]
    assert make_stream(popen, rotation=180).command()[1:3] == ["--rotation", "180"]


def test_falls_back_to_libcamera_vid(popen):
    stream = make_stream(popen, which=lambda name: "/usr/bin/libcamera-vid" if name == "libcamera-vid" else None)
    assert stream.command()[0] == "/usr/bin/libcamera-vid"


def test_viewers_share_one_camera_process(popen):
    stream = make_stream(popen)
    first, second = stream.frames(), stream.frames()
    results = {}

    def take(name, gen):
        results[name] = body(next(gen))

    threads = [threading.Thread(target=take, args=(n, g)) for n, g in (("a", first), ("b", second))]
    for t in threads:
        t.start()
    assert popen.started.wait(1.0)
    frame = jpeg(77)
    time.sleep(0.02)
    popen.processes[0].send(frame)
    for t in threads:
        t.join(1.0)
    assert results == {"a": frame, "b": frame}
    assert len(popen.processes) == 1
    first.close()
    second.close()
    stream.close()


def test_camera_stops_after_the_last_viewer_leaves(popen):
    stream = make_stream(popen)
    viewer = stream.frames()
    threading.Thread(target=lambda: next(viewer), daemon=True).start()
    assert popen.started.wait(1.0)
    popen.processes[0].send(jpeg())
    assert wait_for(lambda: stream.viewers == 1)
    time.sleep(0.05)
    viewer.close()
    assert wait_for(lambda: stream.viewers == 0)

    def still_running():
        # A real camera keeps sending frames; the reader checks for viewers between them.
        if stream.running and not popen.processes[0].terminated:
            popen.processes[0].send(jpeg())
        return not stream.running

    assert wait_for(still_running)
    assert popen.processes[0].terminated
    stream.close()


def test_no_camera_tool_shows_the_unavailable_frame(popen):
    stream = make_stream(popen, which=lambda name: None)
    viewer = stream.frames()
    assert body(next(viewer)) == unavailable_frame(stream.size)
    assert "no camera tool" in stream.error
    assert popen.processes == []
    viewer.close()
    stream.close()


def test_a_crashed_camera_is_restarted(popen):
    stream = make_stream(popen)
    viewer = stream.frames()
    got = []
    reader = threading.Thread(target=lambda: [got.append(body(next(viewer))) for _ in range(3)], daemon=True)
    reader.start()
    assert popen.started.wait(1.0)
    popen.processes[0].exit(1)
    assert wait_for(lambda: len(popen.processes) == 2)
    frame = jpeg(33)
    popen.processes[1].send(frame)
    reader.join(2.0)
    assert frame in got
    stream.close()
    viewer.close()


def test_rotate_jpeg_90_swaps_width_and_height():
    rotated = rotate_jpeg(jpeg(size=(64, 48)), 90)
    image = cv2.imdecode(np.frombuffer(rotated, np.uint8), cv2.IMREAD_COLOR)
    assert image.shape[:2] == (64, 48)
    original = jpeg()
    assert rotate_jpeg(original, 0) is original
    assert rotate_jpeg(original, 180) is original
