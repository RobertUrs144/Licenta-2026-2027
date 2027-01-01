"""Short recordings and sounds through arecord and aplay: hardware tests and fixed prompts.

Not for calls: the streaming audio library is chosen in M1b. Nothing is written to disk.
"""

import logging
import subprocess
import time
from pathlib import Path

import numpy as np

from config import AudioConfig

log = logging.getLogger(__name__)

RATE = 48_000
CHANNELS = 2
MARGIN_S = 5  # chosen: extra time before a hanging command is killed
FULL_SCALE = 2**31 - 1
MESSAGE_MAX_S = 10  # chosen: a spoken message lasts at most 6 s


class AudioError(Exception):
    pass


def _run(program: str, config: AudioConfig, seconds: float, *extra: str, data: bytes | None = None) -> bytes:
    command = [program, "-q", "-D", config.device, "-t", "raw", "-f", "S32_LE"]
    command += ["-r", str(RATE), "-c", str(CHANNELS), *extra]
    try:
        done = subprocess.run(command, input=data, capture_output=True, timeout=seconds + MARGIN_S)
    except subprocess.TimeoutExpired:
        raise AudioError(f"{program} did not finish in time") from None
    except OSError as e:
        raise AudioError(f"cannot start {program}: {e}") from e
    if done.returncode != 0:
        message = done.stderr.decode(errors="replace").strip()
        raise AudioError(f"{program} failed: {message or done.returncode}")
    return done.stdout


def record(config: AudioConfig, seconds: int) -> np.ndarray:
    """Returns int32 samples of shape (frames, 2)."""
    data = _run("arecord", config, seconds, "-d", str(seconds))
    expected = seconds * RATE * CHANNELS * 4
    if len(data) < expected:
        raise AudioError(f"arecord returned {len(data)} of {expected} bytes")
    return np.frombuffer(data[:expected], "<i4").reshape(-1, CHANNELS)


def play(config: AudioConfig, samples: np.ndarray) -> None:
    """Plays mono int32 samples on both channels and waits until they have ended."""
    data = np.repeat(samples.astype("<i4"), CHANNELS).tobytes()
    _run("aplay", config, len(samples) / RATE, data=data)


def tone(seconds: float, frequency: float = 440, level: float = 0.1) -> np.ndarray:
    t = np.arange(round(seconds * RATE)) / RATE
    return (np.sin(2 * np.pi * frequency * t) * level * FULL_SCALE).astype(np.int32)


def peaks(samples: np.ndarray) -> list[float]:
    """Loudest sample of each channel around its average, from 0 to 1."""
    centred = samples - samples.mean(axis=0)
    return [float(p) / FULL_SCALE for p in np.abs(centred).max(axis=0)]


def check(config: AudioConfig) -> None:
    """Raises AudioError if the sound card is missing or the microphone sends nothing."""
    play(config, np.zeros(RATE // 10, np.int32))
    if max(peaks(record(config, 1))) == 0:
        raise AudioError("the microphone sends no signal")


class Speaker:
    """Plays one WAV file at a time without waiting for its end."""

    def __init__(self, config: AudioConfig):
        self._config = config
        self._process: subprocess.Popen | None = None
        self._end = 0.0
        self.failed = False  # a sound could not be played to its end

    def play(self, path: Path) -> bool:
        """Returns False if it cannot start. Tried even if the check at the start failed: that check
        also fails when only the microphone is broken."""
        self.stop()
        if not self._config.enabled or not path.exists():
            return False
        try:
            self._process = subprocess.Popen(
                ["aplay", "-q", "-D", self._config.device, str(path)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except OSError as e:
            log.error("cannot start aplay: %s", e)
            self.failed = True
            return False
        self._end = time.monotonic() + MESSAGE_MAX_S
        return True

    def playing(self) -> bool:
        if self._process is None:
            return False
        code = self._process.poll()
        if code is None and time.monotonic() > self._end:
            log.error("aplay hangs and is stopped")
            self.failed = True
            self.stop()
            return False
        if code:
            log.error("aplay failed with code %d", code)
            self.failed = True
        if code is not None:
            self._process = None
        return self._process is not None

    def stop(self) -> None:
        process, self._process = self._process, None
        if process and process.poll() is None:
            process.kill()
            try:
                process.wait(1)
            except subprocess.TimeoutExpired:  # stuck in the driver; waiting would block the check-in
                log.error("aplay cannot be stopped")
                self.failed = True
