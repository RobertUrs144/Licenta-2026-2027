"""Event files and clips: adr/shared/event-and-clip-formats.md. Tiny images, everything in tmp_path."""

import contextlib
import errno
import json
import logging
import os
import resource
import stat
import threading
import uuid
from datetime import datetime

import av
import numpy as np
import pytest

import events
from vision.fall import Fall
from vision.frames import Frame

T0 = 1000.0
IMAGE = np.zeros((16, 16, 3), np.uint8)
NOISE = np.random.default_rng(1).integers(0, 255, (64, 64, 3), np.uint8)


def frame(t, image=IMAGE):
    return Frame(0, image, round(t * 1e9), round(t * 1e9), 0)


def feed(recorder, start, end, fps=15, image=IMAGE):
    for i in range(round((end - start) * fps)):
        recorder.add(frame(start + i / fps, image))


def fall(drop, delay=2.0):
    return Fall(drop, drop + delay)


@pytest.fixture
def clips(monkeypatch):
    """Replaces the encoder: {event id: frame times}."""
    written = {}
    monkeypatch.setattr(events, "write_clip", lambda path, f: written.update({path.stem: [t for t, _ in f]}))
    return written


@contextlib.contextmanager
def file_size_limit(limit):
    """The kernel refuses to grow any file beyond limit, like a disk that fills up."""
    old = resource.getrlimit(resource.RLIMIT_FSIZE)
    resource.setrlimit(resource.RLIMIT_FSIZE, (limit, old[1]))
    try:
        yield
    finally:
        resource.setrlimit(resource.RLIMIT_FSIZE, old)


def test_event_is_written_at_once_and_never_changed(tmp_path):
    recorder = events.EventRecorder(tmp_path / "events")
    now = events.time.monotonic()
    feed(recorder, now - 3, now)
    assert os.listdir(tmp_path / "events") == []  # nothing on disk without an alarm
    event_id = recorder.fall(Fall(now - 2, now))
    path = tmp_path / "events" / f"{event_id}.json"
    before, mtime = path.read_bytes(), path.stat().st_mtime_ns
    assert os.listdir(path.parent) == [path.name]
    event = json.loads(before)
    assert set(event) == {"schema", "id", "type", "fall_at", "detected_at"}
    assert (event["schema"], event["id"], event["type"]) == (1, event_id, "fall")
    assert uuid.UUID(event_id).version == 4
    assert event["fall_at"].endswith("Z") and event["detected_at"].endswith("Z")
    times = [datetime.fromisoformat(event[k]) for k in ("fall_at", "detected_at")]
    assert (times[1] - times[0]).total_seconds() == pytest.approx(2, abs=0.05)
    recorder.close()
    assert (path.read_bytes(), path.stat().st_mtime_ns) == (before, mtime)
    assert sorted(os.listdir(path.parent)) == [f"{event_id}.json", f"{event_id}.mp4"]


@pytest.mark.parametrize("fps", [15, 22, 30])
def test_clip_covers_ten_seconds_each_side(tmp_path, clips, fps):
    recorder = events.EventRecorder(tmp_path)
    drop = T0 + 15
    feed(recorder, T0, drop + 2, fps)
    event_id = recorder.fall(fall(drop))
    feed(recorder, drop + 2, drop + 13, fps)
    recorder.close()
    times = clips[event_id]
    assert drop - 10 <= times[0] < drop - 9.85
    assert drop + 9.85 < times[-1] <= drop + 10
    assert 199 <= len(times) <= 202
    assert max(np.diff(times)) < 0.15


def test_clip_is_written_ten_seconds_after_the_drop_without_close(tmp_path, monkeypatch):
    done = threading.Event()
    monkeypatch.setattr(events, "write_clip", lambda *_: done.set())
    recorder = events.EventRecorder(tmp_path)
    feed(recorder, T0, T0 + 12)
    recorder.fall(fall(T0 + 10))
    feed(recorder, T0 + 12, T0 + 19.9)
    assert recorder._jobs.empty() and not done.is_set()
    recorder.add(frame(T0 + 20))
    assert done.wait(2)
    recorder.close()


