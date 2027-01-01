"""Writes an event file and a video clip for every fall. Format: adr/shared/event-and-clip-formats.md.

Recent frames stay in memory only. They reach the disk after a fall, encoded in a second thread,
so that neither the alarm nor the detection waits for the clip.
"""

import contextlib
import json
import logging
import os
import queue
import threading
import time
import uuid
from collections import deque
from datetime import UTC, datetime, timedelta
from fractions import Fraction
from pathlib import Path

import numpy as np

from vision.fall import Fall
from vision.frames import Frame

log = logging.getLogger(__name__)

SCHEMA = 1
BEFORE_S = AFTER_S = 10.0
CLIP_FPS = 10  # chosen
KEEP_S = 30.0  # chosen: a complete clip for alarms up to 20 s after the drop, about 276 MB
CLOSE_LIMIT_S = 30  # chosen: how long close() waits for clips that are still being encoded

Clip = list[tuple[float, np.ndarray]]  # time in seconds and BGR image


def write_clip(path: Path, frames: Clip) -> None:
    """H.264 in MP4 with the real frame times. The file gets its name only when it is complete."""
    import av

    part = path.with_suffix(".part")
    height, width = frames[0][1].shape[:2]
    try:
        with av.open(str(part), "w", format="mp4", options={"movflags": "faststart"}) as container:
            stream = container.add_stream("libx264", rate=CLIP_FPS, options={"preset": "veryfast"})
            stream.width, stream.height, stream.pix_fmt = width, height, "yuv420p"
            stream.codec_context.thread_count = 1  # leaves the other cores to the detector
            stream.codec_context.time_base = Fraction(1, 1000)
            for t, image in frames:
                picture = av.VideoFrame.from_ndarray(image, format="bgr24")
                picture.pts, picture.time_base = round((t - frames[0][0]) * 1000), Fraction(1, 1000)
                container.mux(stream.encode(picture))
            container.mux(stream.encode())
        _finish(part, path)
    finally:
        part.unlink(missing_ok=True)


def _finish(part: Path, path: Path) -> None:
    """Gives a file its final name only after its content is really on the disk."""
    _sync(part)
    part.rename(path)
    _sync(path.parent)


def _sync(path: Path) -> None:
    handle = os.open(path, os.O_RDONLY)
    try:
        os.fsync(handle)
    finally:
        os.close(handle)


def _utc(t: float) -> str:
    """Time of day of a moment on the monotonic clock."""
    moment = datetime.now(UTC) - timedelta(seconds=time.monotonic() - t)
    return moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def new_event(fall: Fall) -> dict:
    return {
        "schema": SCHEMA,
        "id": str(uuid.uuid4()),
        "type": "fall",
        "fall_at": _utc(fall.t_drop),
        "detected_at": _utc(fall.t_alarm),
    }


def write_outcome(folder: Path, event_id: str, outcome: dict) -> None:
    """Replaces <id>.outcome.json in one step."""
    part = folder / f"{event_id}.outcome.new"
    try:
        part.write_text(json.dumps(outcome), encoding="utf-8")
        _finish(part, folder / f"{event_id}.outcome.json")
    finally:
        with contextlib.suppress(OSError):
            part.unlink(missing_ok=True)


class EventRecorder:
    """Call add() for every frame and fall() for every fall, both from the frame loop."""

    def __init__(self, folder: Path):
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)  # clips show people
        self._folder = folder
        for leftover in folder.glob("*.part"):  # from a power cut
            leftover.unlink()
        self._recent: deque[tuple[float, np.ndarray]] = deque()
        self._next_t = 0.0  # when the next frame is kept
        self._waiting: list[tuple[str, float]] = []  # event id and time of the drop
        self._jobs: queue.Queue[tuple[str, Clip] | None] = queue.Queue()
        self._thread = threading.Thread(target=self._encode, name="clips", daemon=True)
        self._thread.start()

    def add(self, frame: Frame) -> None:
        t = frame.t_sensor_ns / 1e9
        if t >= self._next_t:
            self._recent.append((t, frame.image))
            # Steps of a fixed grid give CLIP_FPS on average at any camera rate. After a gap it restarts.
            self._next_t = max(self._next_t + 1 / CLIP_FPS, t)
        while self._waiting and t >= self._waiting[0][1] + AFTER_S:
            self._hand_over(*self._waiting.pop(0))
        while self._recent and t - self._recent[0][0] > KEEP_S:
            self._recent.popleft()

    def fall(self, fall: Fall) -> str | None:
        """Stores a new event and plans its clip. Returns the event id, None if storing failed."""
        event = new_event(fall)
        return event["id"] if self.store(event, fall.t_drop) else None

    def store(self, event: dict, t_drop: float) -> bool:
        part = self._folder / f"{event['id']}.json.part"
        try:
            part.write_text(json.dumps(event), encoding="utf-8")
            _finish(part, self._folder / f"{event['id']}.json")
        except OSError:
            log.exception("the event could not be stored")
            with contextlib.suppress(OSError):  # a read-only disk refuses this as well
                part.unlink(missing_ok=True)
            return False
        self._waiting.append((event["id"], t_drop))
        return True

    def close(self) -> None:
        """Writes unfinished clips with the frames there are. Safe to call twice."""
        for event_id, t_drop in self._waiting:
            self._hand_over(event_id, t_drop)
        self._waiting.clear()
        self._recent.clear()
        self._jobs.put(None)
        self._thread.join(CLOSE_LIMIT_S)
        if self._thread.is_alive():
            log.error("a clip was not finished in time and is lost")

    def _hand_over(self, event_id: str, t_drop: float) -> None:
        frames = [f for f in self._recent if t_drop - BEFORE_S <= f[0] <= t_drop + AFTER_S]
        if frames:
            self._jobs.put((event_id, frames))
        else:
            log.error("no frames left for the clip of event %s", event_id)

    def _encode(self) -> None:
        try:
            # Lower priority than the detector. On Linux this applies to this thread only.
            os.setpriority(os.PRIO_PROCESS, threading.get_native_id(), 10)
        except OSError as e:
            log.warning("clips are encoded at normal priority: %s", e)
        while job := self._jobs.get():
            event_id, frames = job
            started = time.monotonic()
            try:
                write_clip(self._folder / f"{event_id}.mp4", frames)
                log.info("clip %s written in %.1f s", event_id, time.monotonic() - started)
            except Exception:
                log.exception("the clip of event %s could not be written", event_id)
            del job, frames  # frees the images while waiting for the next fall
