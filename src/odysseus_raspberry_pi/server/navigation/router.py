from fastapi import APIRouter

from odysseus_raspberry_pi.server.pose import get_pose_tracker

router = APIRouter(prefix="/odysseus/pose", tags=["navigation"])


def _pose_reply(tracker) -> dict:
    pose = tracker.pose()
    return {
        "status": "ok" if tracker.tracking else "no encoder data",
        "x_m": round(pose.x_m, 3),
        "y_m": round(pose.y_m, 3),
        "heading_deg": round(pose.heading_deg, 1),
        "distance_m": round(pose.distance_m, 3),
        "heading_source": pose.heading_source,
    }


@router.get("")
def pose():
    """
    The robot's estimated pose since the last reset: x forward and y to the left
    of where it started, in meters, and the heading in degrees, counter-clockwise
    positive. ``heading_source`` says whether the IMU or the encoders measured
    the last turn. While no encoder counts arrive, status is "no encoder data"
    and the pose stays where it was.
    """
    return _pose_reply(get_pose_tracker())


@router.post("/reset")
def reset_pose():
    """Make the robot's current position the origin, facing along x."""
    tracker = get_pose_tracker()
    tracker.reset()
    return _pose_reply(tracker)