def test_clip_is_shorter_at_the_start_and_on_close(tmp_path, clips):
    recorder = events.EventRecorder(tmp_path)
    feed(recorder, T0, T0 + 5)
    event_id = recorder.fall(fall(T0 + 3))
    recorder.close()
    assert clips[event_id][0] == pytest.approx(T0)
    assert T0 + 4.8 < clips[event_id][-1] < T0 + 5


def test_second_fall_before_the_first_clip_is_done(tmp_path, clips):
    recorder = events.EventRecorder(tmp_path)
    feed(recorder, T0, T0 + 17)
    first = recorder.fall(fall(T0 + 15))
    feed(recorder, T0 + 17, T0 + 21)
    second = recorder.fall(fall(T0 + 19))
    feed(recorder, T0 + 21, T0 + 31)
    recorder.close()
    assert len(clips) == 2
    for event_id, drop in ((first, T0 + 15), (second, T0 + 19)):
        assert clips[event_id][0] == pytest.approx(drop - 10, abs=0.15)
        assert clips[event_id][-1] == pytest.approx(drop + 10, abs=0.15)


def test_late_alarm_still_gets_ten_seconds_before_the_drop(tmp_path, clips):
    """The rule has no upper limit on alarm minus drop (a flickering posture delays it)."""
    recorder = events.EventRecorder(tmp_path)
    drop = T0 + 15
    feed(recorder, T0, drop + 14)
    event_id = recorder.fall(fall(drop, delay=14))
    feed(recorder, drop + 14, drop + 15)
    recorder.close()
    assert clips[event_id][0] == pytest.approx(drop - 10, abs=0.15)


def test_memory_is_bounded(tmp_path, clips):
    recorder = events.EventRecorder(tmp_path)
    feed(recorder, T0, T0 + 90, fps=30)
    assert len(recorder._recent) <= 302  # 30 s at 10 per second
    recorder.close()
    assert not recorder._recent and clips == {}


def test_folder_is_private_and_close_twice_is_safe(tmp_path, clips):
    recorder = events.EventRecorder(tmp_path / "events")
    assert stat.S_IMODE((tmp_path / "events").stat().st_mode) == 0o700
    feed(recorder, T0, T0 + 1)
    recorder.fall(fall(T0 + 0.5))
    recorder.close()
    recorder.close()
    assert len(clips) == 1 and not recorder._thread.is_alive()


def test_close_gives_up_on_a_hung_encoder(tmp_path, monkeypatch, caplog):
    release = threading.Event()
    monkeypatch.setattr(events, "write_clip", lambda *_: release.wait(5))
    monkeypatch.setattr(events, "CLOSE_LIMIT_S", 0.05)
    recorder = events.EventRecorder(tmp_path)
    feed(recorder, T0, T0 + 1)
    recorder.fall(fall(T0 + 0.5))
    recorder.close()
    release.set()
    assert "not finished in time" in caplog.text


def test_encoder_failure_keeps_the_event_and_the_next_clip_works(tmp_path, monkeypatch, caplog):
    written, calls = [], []

    def flaky(path, frames):
        calls.append(path)
        if len(calls) == 1:
            raise MemoryError
        written.append(path)

    monkeypatch.setattr(events, "write_clip", flaky)
    recorder = events.EventRecorder(tmp_path)
    feed(recorder, T0, T0 + 1)
    ids = [recorder.fall(fall(T0 + 0.5)), recorder.fall(fall(T0 + 0.6))]
    recorder.close()
    assert [p.stem for p in written] == ids[1:]
    assert all((tmp_path / f"{i}.json").exists() for i in ids)
    assert f"clip of event {ids[0]} could not be written" in caplog.text


@pytest.mark.parametrize("how", ["/dev/full", "half way"])
def test_full_disk_while_encoding_leaves_no_clip(tmp_path, caplog, how):
    recorder = events.EventRecorder(tmp_path)
    feed(recorder, T0, T0 + 3, image=NOISE)
    event_id = recorder.fall(fall(T0 + 1))
    if how == "/dev/full":
        (tmp_path / f"{event_id}.part").symlink_to("/dev/full")
        recorder.close()
    else:
        with file_size_limit(3000):
            recorder.close()
    assert os.listdir(tmp_path) == [f"{event_id}.json"]
    assert "could not be written" in caplog.text


@pytest.fixture
def full_disk_for_events(monkeypatch):
    def fail(fd):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(events.os, "fsync", fail)


