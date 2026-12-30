import subprocess

import numpy as np
import pytest

import verify
from config import Config, LogConfig
from vision.camera import CameraSource
from vision.frames import CameraError, CameraLost, Frame


@pytest.fixture
def good(monkeypatch, picam):
    """A system where every check passes. Tests break one thing at a time."""
    state = {"debian": "13", "python": "3.13.5", "flags": "throttled=0x0"}
    monkeypatch.setattr(verify.platform, "freedesktop_os_release", lambda: {"VERSION_ID": state["debian"]})
    monkeypatch.setattr(verify.platform, "python_version", lambda: state["python"])
    monkeypatch.setattr(verify, "_output", lambda *cmd: state["flags"] if cmd[0] == "vcgencmd" else "1.0")
    return state


@pytest.fixture
def config(camera_config):
    return Config(camera_config, LogConfig("INFO", 10.0))


@pytest.fixture
def run_verify(good, config, capsys):
    def run():
        ok = verify.verify_hardware(config)
        return ok, capsys.readouterr().out

    return run


def test_all_good(run_verify, picam):
    ok, out = run_verify()
    assert ok, out
    assert "Result: OK" in out and "FAIL" not in out and "WARN" not in out
    assert "camera closed and reopened" in out
    assert [c.closed for c in picam.cameras] == [1, 1]


def no_release(monkeypatch):
    def raise_os_error():
        raise OSError("no os-release")

    monkeypatch.setattr(verify.platform, "freedesktop_os_release", raise_os_error)


@pytest.mark.parametrize(
    "break_it, message",
    [
        (lambda good, picam, mp: good.update(debian="12"), "Debian 12"),
        (lambda good, picam, mp: no_release(mp), "Debian unknown"),
        (lambda good, picam, mp: good.update(python="3.11.2"), "Python 3.11.2"),
        (lambda good, picam, mp: picam.models.clear(), "not found"),
        (lambda good, picam, mp: picam.errors.update(start=RuntimeError("busy")), "busy"),
        (lambda good, picam, mp: picam.errors.update(wait=TimeoutError()), "no frame"),
        (lambda good, picam, mp: setattr(picam, "applied_sensor", (640, 480)), "sensor mode"),
        (lambda good, picam, mp: setattr(picam, "crop", (1000, 752, 1280, 960)), "field of view 1280x960"),
        (lambda good, picam, mp: setattr(picam, "crop", None), "does not report"),
        (lambda good, picam, mp: picam.timestamps.extend([10**9, 10**9]), "do not increase"),
        (lambda good, picam, mp: picam.timestamps.append(1), "frame age"),
    ],
    ids=["debian", "no-release", "python", "missing", "busy", "lost", "mode", "crop", "no-crop", "ts", "age"],
)
def test_one_failing_check(run_verify, good, picam, monkeypatch, break_it, message):
    break_it(good, picam, monkeypatch)
    ok, out = run_verify()
    assert not ok
    assert "Result: FAILED" in out
    assert any(line.startswith("FAIL") and message in line for line in out.splitlines()), out
    assert "throttling" in out  # later checks still run
    assert all(c.closed == 1 for c in picam.cameras)


@pytest.mark.parametrize("flags", ["throttled=0x50005", "unavailable (no vcgencmd)"])
def test_throttled_only_warns(run_verify, good, flags):
    good["flags"] = flags
    ok, out = run_verify()
    assert ok
    assert "WARN  throttling" in out


class ScriptedSource:
    def __init__(self, config, image, fail_on_open=0, read_error=None):
        self.config, self.image = config, image
        self.fail_on_open, self.read_error = fail_on_open, read_error
        self.metadata = {"ScalerCrop": (0, 0, 3280, 2464)}
        self.pixel_array_size = (3280, 2464)
        self.opens = self.reads = 0

    def open(self):
        self.opens += 1
        if self.opens == self.fail_on_open:
            raise CameraError("cannot reopen")

    def read(self):
        if self.read_error:
            raise self.read_error
        self.reads += 1
        now = self.reads * 1000
        return Frame(self.reads - 1, self.image, now, now + 1, 0)

    def close(self):
        pass


GOOD_IMAGE = np.zeros((480, 640, 3), np.uint8)


@pytest.mark.parametrize(
    "kwargs, message",
    [
        ({"image": np.zeros((480, 640, 4), np.uint8)}, "image is"),
        ({"image": np.zeros((480, 640, 3), np.float32)}, "image is"),
        ({"image": GOOD_IMAGE, "fail_on_open": 2}, "cannot reopen"),
        ({"image": GOOD_IMAGE, "read_error": CameraLost("gone")}, "gone"),
    ],
    ids=["shape", "dtype", "reopen", "lost"],
)
def test_bad_source(good, config, capsys, kwargs, message):
    assert not verify.verify_hardware(config, lambda c: ScriptedSource(c, **kwargs))
    assert message in capsys.readouterr().out


@pytest.mark.parametrize(
    "error",
    [
        FileNotFoundError("no such command"),
        subprocess.TimeoutExpired("vcgencmd", 10),
        subprocess.CalledProcessError(1, "dpkg-query"),
    ],
)
def test_output_of_failing_command(monkeypatch, error):
    def fail(*args, **kwargs):
        assert kwargs["timeout"] > 0
        raise error

    monkeypatch.setattr(verify.subprocess, "run", fail)
    assert verify._output("x").startswith("unavailable")


def test_check_camera_passes_with_the_real_source_class(picam, camera_config):
    assert all(status == "PASS" for status, _ in verify.check_camera(CameraSource(camera_config)))
