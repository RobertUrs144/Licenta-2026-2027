import dataclasses
import json
import re

import pytest
from conftest import PART_NAMES, SHIPPED_CONFIG

from config import ConfigError, load_config

SHIPPED = SHIPPED_CONFIG.read_text(encoding="utf-8")


def load_text(tmp_path, text):
    path = tmp_path / "config.toml"
    path.write_text(text, encoding="utf-8")
    return load_config(path)


def with_value(key, value):
    text, count = re.subn(rf"(?m)^{key} = [^#\n]*", lambda _: f"{key} = {value} ", SHIPPED)
    assert count == 1
    return text


def test_shipped_config_loads():
    config = load_config(SHIPPED_CONFIG)
    assert (config.camera.sensor_width, config.camera.sensor_height) == (1640, 1232)
    assert (config.camera.width, config.camera.height, config.camera.fps) == (640, 480, 30)
    assert config.log.level == "INFO"


def test_integer_is_accepted_for_a_float(tmp_path):
    assert load_text(tmp_path, with_value("read_timeout_s", "3")).camera.read_timeout_s == 3


@pytest.mark.parametrize(
    "key, value, message",
    [
        ("fps", "30.0", "type int"),
        ("fps", '"30"', "type int"),
        ("fps", "true", "type int"),
        ("width", "0", "positive"),
        ("height", "-480", "positive"),
        ("read_timeout_s", "true", "type float"),
        ("read_timeout_s", "0.0", "positive"),
        ("read_timeout_s", "-1", "positive"),
        ("read_timeout_s", "nan", "positive"),
        ("first_frame_timeout_s", "inf", "positive"),
        ("summary_interval_s", "-inf", "positive"),
        ("model", "5", "type str"),
        ("level", '"TRACE"', "log.level"),
        ("level", '"info"', "log.level"),
    ],
)
def test_bad_value(tmp_path, key, value, message):
    with pytest.raises(ConfigError, match=message):
        load_text(tmp_path, with_value(key, value))


@pytest.mark.parametrize(
    "text, message",
    [
        (SHIPPED.replace("fps = 30", "# no fps"), "missing key camera.fps"),
        (SHIPPED.replace("[log]", "extra = 1\n[log]"), "unknown key camera.extra"),
        (SHIPPED + "[sensor]\n", "unknown key sensor"),
        ("top = 1\n" + SHIPPED, "unknown key top"),
        (SHIPPED.split("[log]")[0], r"section \[log\] is missing"),
        ("", "is missing"),
        ("camera = 1\nlog = 2\n", r"section \[camera\] is missing"),
        ("[camera\n", "cannot read"),
    ],
)
def test_bad_structure(tmp_path, text, message):
    with pytest.raises(ConfigError, match=message):
        load_text(tmp_path, text)


@pytest.mark.parametrize("kind", ["missing", "directory", "not utf-8", "no permission"])
def test_unreadable_file(tmp_path, monkeypatch, kind):
    path = tmp_path / "config.toml"
    if kind == "directory":
        path.mkdir()
    elif kind == "not utf-8":
        path.write_bytes(b"\xff\xfe\x00")
    elif kind == "no permission":

        def denied(*args, **kwargs):
            raise PermissionError("denied")

        monkeypatch.setattr(type(path), "read_text", denied)
    with pytest.raises(ConfigError, match="cannot read"):
        load_config(path)


def with_part(section, key, value):
    pattern = rf"(?ms)(^\[{section}\].*?^{key} = )[^#\n]*"
    text, count = re.subn(pattern, lambda m: f"{m[1]}{value} ", SHIPPED, count=1)
    assert count == 1
    return text


@pytest.mark.parametrize("name", PART_NAMES)
def test_shipped_config_has_the_part_disabled(name):
    assert getattr(load_config(SHIPPED_CONFIG), name).enabled is False


