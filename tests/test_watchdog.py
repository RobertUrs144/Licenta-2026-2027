"""The watchdog ends the process, so the hanging cases run in a child process."""

import subprocess
import sys
import threading
from pathlib import Path

import pytest

from watchdog import time_limit

EDGE = Path(__file__).parents[1] / "src" / "edge"

HANG = """
import threading
from watchdog import time_limit
with time_limit(0.2, "test call", 3):
    threading.Event().wait()
"""

# A camera whose close() never returns, after a read timeout.
HUNG_CLOSE = """
import sys, threading, types
from pathlib import Path
import vision.camera as camera
from config import load_config
from main import run

class Picamera2:
    def __init__(self, num): pass
    @staticmethod
    def global_camera_info(): return [{"Model": "imx219"}]
    def create_video_configuration(self, **k): self.k = k; return k
    def configure(self, c): pass
    def camera_configuration(self): return {"sensor": self.k["sensor"], "main": self.k["main"]}
    def start(self): pass
    def capture_request(self, wait): return None
    def wait(self, job, timeout): raise TimeoutError
    def cancel_all_and_flush(self): pass
    def close(self): threading.Event().wait()

sys.modules["picamera2"] = types.SimpleNamespace(Picamera2=Picamera2)
camera.CLOSE_LIMIT_S = 0.2
sys.exit(run(camera.CameraSource(load_config(Path("config.toml")).camera), threading.Event(), 10))
"""


@pytest.mark.parametrize(
    "code, messages",
    [
        (HANG, ["test call did not finish"]),
        (HUNG_CLOSE, ["no frame from the camera", "closing the camera did not"]),
    ],
    ids=["hang", "hung-close"],
)
def test_hang_exits_with_the_given_code(code, messages):
    result = subprocess.run(
        [sys.executable, "-c", code], cwd=EDGE, capture_output=True, text=True, timeout=20
    )
    assert result.returncode == 3, result.stderr
    assert all(m in result.stderr for m in messages), result.stderr
    assert "most recent call first" in result.stderr  # stack dump


def test_no_timer_left_after_normal_use():
    before = threading.active_count()
    with time_limit(60, "quick call", 3):
        pass
    with pytest.raises(ValueError), time_limit(60, "failing call", 3):
        raise ValueError
    for t in threading.enumerate():
        if isinstance(t, threading.Timer):
            t.join(5)
    assert threading.active_count() == before
