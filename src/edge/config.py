"""Settings read from a TOML file. Unknown, missing or invalid keys are errors."""

import tomllib
from dataclasses import dataclass, fields
from pathlib import Path

from vision.detector import INPUT_SIZES
from vision.fall import FallParams

# Chosen limits for servo pulses, not datasheet values. config.toml can only narrow them.
SERVO_MIN_US, SERVO_MAX_US = 1000, 2000
# GPIO 0-3: HAT ID and I2C. 16: amplifier on/off, 18-21: I2S audio.
FREE_PINS = set(range(4, 28)) - {16, 18, 19, 20, 21}
LANGUAGES = ("ro", "en")
LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR")


class ConfigError(Exception):
    pass


@dataclass(frozen=True, slots=True)
class CameraConfig:
    model: str
    sensor_width: int
    sensor_height: int
    width: int
    height: int
    fps: int
    first_frame_timeout_s: float
    read_timeout_s: float


@dataclass(frozen=True, slots=True)
class LogConfig:
    level: str
    summary_interval_s: float


@dataclass(frozen=True, slots=True)
class ButtonConfig:
    enabled: bool
    pin: int


@dataclass(frozen=True, slots=True)
class LedConfig:
    enabled: bool
    red_pin: int
    green_pin: int
    active_high: bool


@dataclass(frozen=True, slots=True)
class AudioConfig:
    enabled: bool
    device: str


@dataclass(frozen=True, slots=True)
class PanTiltConfig:
    enabled: bool
    i2c_bus: int
    address: int
    pan_min_us: int
    pan_max_us: int
    tilt_min_us: int
    tilt_max_us: int


@dataclass(frozen=True, slots=True)
class DetectionConfig:
    enabled: bool
    models: str
    runtime: str
    size: int
    threads: int
    iou: float
    events: str


@dataclass(frozen=True, slots=True)
class CheckInConfig:
    language: str
    prompts: str


@dataclass(frozen=True, slots=True)
class ServerConfig:
    enabled: bool
    url: str
    key_file: str


@dataclass(frozen=True, slots=True)
class Config:
    camera: CameraConfig
    log: LogConfig
    button: ButtonConfig
    led: LedConfig
    audio: AudioConfig
    pan_tilt: PanTiltConfig
    detection: DetectionConfig
    fall: FallParams
    checkin: CheckInConfig
    server: ServerConfig


def _section(cls, name: str, data: dict):
    values = data.get(name)
    if not isinstance(values, dict):
        raise ConfigError(f"section [{name}] is missing")
    known = {f.name: f.type for f in fields(cls)}
    for key in values.keys() - known.keys():
        raise ConfigError(f"unknown key {name}.{key}")
    for key, kind in known.items():
        if key not in values:
            raise ConfigError(f"missing key {name}.{key}")
        value = values[key]
        # bool is a subclass of int, and TOML may write 5.0 as 5.
        allowed = (int, float) if kind is float else kind
        if isinstance(value, bool) != (kind is bool) or not isinstance(value, allowed):
            raise ConfigError(f"{name}.{key} must be of type {kind.__name__}")
        # Written this way round so that nan is rejected too.
        if kind in (int, float) and not 0 < value < float("inf"):
            raise ConfigError(f"{name}.{key} must be a positive number")
    return cls(**values)


def _check_parts(config: Config) -> None:
    pins = {
        "button.pin": config.button.pin,
        "led.red_pin": config.led.red_pin,
        "led.green_pin": config.led.green_pin,
    }
    for key, pin in pins.items():
        if pin not in FREE_PINS:
            raise ConfigError(f"{key} must be a free GPIO, not {pin}")
    if len(set(pins.values())) < len(pins):
        raise ConfigError(f"{', '.join(pins)} must be different pins")
    p = config.pan_tilt
    for axis, low, high in (("pan", p.pan_min_us, p.pan_max_us), ("tilt", p.tilt_min_us, p.tilt_max_us)):
        if not SERVO_MIN_US <= low < high <= SERVO_MAX_US:
            raise ConfigError(f"pan_tilt.{axis} limits must rise within {SERVO_MIN_US}-{SERVO_MAX_US} us")


def load_config(path: Path) -> Config:
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as e:
        raise ConfigError(f"cannot read {path}: {e}") from e
    sections = {f.name: f.type for f in fields(Config)}
    for name in data.keys() - sections.keys():
        raise ConfigError(f"unknown key {name}")
    config = Config(**{name: _section(cls, name, data) for name, cls in sections.items()})
    if config.log.level not in LOG_LEVELS:
        raise ConfigError(f"log.level must be one of {', '.join(LOG_LEVELS)}")
    _check_parts(config)
    if config.checkin.language not in LANGUAGES:
        raise ConfigError(f"checkin.language must be one of {', '.join(LANGUAGES)}")
    if config.detection.iou > 1 or config.fall.conf > 1:
        raise ConfigError("detection.iou and fall.conf must not be above 1")
    if config.detection.runtime not in ("onnx", "ncnn") or config.detection.size not in INPUT_SIZES:
        raise ConfigError(f"detection: runtime must be onnx or ncnn, size one of {list(INPUT_SIZES)}")
    return config
