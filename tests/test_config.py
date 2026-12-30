import re

import pytest
from conftest import SHIPPED_CONFIG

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
        (SHIPPED + "[audio]\n", "unknown key audio"),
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