BAD_PARTS = [
    *[(name, "enabled", bad, "type bool") for name in PART_NAMES for bad in ("1", '"true"')],
    ("led", "active_high", "0", "type bool"),
    ("button", "pin", "true", "type int"),
    ("button", "pin", "17.0", "type int"),
    ("button", "pin", "0", "positive"),
    ("pan_tilt", "i2c_bus", "true", "type int"),
    ("pan_tilt", "address", "false", "type int"),
    ("pan_tilt", "pan_min_us", "true", "type int"),
    ("audio", "device", "0", "type str"),
    # reserved: HAT ID, I2C, amplifier, I2S; 28 does not exist
    *[("button", "pin", str(p), "free GPIO") for p in (1, 2, 3, 16, 18, 19, 20, 21, 28)],
    ("button", "pin", "2", "free GPIO"),
    ("led", "red_pin", "18", "free GPIO"),
    ("led", "green_pin", "40", "free GPIO"),
    ("button", "pin", "23", "different pins"),
    ("checkin", "language", '"de"', "language must be"),
    ("led", "red_pin", "24", "different pins"),
    ("led", "green_pin", "17", "different pins"),
    *[
        ("pan_tilt", f"{axis}_{end}_us", value, f"{axis} limits")
        for axis in ("pan", "tilt")
        # outside the fixed limits, equal, reversed
        for end, value in (("min", "999"), ("max", "2001"), ("min", "1600"), ("min", "1700"), ("max", "1300"))
    ],
]


@pytest.mark.parametrize("section, key, value, message", BAD_PARTS)
def test_bad_part_value(tmp_path, section, key, value, message):
    with pytest.raises(ConfigError, match=message):
        load_text(tmp_path, with_part(section, key, value))


@pytest.mark.parametrize(
    "section, key, value",
    [
        ("button", "pin", "4"),
        ("button", "pin", "27"),
        ("pan_tilt", "pan_min_us", "1000"),
        ("pan_tilt", "tilt_max_us", "2000"),
        ("led", "active_high", "false"),
    ],
)
def test_part_value_at_the_edge_is_accepted(tmp_path, section, key, value):
    load_text(tmp_path, with_part(section, key, value))


@pytest.mark.parametrize("name", PART_NAMES)
def test_missing_part_section(tmp_path, name):
    text, count = re.subn(rf"(?ms)^\[{name}\].*?(?=^\[|\Z)", "", SHIPPED)
    assert count == 1
    with pytest.raises(ConfigError, match=rf"section \[{name}\] is missing"):
        load_text(tmp_path, text)


def test_fall_limits_are_the_frozen_ones():
    """Tuned on UR Fall before the local test. They change only with a new tuning and my approval."""
    folder = SHIPPED_CONFIG.parents[2] / "results" / "derived" / "m3-fall"
    (tuned,) = folder.glob("*_ur-fall_ncnn-320.json")
    limits = json.loads(tuned.read_text())["final_limits"]
    assert dataclasses.asdict(load_config(SHIPPED_CONFIG).fall) == limits


def test_shipped_config_detects():
    config = load_config(SHIPPED_CONFIG)
    assert config.detection.enabled is True
    assert (config.detection.runtime, config.detection.size) == ("ncnn", 320)


@pytest.mark.parametrize(
    "section, key, value, message",
    [
        ("detection", "runtime", '"tflite"', "runtime must be"),
        ("detection", "runtime", '"NCNN"', "runtime must be"),
        ("detection", "size", "300", "size one of"),
        ("detection", "size", "320.0", "type int"),
        ("detection", "threads", "0", "positive"),
        ("detection", "enabled", "1", "type bool"),
        ("fall", "down_ratio", "0.0", "positive"),
        ("fall", "drop_fraction", "-0.4", "positive"),
        ("fall", "drop_s", "nan", "positive"),
        ("fall", "stay_s", "inf", "positive"),
        ("fall", "settle_s", '"1"', "type float"),
        ("fall", "lost_counts", "1", "type bool"),
    ],
)
def test_bad_detection_or_fall_value(tmp_path, section, key, value, message):
    with pytest.raises(ConfigError, match=message):
        load_text(tmp_path, with_part(section, key, value))


@pytest.mark.parametrize("key", ["conf", "iou"])
def test_score_or_overlap_above_one_is_refused(tmp_path, key):
    """No score exceeds 1, so conf = 5 would silently detect nobody and never alarm."""
    section = "fall" if key == "conf" else "detection"
    with pytest.raises(ConfigError):
        load_text(tmp_path, with_part(section, key, "5.0"))


@pytest.mark.parametrize("name", ["detection", "fall"])
def test_missing_detection_section(tmp_path, name):
    text, count = re.subn(rf"(?ms)^\[{name}\].*?(?=^\[|\Z)", "", SHIPPED)
    assert count == 1
    with pytest.raises(ConfigError, match=rf"section \[{name}\] is missing"):
        load_text(tmp_path, text)
