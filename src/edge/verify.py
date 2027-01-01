"""Functional hardware check. Its output is not a thesis measurement."""

import platform
import subprocess
import sys
from collections.abc import Callable, Iterator
from importlib import metadata

import numpy as np

from config import Config
from parts import Parts
from vision.camera import CameraSource
from vision.frames import CameraError

DEBIAN = "13"
PYTHON = "3.13.5"
APT_PACKAGES = (
    "python3-picamera2",
    "python3-libcamera",
    "python3-numpy",
    "python3-av",
    "python3-gpiozero",
    "python3-lgpio",
    "python3-smbus2",
    "alsa-utils",
    "python3-requests",
)
PIP_PACKAGES = ("aiortc", "av", "onnxruntime", "ncnn", "opencv-python-headless")
# Chosen limits for this check, not measured values.
FRAMES = 60
MAX_AGE_NS = 1_000_000_000
CROP_TOLERANCE = 0.01

Result = tuple[str, str]  # status (PASS, FAIL, WARN, INFO or SKIP) and text


def _output(*command: str) -> str:
    try:
        return subprocess.run(command, capture_output=True, text=True, timeout=10, check=True).stdout.strip()
    except (OSError, subprocess.SubprocessError) as e:
        return f"unavailable ({e})"


def check_platform() -> Iterator[Result]:
    try:
        release = platform.freedesktop_os_release()
    except OSError:
        release = {}
    debian, python = release.get("VERSION_ID", "unknown"), platform.python_version()
    yield ("PASS" if debian == DEBIAN else "FAIL"), f"Debian {debian} (expected {DEBIAN})"
    yield ("PASS" if python == PYTHON else "FAIL"), f"Python {python} (expected {PYTHON})"
    yield "INFO", f"kernel {platform.release()}, {sys.executable}"
    yield "INFO", f"numpy {np.__version__} from {np.__file__}"
    for package in APT_PACKAGES:
        yield "INFO", f"{package} {_output('dpkg-query', '-W', '-f=${Version}', package)}"
    for package in PIP_PACKAGES:
        try:
            yield "INFO", f"{package} {metadata.version(package)} (Python package)"
        except metadata.PackageNotFoundError:
            yield "FAIL", f"{package} is not installed in this Python environment"


def check_frames(source: CameraSource) -> Iterator[Result]:
    """Reads frames from an open camera and checks their content, timing and field of view."""
    c = source.config
    shape, previous, problems = (c.height, c.width, 3), None, set()
    for _ in range(FRAMES):
        frame = source.read()
        if frame.image.shape != shape or frame.image.dtype != np.uint8:
            problems.add(f"image is {frame.image.shape} {frame.image.dtype}, expected {shape} uint8")
        if previous is not None and frame.t_sensor_ns <= previous:
            problems.add("sensor timestamps do not increase")
        if not 0 <= frame.t_received_ns - frame.t_sensor_ns < MAX_AGE_NS:
            problems.add("frame age is not between 0 and 1 s")
        previous = frame.t_sensor_ns
    yield ("FAIL" if problems else "PASS"), "; ".join(sorted(problems)) or f"{FRAMES} frames, {shape} uint8"

    crop, full = source.metadata.get("ScalerCrop"), source.full_view_size
    if not crop or not full:
        yield "FAIL", "the camera does not report its field of view"
        return
    seen = all(used >= total * (1 - CROP_TOLERANCE) for used, total in zip(crop[2:], full, strict=True))
    yield ("PASS" if seen else "FAIL"), f"field of view {crop[2]}x{crop[3]} of {full[0]}x{full[1]}"


def check_camera(source: CameraSource) -> Iterator[Result]:
    c = source.config
    try:
        source.open()
        yield "PASS", f"camera {c.model} opened, sensor mode {c.sensor_width}x{c.sensor_height}"
        yield from check_frames(source)
        source.close()
        source.open()
        source.read()
        yield "PASS", "camera closed and reopened"
    except CameraError as e:
        yield "FAIL", str(e)
    finally:
        source.close()


def check_parts(parts: Parts) -> Iterator[Result]:
    try:
        parts.open()
        for name in parts.NAMES:
            if not parts.enabled(name):
                yield "SKIP", f"{name}: disabled in config.toml"
            elif name in parts.failed:
                yield "FAIL", f"{name}: {parts.failed[name]}"
            else:
                yield "PASS", f"{name}: opened (only try_part.py shows that it is wired correctly)"
    finally:
        parts.close()


def check_power() -> Iterator[Result]:
    flags = _output("vcgencmd", "get_throttled").removeprefix("throttled=")
    yield ("PASS" if flags == "0x0" else "WARN"), f"throttling and undervoltage flags: {flags}"


def verify_hardware(config: Config, make_source: Callable = CameraSource) -> bool:
    """Prints one line per check and returns True if none failed."""
    ok = True
    for check in (
        check_platform(),
        check_camera(make_source(config.camera)),
        check_parts(Parts(config)),
        check_power(),
    ):
        for status, text in check:
            print(f"{status}  {text}", flush=True)
            ok = ok and status != "FAIL"
    print("Result:", "OK" if ok else "FAILED")
    return ok
