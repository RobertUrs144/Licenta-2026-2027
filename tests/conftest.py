"""Fakes for the camera and the parts. No test may touch the real hardware."""

import dataclasses
import subprocess
import sys
import types
from pathlib import Path

import numpy as np
import pytest
from gpiozero import Device
from gpiozero.pins.mock import MockFactory

import audio
import vision.camera
from config import CameraConfig, Config, load_config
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


PART_NAMES = ("button", "led", "audio", "pan_tilt")


def parts_config(*enabled: str) -> Config:
    """The shipped settings with exactly the named parts enabled."""
    config = load_config(SHIPPED_CONFIG)
    changes = {n: dataclasses.replace(getattr(config, n), enabled=n in enabled) for n in PART_NAMES}
    return dataclasses.replace(config, **changes)


def square_bytes(frames: int, left: int = 1000, right: int = 1000, offset: int = 0) -> bytes:
    """Interleaved S32_LE samples: a square wave of the given heights around `offset`."""
    sign = np.where(np.arange(frames) % 2, -1, 1)
    return (np.stack([sign * left, sign * right], axis=1) + offset).astype("<i4").tobytes()


class FakeSound:
    """Stands in for the subprocess module inside `audio` only."""

    TimeoutExpired = subprocess.TimeoutExpired
    DEVNULL = subprocess.DEVNULL

    def __init__(self):
        self.calls = []  # (command, input, timeout)
        self.errors = {}  # program -> exception
        self.returncode, self.stderr = {}, b""
        self.data = None  # what arecord sends; by default a signal of the asked length
        self.played = []  # files played with Popen; each one ends at once

    def Popen(self, command, **options):
        if "aplay" in self.errors:
            raise self.errors["aplay"]
        self.played.append(Path(command[-1]))
        return types.SimpleNamespace(poll=lambda: self.returncode.get("aplay", 0))

    def run(self, command, input=None, capture_output=False, timeout=None):
        assert capture_output, "the output must not reach the terminal or a file"
        program = command[0]
        assert program in ("arecord", "aplay")
        self.calls.append((command, input, timeout))
        if program in self.errors:
            raise self.errors[program]
        out = b""
        if program == "arecord":
            seconds = int(command[command.index("-d") + 1])
            out = square_bytes(seconds * audio.RATE) if self.data is None else self.data
        return subprocess.CompletedProcess(command, self.returncode.get(program, 0), out, self.stderr)


class FakeBus:
    """An SMBus. `fail(operation, register)` returns an exception to raise, or None."""

    def __init__(self):
        self.log, self.numbers = [], []
        self.fail = lambda operation, register: None
        self.closed = 0

    def __call__(self, number):
        if error := self.fail("open", None):
            raise error
        self.numbers.append(number)
        return self

    def _do(self, operation, address, register, value):
        assert not self.closed, "write after close"
        if error := self.fail(operation, register):
            raise error
        self.log.append((operation, address, register, value))

    def write_byte_data(self, address, register, value):
        self._do("byte", address, register, value)

    def write_i2c_block_data(self, address, register, data):
        self._do("block", address, register, list(data))

    def close(self):
        self.closed += 1


@pytest.fixture(autouse=True)
def pins(monkeypatch):
    """No test reaches real GPIO, I2C or sound: mock pins, no smbus2, no arecord or aplay."""
    factory = MockFactory()
    monkeypatch.setattr(Device, "pin_factory", factory)
    monkeypatch.setenv("GPIOZERO_PIN_FACTORY", "mock")
    monkeypatch.setitem(sys.modules, "lgpio", None)
    monkeypatch.setitem(sys.modules, "smbus2", None)

    def blocked(*args, **kwargs):
        raise AssertionError("a test started a sound program without the `sound` fixture")

    fake = types.SimpleNamespace(
        run=blocked, Popen=blocked, DEVNULL=subprocess.DEVNULL, TimeoutExpired=subprocess.TimeoutExpired
    )
    monkeypatch.setattr(audio, "subprocess", fake)
    yield factory
    factory.reset()


@pytest.fixture
def sound(monkeypatch):
    fake = FakeSound()
    monkeypatch.setattr(audio, "subprocess", fake)
    return fake


@pytest.fixture
def bus(monkeypatch):
    fake = FakeBus()
    module = types.ModuleType("smbus2")
    module.SMBus = fake
    monkeypatch.setitem(sys.modules, "smbus2", module)
    return fake
