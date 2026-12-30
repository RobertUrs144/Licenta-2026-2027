"""Frames from the Raspberry Pi camera through Picamera2."""

import logging
import time

from config import CameraConfig
from vision.frames import EXIT_CAMERA, CameraError, CameraLost, Frame
from watchdog import time_limit

log = logging.getLogger(__name__)

# Chosen limits, not measured values.
OPEN_LIMIT_S = 15
CLOSE_LIMIT_S = 10


class CameraSource:
    """Delivers the newest frame; older ones are dropped by Picamera2 and counted here.

    Use it from one thread only.
    """

    def __init__(self, config: CameraConfig):
        self.config = config
        self.metadata: dict = {}  # libcamera metadata of the last frame
        self._period_ns = round(1e9 / config.fps)
        self._cam = None
        self._seq = 0
        self._last_sensor_ns: int | None = None

    @property
    def full_view_size(self) -> tuple[int, int] | None:
        """Size of the sensor area that can produce an image."""
        areas = self._cam.camera_properties.get("PixelArrayActiveAreas") if self._cam else None
        return areas[0][2:] if areas else None

    def open(self) -> None:
        self.metadata = {}
        self._seq = 0
        self._last_sensor_ns = None
        try:
            with time_limit(OPEN_LIMIT_S, "starting the camera", EXIT_CAMERA):
                self._start()
        except CameraError:
            self.close()
            raise
        except Exception as e:  # Picamera2 raises several types when busy or misconfigured
            self.close()
            raise CameraError(f"cannot start the camera (is another program using it?): {e}") from e

    def _start(self) -> None:
        # Imported here so that this module also loads on a PC without Picamera2.
        from picamera2 import Picamera2

        c = self.config
        models = [info["Model"] for info in Picamera2.global_camera_info()]
        if c.model not in models:
            raise CameraError(f"camera {c.model} not found (detected: {', '.join(models) or 'none'})")
        period_us = round(1e6 / c.fps)
        self._cam = Picamera2(models.index(c.model))
        self._cam.configure(
            self._cam.create_video_configuration(
                # In Picamera2, "RGB888" means B, G, R byte order in memory.
                main={"size": (c.width, c.height), "format": "RGB888"},
                raw=None,
                sensor={"output_size": (c.sensor_width, c.sensor_height), "bit_depth": 10},
                controls={"FrameDurationLimits": (period_us, period_us)},
                queue=True,
            )
        )
        applied = self._cam.camera_configuration()
        self._require("sensor mode", applied["sensor"]["output_size"], (c.sensor_width, c.sensor_height))
        self._require("frame size", applied["main"]["size"], (c.width, c.height))
        self._cam.start()

    @staticmethod
    def _require(what: str, got, wanted: tuple[int, int]) -> None:
        if tuple(got) != wanted:
            raise CameraError(f"the camera applied {what} {tuple(got)} instead of {wanted}")

    def read(self) -> Frame:
        if self._cam is None:
            raise CameraLost("the camera is not open")
        first = self._last_sensor_ns is None
        timeout = self.config.first_frame_timeout_s if first else self.config.read_timeout_s
        try:
            job = self._cam.capture_request(wait=False)
            request = self._cam.wait(job, timeout=timeout)
            try:
                image = request.make_array("main")  # already a copy
                metadata = request.get_metadata()
                sensor_ns = metadata["SensorTimestamp"]
            finally:
                request.release()
        except TimeoutError:
            # A late frame would go to the abandoned job, so this source is finished.
            # Logged before closing, because closing may hang as well.
            message = f"no frame from the camera within {timeout} s"
            log.error("%s", message)
            self._shut_down(cancel_jobs=True)
            raise CameraLost(message) from None
        except Exception as e:
            log.error("reading the camera failed: %r", e)
            self._shut_down(cancel_jobs=True)
            raise CameraLost(f"reading the camera failed: {e!r}") from e

        skipped = 0
        if not first:
            skipped = max(0, round((sensor_ns - self._last_sensor_ns) / self._period_ns) - 1)
        frame = Frame(self._seq, image, sensor_ns, time.monotonic_ns(), skipped)
        self.metadata = metadata
        self._last_sensor_ns = sensor_ns
        self._seq += 1
        return frame

    def close(self) -> None:
        self._shut_down()

    def _shut_down(self, cancel_jobs: bool = False) -> None:
        cam, self._cam = self._cam, None
        if cam is None:
            return
        with time_limit(CLOSE_LIMIT_S, "closing the camera", EXIT_CAMERA):
            if cancel_jobs:
                try:
                    cam.cancel_all_and_flush()
                except Exception:
                    log.exception("cancelling camera jobs failed")
            try:
                cam.close()
                log.info("camera closed")
            except Exception:
                log.exception("closing the camera failed")
