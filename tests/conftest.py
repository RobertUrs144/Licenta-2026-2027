"""Fakes for the camera. No test may open the real one."""

import sys
import types
from pathlib import Path

import numpy as np
import pytest

import vision.camera
from config import CameraConfig, load_config
from vision.frames import Frame

SHIPPED_CONFIG = Path(__file__).parents[1] / "src" / "edge" / "config.toml"
PERIOD_NS = 33_333_333


class FakeRequest:
    def __init__(self, cam):
        self.cam = cam
        self.released = 0

    def make_array(self, name):
        self.cam.fail("make_array")
        w, h = self.cam.requested["main"]["size"]
        return np.zeros((h, w, 3), np.uint8)

    def get_metadata(self):
        self.cam.fail("get_metadata")
        fake = self.cam.fake
        fake.now_ns += PERIOD_NS
        stamp = fake.timestamps.pop(0) if fake.timestamps else fake.now_ns
        return {"SensorTimestamp": stamp, "ScalerCrop": fake.crop}

    def release(self):
        self.released += 1


class FakeCamera:
    def __init__(self, fake, num):
        self.fake, self.num = fake, num
        self.requested = None
        self.started = False
        self.flushed = self.closed = 0
        self.waits, self.requests = [], []
        self.camera_properties = {"PixelArrayActiveAreas": [(8, 8, 3280, 2464)]}

    def fail(self, step):
        if step in self.fake.errors:
            raise self.fake.errors[step]

    def create_video_configuration(self, **kwargs):
        self.requested = kwargs
        return kwargs

    def configure(self, config):
        self.fail("configure")

    def camera_configuration(self):
        return {
            "sensor": {"output_size": self.fake.applied_sensor or self.requested["sensor"]["output_size"]},
            "main": {"size": self.fake.applied_size or self.requested["main"]["size"]},
        }

    def start(self):
        self.fail("start")
        self.started = True

    def capture_request(self, wait):
        assert wait is False, "a blocking capture has no timeout"
        return object()

    def wait(self, job, timeout):
        self.waits.append(timeout)
        self.fail("wait")
        self.requests.append(FakeRequest(self))
        return self.requests[-1]

    def cancel_all_and_flush(self):
        self.flushed += 1
        self.fail("cancel")

    def close(self):
        self.closed += 1
        self.fail("close")


class FakePicamera2:
    """Stands in for the Picamera2 class; set `errors[step]` to make a step raise."""

    def __init__(self):
        self.models = ["imx219"]
        self.errors = {}
        self.applied_sensor = self.applied_size = None
        self.crop = (8, 10, 3280, 2460)
        self.timestamps = []
        self.now_ns = 1_000_000_000
        self.cameras = []

    def global_camera_info(self):
        if "info" in self.errors:
            raise self.errors["info"]
        return [{"Model": m} for m in self.models]

    def __call__(self, num):
        if "constructor" in self.errors:
            raise self.errors["constructor"]
        self.cameras.append(FakeCamera(self, num))
        return self.cameras[-1]


class FakeSource:
    """FrameSource for the loop. `script` items are skipped counts, exceptions or callables."""

    def __init__(self, script=(), open_error=None):
        self.script = list(script)
        self.open_error = open_error
        self.reads = self.closed = 0

    def open(self):
        if self.open_error:
            raise self.open_error

    def read(self):
        assert self.script, "the loop read more frames than expected"
        item = self.script.pop(0)
        if isinstance(item, BaseException):
            raise item
        if callable(item):
            item = item() or 0
        self.reads += 1
        return Frame(self.reads - 1, np.zeros((1, 1, 3), np.uint8), 1_000_000, 6_000_000, item)

    def close(self):
        self.closed += 1


@pytest.fixture(autouse=True)
def no_real_camera(monkeypatch):
    monkeypatch.setitem(sys.modules, "picamera2", None)  # importing it now fails


@pytest.fixture
def picam(monkeypatch):
    fake = FakePicamera2()
    module = types.ModuleType("picamera2")
    module.Picamera2 = fake
    monkeypatch.setitem(sys.modules, "picamera2", module)
    # The fake sensor clock is also the monotonic clock: every frame is 5 ms old.
    monkeypatch.setattr(vision.camera.time, "monotonic_ns", lambda: fake.now_ns + 5_000_000)
    return fake


@pytest.fixture
def camera_config() -> CameraConfig:
    return load_config(SHIPPED_CONFIG).camera
