"""Edge program: reads camera frames, detects falls and stores them as events with a clip.

Exit codes: 0 normal stop, 1 hardware check failed, 2 bad configuration or model,
3 camera problem, 4 unexpected error, for example in the detector.
"""

import argparse
import logging
import signal
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

import cv2

from config import Config, ConfigError, load_config
from events import EventRecorder
from parts import Parts
from uploader import Uploader, read_key
from verify import verify_hardware
from vision.camera import CameraSource
from vision.detector import BACKENDS, INPUT_SIZES, Detector, model_folder
from vision.fall import FallRule
from vision.frames import EXIT_CAMERA, CameraError, Frame, FrameSource

log = logging.getLogger("edge")

EXIT_OK, EXIT_CHECK_FAILED, EXIT_CONFIG, EXIT_UNEXPECTED = 0, 1, 2, 4
ROOT = Path(__file__).resolve().parents[2]


class FallWatch:
    """Detector, fall rule and event recorder for the frame loop."""

    def __init__(self, config: Config):
        cv2.setNumThreads(1)  # as in the M2 benchmark; the detector has its own threads
        d = config.detection
        folder = model_folder(ROOT / d.models, d.runtime, d.size)
        backend = BACKENDS[d.runtime](folder, d.threads)
        self._detector = Detector(backend, INPUT_SIZES[d.size], config.fall.conf, d.iou)
        self._rule = FallRule(config.fall)
        self._recorder = EventRecorder(ROOT / d.events)
        self._uploader = _start_uploader(config)

    def process(self, frame: Frame) -> None:
        people = self._detector.detect(frame.image)
        self._recorder.add(frame)
        if fall := self._rule.update(frame.t_sensor_ns / 1e9, people):
            # The answer to a fall (voice question, buzzer, caregiver) comes in M5.
            log.warning("FALL detected")  # before anything is written, because the disk may be slow
            log.info("stored as event %s", self._recorder.fall(fall))
            if self._uploader:
                self._uploader.wake()
        if self._uploader:
            self._uploader.frame_processed()

    def close(self) -> None:
        self._recorder.close()
        if self._uploader:
            self._uploader.close()


def _start_uploader(config: Config) -> Uploader | None:
    """Without the server the falls are still detected and stored, so an error here only warns."""
    if not config.server.enabled:
        return None
    try:
        key = read_key(Path(config.server.key_file).expanduser())
        uploader = Uploader(ROOT / config.detection.events, config.server.url, key)
    except (OSError, ValueError) as e:
        log.error("falls are not sent to the server: %s", e)
        return None
    uploader.start()
    return uploader


def run(
    source: FrameSource,
    stop: threading.Event,
    summary_interval_s: float,
    process: Callable[[Frame], None] | None = None,
) -> int:
    """Reads and processes frames until stop is set. Always closes the source."""
    try:
        source.open()
        log.info("camera started")
        started = time.monotonic()
        frames = skipped = 0
        while not stop.is_set():
            frame = source.read()
            if process:
                process(frame)
            frames += 1
            skipped += frame.skipped
            elapsed = time.monotonic() - started
            if elapsed >= summary_interval_s:
                age_ms = (frame.t_received_ns - frame.t_sensor_ns) / 1e6
                # An average for the log. The FPS of the thesis is counted per 1 s window by eval/scripts.
                name = "mean FPS" if process else "read rate per s"
                log.info("%s %.1f, skipped %d, frame age %.0f ms", name, frames / elapsed, skipped, age_ms)
                started = time.monotonic()
                frames = skipped = 0
        log.info("stop requested")
        return EXIT_OK
    except CameraError as e:
        log.error("%s", e)
        return EXIT_CAMERA
    finally:
        source.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--config", type=Path, default=Path(__file__).with_name("config.toml"))
    parser.add_argument("--verify-hardware", action="store_true", help="check the hardware and exit")
    args = parser.parse_args(argv)
    try:
        config = load_config(args.config)
    except ConfigError as e:
        print(f"configuration error: {e}", file=sys.stderr)
        return EXIT_CONFIG
    logging.basicConfig(level=config.log.level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    if args.verify_hardware:
        return EXIT_OK if verify_hardware(config) else EXIT_CHECK_FAILED

    stop = threading.Event()
    # SIGHUP: the terminal was closed.
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, lambda *_: stop.set())
    parts, watch = Parts(config), None
    try:
        parts.open()
        if config.detection.enabled:
            try:
                watch = FallWatch(config)
            except (OSError, RuntimeError, ValueError) as e:
                log.error("the detector cannot start: %s", e)
                return EXIT_CONFIG
        process = watch.process if watch else None
        return run(CameraSource(config.camera), stop, config.log.summary_interval_s, process)
    except Exception:
        log.exception("unexpected error")
        return EXIT_UNEXPECTED
    finally:
        parts.close()  # first: the LED must not show green while a last clip is being written
        if watch:
            watch.close()


if __name__ == "__main__":
    sys.exit(main())
