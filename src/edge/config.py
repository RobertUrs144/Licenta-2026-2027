"""Settings read from a TOML file. Unknown, missing or invalid keys are errors."""

import tomllib
from dataclasses import dataclass, fields
from pathlib import Path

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
class Config:
    camera: CameraConfig
    log: LogConfig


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
        if isinstance(value, bool) or not isinstance(value, allowed):
            raise ConfigError(f"{name}.{key} must be of type {kind.__name__}")
        # Written this way round so that nan is rejected too.
        if kind is not str and not 0 < value < float("inf"):
            raise ConfigError(f"{name}.{key} must be a positive number")
    return cls(**values)


def load_config(path: Path) -> Config:
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as e:
        raise ConfigError(f"cannot read {path}: {e}") from e
    for name in data.keys() - {"camera", "log"}:
        raise ConfigError(f"unknown key {name}")
    config = Config(_section(CameraConfig, "camera", data), _section(LogConfig, "log", data))
    if config.log.level not in LOG_LEVELS:
        raise ConfigError(f"log.level must be one of {', '.join(LOG_LEVELS)}")
    return config
