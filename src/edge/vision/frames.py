"""The contract between a source of frames and whatever processes them."""

from dataclasses import dataclass
from typing import Protocol

import numpy as np

EXIT_CAMERA = 3  # exit code of the program for every camera problem


class CameraError(Exception):
    """The camera cannot be used (missing, busy or wrongly configured)."""


class CameraLost(CameraError):
    """The camera stopped delivering frames. The source is closed; do not read it again."""


@dataclass(frozen=True, slots=True, eq=False)
class Frame:
    seq: int  # frames delivered by this source, from 0, without gaps
    image: np.ndarray  # uint8, (height, width, 3), BGR, owned copy
    t_sensor_ns: int  # sensor timestamp, same clock as time.monotonic_ns()
    t_received_ns: int  # time.monotonic_ns() when the frame was handed over
    skipped: int  # camera frames missed since the previous delivered frame


class FrameSource(Protocol):
    def open(self) -> None: ...
    def read(self) -> Frame: ...  # raises CameraLost after a timeout
    def close(self) -> None: ...  # safe to call twice