def test_full_disk_for_the_event_does_not_stop_the_recorder(tmp_path, clips, caplog, full_disk_for_events):
    recorder = events.EventRecorder(tmp_path)
    feed(recorder, T0, T0 + 1)
    with caplog.at_level(logging.ERROR):
        assert recorder.fall(fall(T0 + 0.5)) is None
    feed(recorder, T0 + 1, T0 + 2)
    recorder.close()
    assert not list(tmp_path.glob("*.json")) and "could not be stored" in caplog.text


def test_full_disk_for_the_event_leaves_no_part_file(tmp_path, clips, full_disk_for_events):
    recorder = events.EventRecorder(tmp_path)
    feed(recorder, T0, T0 + 1)
    recorder.fall(fall(T0 + 0.5))
    recorder.close()
    assert os.listdir(tmp_path) == []


def test_real_clip_has_h264_and_the_real_frame_times(tmp_path):
    times = [500.0, 500.1, 500.167, 500.3, 501.5, 501.6]  # uneven, with a gap
    path = tmp_path / "clip.mp4"
    events.write_clip(path, [(t, IMAGE) for t in times])
    with av.open(str(path)) as container:
        stream = container.streams.video[0]
        assert (stream.codec_context.name, stream.width, stream.height) == ("h264", 16, 16)
        decoded = [float(f.pts * f.time_base) for f in container.decode(stream)]
    assert decoded == pytest.approx([t - times[0] for t in times], abs=0.002)
    assert os.listdir(tmp_path) == ["clip.mp4"]


def test_part_files_from_a_power_cut_are_removed(tmp_path, clips):
    (tmp_path / "old.part").write_text("x")
    (tmp_path / "old.mp4").write_text("x")
    events.EventRecorder(tmp_path).close()
    assert os.listdir(tmp_path) == ["old.mp4"]


def test_fall_without_any_frame_keeps_the_event_and_the_encoder(tmp_path, clips, caplog):
    recorder = events.EventRecorder(tmp_path)
    recorder.fall(fall(T0))
    recorder.close()
    assert "no frames left" in caplog.text and len(list(tmp_path.glob("*.json"))) == 1


# ---------- <id>.outcome.json ----------


def test_outcome_is_replaced_in_one_step(tmp_path):
    for answer in ("none", "button"):
        events.write_outcome(tmp_path, "a", {"answer": answer})
    assert os.listdir(tmp_path) == ["a.outcome.json"]
    assert json.loads((tmp_path / "a.outcome.json").read_text()) == {"answer": "button"}


@pytest.mark.parametrize("step", ["write", "fsync", "rename"])
def test_a_failed_outcome_write_keeps_the_old_file(tmp_path, monkeypatch, step):
    events.write_outcome(tmp_path, "a", {"answer": "none"})

    def full(*args, **kwargs):
        raise OSError(errno.ENOSPC, "No space left on device")

    target, name = {
        "write": (events.Path, "write_text"),
        "fsync": (events.os, "fsync"),
        "rename": (events.Path, "rename"),
    }[step]
    monkeypatch.setattr(target, name, full)
    with pytest.raises(OSError):
        events.write_outcome(tmp_path, "a", {"answer": "button"})
    monkeypatch.undo()
    assert os.listdir(tmp_path) == ["a.outcome.json"]
    assert json.loads((tmp_path / "a.outcome.json").read_text()) == {"answer": "none"}


def test_new_event_has_the_times_of_the_fall():
    now = events.time.monotonic()
    first, second = events.new_event(Fall(now - 2, now)), events.new_event(Fall(now - 2, now))
    assert first["id"] != second["id"] and first["type"] == "fall"
    assert first["fall_at"] < first["detected_at"]


def test_a_read_only_disk_does_not_end_the_program(tmp_path, clips, monkeypatch):
    def refuse(self, *args, **kwargs):
        raise OSError(30, "Read-only file system")

    recorder = events.EventRecorder(tmp_path)
    monkeypatch.setattr(events.Path, "write_text", refuse)
    monkeypatch.setattr(events.Path, "unlink", refuse)
    assert recorder.store(events.new_event(fall(T0)), T0) is False
    with pytest.raises(OSError, match="Read-only"):  # the caller logs it
        events.write_outcome(tmp_path, "a", {})
    monkeypatch.undo()
    recorder.close()
