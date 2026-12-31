"""Edge program. For now it reads camera frames and opens the enabled parts; detection comes in M3.

Exit codes: 0 normal stop, 1 hardware check failed, 2 bad configuration, 3 camera problem.
"""

import argparse
import logging
import signal
import sys
import threading
import time
from pathlib import Path

from config import ConfigError, load_config
from parts import Parts
from verify import verify_hardware
from vision.camera import CameraSource
from vision.frames import EXIT_CAMERA, CameraError, FrameSource

log = logging.getLogger("edge")

EXIT_OK, EXIT_CHECK_FAILED, EXIT_CONFIG = 0, 1, 2


def run(source: FrameSource, stop: threading.Event, summary_interval_s: float) -> int:
    """Reads frames until stop is set. Always closes the source."""
    try:
        source.open()
        log.info("camera started")
        started = time.monotonic()
        frames = skipped = 0
        while not stop.is_set():
            frame = source.read()
            frames += 1
            skipped += frame.skipped
            elapsed = time.monotonic() - started
            if elapsed >= summary_interval_s:
                age_ms = (frame.t_received_ns - frame.t_sensor_ns) / 1e6
                # A read rate, not FPS: no detector runs yet.
                log.info("read rate %.1f/s, skipped %d, frame age %.0f ms", frames / elapsed, skipped, age_ms)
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
    parts = Parts(config)
    try:
        parts.open()
        return run(CameraSource(config.camera), stop, config.log.summary_interval_s)
    finally:
        parts.close()


if __name__ == "__main__":
    sys.exit(main())
