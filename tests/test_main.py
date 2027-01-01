import dataclasses
import itertools
import json
import logging
import signal
import threading
import time
import types

import numpy as np
import pytest
from conftest import PART_NAMES, SHIPPED_CONFIG, FakeSource, parts_config

import main
from config import ServerConfig, load_config
from vision.detector import Detection
from vision.frames import CameraError, CameraLost


@pytest.fixture
def stop():
    return threading.Event()


@pytest.fixture
def signals_restored(monkeypatch):
    saved = {s: signal.getsignal(s) for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)}
    monkeypatch.setattr(main.logging, "basicConfig", lambda **_: None)
    yield
    for sig, handler in saved.items():
        signal.signal(sig, handler)


@pytest.fixture(autouse=True)
def detection_off(monkeypatch):
    """No test loads the real model or writes to recordings/. `detecting` turns on a fake one."""

    def load(path):
        config = load_config(path)
        return dataclasses.replace(config, detection=dataclasses.replace(config.detection, enabled=False))

    monkeypatch.setattr(main, "load_config", load)


def test_stop_event_ends_the_loop(stop):
    source = FakeSource([0, 0, stop.set])
    assert main.run(source, stop, 10.0) == main.EXIT_OK
    assert (source.reads, source.closed) == (3, 1)


def test_already_stopped_reads_nothing(stop):
    stop.set()
    source = FakeSource()
    assert main.run(source, stop, 10.0) == main.EXIT_OK
    assert (source.reads, source.closed) == (0, 1)


@pytest.mark.parametrize(
    "script, open_error",
    [((), CameraError("missing")), ((0, CameraLost("no frame")), None)],
    ids=["open", "lost"],
)
def test_camera_error_exit_code(stop, script, open_error):
    source = FakeSource(script, open_error)
    assert main.run(source, stop, 10.0) == 3
    assert source.closed == 1


@pytest.mark.parametrize("error", [RuntimeError("bug"), MemoryError(), KeyboardInterrupt()])
def test_unexpected_exception_closes_source(stop, error):
    source = FakeSource([error])
    with pytest.raises(type(error)):
        main.run(source, stop, 10.0)
    assert source.closed == 1


def test_summary_counts_and_resets(monkeypatch, stop, caplog):
    clock = itertools.count()  # one second per call
    monkeypatch.setattr(main.time, "monotonic", lambda: float(next(clock)))
    source = FakeSource([1, 2, 0, lambda: stop.set() or 5])
    with caplog.at_level(logging.INFO, logger="edge"):
        main.run(source, stop, 2.0)
    lines = [m for m in caplog.messages if m.startswith("read rate per s")]
    assert lines == [
        "read rate per s 1.0, skipped 3, frame age 5 ms",
        "read rate per s 1.0, skipped 5, frame age 5 ms",
    ]


@pytest.mark.parametrize("text", [None, "[camera\n", ""])
def test_bad_config_exit_code(tmp_path, capsys, text):
    path = tmp_path / "config.toml"
    if text is not None:
        path.write_text(text)
    assert main.main(["--config", str(path)]) == 2
    assert "configuration error" in capsys.readouterr().err


@pytest.mark.parametrize(
    "sig, presses", [(signal.SIGTERM, 1), (signal.SIGHUP, 1), (signal.SIGINT, 1), (signal.SIGINT, 3)]
)
def test_signal_stops_cleanly(monkeypatch, signals_restored, sig, presses):
    def press():
        for _ in range(presses):
            signal.raise_signal(sig)

    # Installed first, so a missing handler in main() fails the test without killing pytest.
    signal.signal(sig, lambda *_: pytest.fail("main() did not install a handler"))
    source = FakeSource([0, press])
    monkeypatch.setattr(main, "CameraSource", lambda config: source)
    assert main.main(["--config", str(SHIPPED_CONFIG)]) == 0
    assert (source.reads, source.closed) == (2, 1)


def test_default_config_and_missing_camera(signals_restored, picam):
    picam.models = []
    assert main.main([]) == 3


@pytest.mark.parametrize("passed, code", [(True, 0), (False, 1)])
def test_verify_hardware_exit_code(monkeypatch, signals_restored, passed, code):
    monkeypatch.setattr(main, "verify_hardware", lambda config: passed)
    monkeypatch.setattr(main, "CameraSource", lambda config: pytest.fail("loop must not start"))
    assert main.main(["--verify-hardware"]) == code


@pytest.fixture
def opened(monkeypatch, signals_restored, sound, bus):
    """main() with every part enabled. Returns the Parts objects it created."""
    created = []

    class Spy(main.Parts):
        def __init__(self, config):
            super().__init__(parts_config(*PART_NAMES))
            created.append(self)

    monkeypatch.setattr(main, "Parts", Spy)
    return created


def assert_closed(created, pins, bus):
    (device,) = created
    assert all(getattr(device, n) is None for n in ("button", "led", "pan_tilt"))
    assert bus.closed == 1
    assert not any(pins.pin(n).state for n in (23, 24))


@pytest.mark.parametrize(
    "end, code",
    [(None, 0), (CameraLost("no frame"), 3), (RuntimeError("bug"), 4), (KeyboardInterrupt(), None)],
    ids=["stop", "camera", "bug", "interrupt"],
)
def test_parts_are_closed_however_the_loop_ends(monkeypatch, opened, pins, bus, end, code):
    green = []

    def look():
        green.append(pins.pin(24).state)
        if end is None:
            signal.raise_signal(signal.SIGTERM)

    source = FakeSource([look] if end is None else [look, end])
    monkeypatch.setattr(main, "CameraSource", lambda config: source)
    if code is None:
        with pytest.raises(type(end)):
            main.main([])
    else:
        assert main.main([]) == code
    assert green == [True] and source.closed == 1
    assert_closed(opened, pins, bus)


@pytest.mark.parametrize("broken", ["audio", "pan_tilt"])
def test_a_failed_part_lets_the_loop_run(monkeypatch, opened, pins, sound, bus, broken):
    if broken == "audio":
        sound.errors["arecord"] = FileNotFoundError("arecord")
    else:
        bus.fail = lambda op, reg: OSError("no driver") if reg == 0x00 else None
    red = []

    def look():
        red.append(pins.pin(23).state)
        signal.raise_signal(signal.SIGTERM)

    source = FakeSource([0, look])
    monkeypatch.setattr(main, "CameraSource", lambda config: source)
    assert main.main([]) == 0
    assert (source.reads, red) == (2, [True])
    assert list(opened[0].failed) == [broken]
    assert_closed(opened, pins, bus)


def test_interrupt_while_opening_parts_closes_those_already_open(monkeypatch, opened, pins, sound):
    sound.errors["aplay"] = KeyboardInterrupt()
    monkeypatch.setattr(main, "CameraSource", lambda config: pytest.fail("camera must not start"))
    with pytest.raises(KeyboardInterrupt):
        main.main([])
    assert opened[0].led is None and opened[0].button is None
    assert not pins.pin(24).state


class Frames(FakeSource):
    """One frame every 0.1 s of sensor time."""

    def read(self):
        frame = super().read()
        t = frame.seq * 100_000_000 + 1_000_000_000
        return dataclasses.replace(frame, image=np.zeros((16, 16, 3), np.uint8), t_sensor_ns=t)


@pytest.fixture
def detecting(monkeypatch, opened, tmp_path):
    """main() with detection enabled, a fake detector and events in tmp_path."""
    config = load_config(SHIPPED_CONFIG)
    detection = dataclasses.replace(config.detection, enabled=True, events=str(tmp_path / "events"))
    checkin = dataclasses.replace(config.checkin, prompts=str(tmp_path / "prompts"))
    config = dataclasses.replace(config, detection=detection, checkin=checkin)
    monkeypatch.setattr(main, "load_config", lambda path: config)
    seen = types.SimpleNamespace(images=0, error=None, watches=[], events=tmp_path / "events")

    def detect(image):
        if seen.error:
            raise seen.error
        seen.images += 1
        if seen.images <= 10:
            return [Detection(100, 100, 180, 300, 0.9)]  # standing
        return [Detection(60, 260, 260, 320, 0.9)]  # lying

    class Watch(main.FallWatch):
        def __init__(self, config, parts):
            super().__init__(config, parts)
            seen.watches.append(self)

    monkeypatch.setitem(main.BACKENDS, "ncnn", lambda folder, threads: None)
    monkeypatch.setattr(main, "Detector", lambda *args: types.SimpleNamespace(detect=detect))
    monkeypatch.setattr(main, "FallWatch", Watch)
    return seen


def test_detection_disabled_loads_no_model_and_starts_no_thread(monkeypatch, signals_restored):
    monkeypatch.setattr(main, "FallWatch", lambda config: pytest.fail("detection is disabled"))
    threads = []

    def look():
        threads.extend(t.name for t in threading.enumerate())
        signal.raise_signal(signal.SIGTERM)

    monkeypatch.setattr(main, "CameraSource", lambda config: Frames([look]))
    assert main.main([]) == 0
    assert threads and "clips" not in threads


def test_a_fall_in_the_frames_creates_an_event_and_a_clip(monkeypatch, detecting, pins, bus, opened):
    source = Frames([0] * 39 + [lambda: signal.raise_signal(signal.SIGTERM)])
    monkeypatch.setattr(main, "CameraSource", lambda config: source)
    assert main.main([]) == 0
    assert (source.reads, detecting.images) == (40, 40)
    assert sorted(p.suffix for p in detecting.events.iterdir()) == [".json", ".mp4"]
    assert not detecting.watches[0]._recorder._thread.is_alive()
    assert_closed(opened, pins, bus)


@pytest.mark.parametrize(
    "end, error",
    [(CameraLost("no frame"), None), (0, RuntimeError("inference failed"))],
    ids=["camera", "model"],
)
def test_failure_closes_recorder_and_parts(monkeypatch, detecting, pins, bus, opened, end, error):
    def fail_next():
        detecting.error = error

    source = Frames([0, fail_next] if error else [0, end])
    monkeypatch.setattr(main, "CameraSource", lambda config: source)
    if error:
        assert main.main([]) == 4
    else:
        assert main.main([]) == 3
    assert source.closed == 1
    assert not detecting.watches[0]._recorder._thread.is_alive()
    assert_closed(opened, pins, bus)


def test_model_that_cannot_load_closes_the_parts(monkeypatch, detecting, pins, bus, opened):
    def broken(folder, threads):
        raise RuntimeError("cannot load")

    monkeypatch.setitem(main.BACKENDS, "ncnn", broken)
    monkeypatch.setattr(main, "CameraSource", lambda config: pytest.fail("camera must not start"))
    assert main.main([]) == 2
    assert_closed(opened, pins, bus)
    assert not detecting.events.exists()


def test_log_label_is_fps_only_when_frames_are_processed(monkeypatch, stop, caplog):
    clock = itertools.count()
    monkeypatch.setattr(main.time, "monotonic", lambda: float(next(clock)))
    processed = []
    with caplog.at_level(logging.INFO, logger="edge"):
        main.run(FakeSource([0, stop.set]), stop, 1.0, processed.append)
    assert [f.seq for f in processed] == [0, 1]
    assert any(m.startswith("mean FPS 1.0") for m in caplog.messages)
    assert not any("read rate" in m for m in caplog.messages)


@pytest.mark.parametrize("key, sends", [("d_key", True), (None, False)], ids=["key", "no key"])
def test_falls_wake_the_uploader_and_a_missing_key_only_warns(
    monkeypatch, tmp_path, detecting, opened, caplog, key, sends
):
    calls, file = [], tmp_path / "device.key"
    if key:
        file.write_text(key)
        file.chmod(0o600)

    class Fake:
        def __init__(self, folder, url, key):
            calls.append(("made", folder, key))

        def __getattr__(self, name):
            return lambda *args, **kwargs: calls.append(name)

    load = main.load_config
    settings = ServerConfig(True, "https://example.org", str(file))
    monkeypatch.setattr(main, "load_config", lambda path: dataclasses.replace(load(path), server=settings))
    monkeypatch.setattr(main, "Uploader", Fake)
    source = Frames([0] * 39 + [lambda: signal.raise_signal(signal.SIGTERM)])
    monkeypatch.setattr(main, "CameraSource", lambda config: source)
    assert main.main([]) == 0
    if sends:
        assert calls[:2] == [("made", detecting.events, "d_key"), "start"] and calls[-1] == "close"
        assert calls.count("frame_processed") == 40 and calls.count("update") >= 1
    else:
        assert calls == [] and "falls are not sent" in caplog.text
    assert [p.suffix for p in detecting.events.glob("*.json")] == [".json"]


# ---------- the check-in inside the program ----------


def wait_for(condition, seconds=3):
    end = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < end, "did not happen in time"
        time.sleep(0.01)


def stop_now():
    signal.raise_signal(signal.SIGTERM)


def outcomes(folder):
    return [json.loads(p.read_text()) for p in folder.glob("*.outcome.json")]


def test_the_button_cancels_a_detected_fall(monkeypatch, detecting, pins):
    def press():
        pins.pin(17).drive_low()
        pins.pin(17).drive_high()
        wait_for(lambda: outcomes(detecting.events))

    source = Frames([0] * 39 + [press, stop_now])
    monkeypatch.setattr(main, "CameraSource", lambda config: source)
    assert main.main([]) == 0
    (outcome,) = outcomes(detecting.events)
    assert outcome["answer"] == "button" and outcome["ok_at"] and not outcome["escalated_at"]
    assert not detecting.watches[0]._checkin.alive()


def test_stopping_during_the_question_writes_no_outcome(monkeypatch, detecting):
    monkeypatch.setattr(main, "CameraSource", lambda config: Frames([0] * 39 + [stop_now]))
    assert main.main([]) == 0
    assert sorted(p.suffix for p in detecting.events.iterdir()) == [".json", ".mp4"]


def test_the_check_in_gets_the_fall_before_the_disk_does(monkeypatch, detecting):
    order = []
    fall, store = main.CheckIn.fall, main.EventRecorder.store
    monkeypatch.setattr(main.CheckIn, "fall", lambda *a: order.append("check-in") or fall(*a))
    monkeypatch.setattr(main.EventRecorder, "store", lambda *a: order.append("disk") or store(*a))
    monkeypatch.setattr(main, "CameraSource", lambda config: Frames([0] * 39 + [stop_now]))
    assert main.main([]) == 0
    assert order == ["check-in", "disk"]


@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")
def test_a_dead_check_in_ends_the_program_and_the_signs_of_life(
    monkeypatch, tmp_path, detecting, pins, bus, opened, caplog
):
    calls, key = [], tmp_path / "device.key"
    key.write_text("d_key")
    key.chmod(0o600)

    class Fake:
        def __init__(self, *args):
            pass

        def __getattr__(self, name):
            return lambda *args, **kwargs: calls.append(name)

    load = main.load_config
    settings = ServerConfig(True, "https://example.org", str(key))
    monkeypatch.setattr(main, "load_config", lambda path: dataclasses.replace(load(path), server=settings))
    monkeypatch.setattr(main, "Uploader", Fake)

    def crash(self, now):
        raise RuntimeError("bug in the check-in")

    def die():
        check = detecting.watches[0]._checkin
        monkeypatch.setattr(main.CheckIn, "step", crash)
        check._wake.set()
        wait_for(lambda: not check.alive())
        calls.append("dead")

    source = Frames([0, 0, die])
    monkeypatch.setattr(main, "CameraSource", lambda config: source)
    assert main.main([]) == 4
    assert "the check-in has stopped" in caplog.text
    assert calls.count("frame_processed") == 2 and "frame_processed" not in calls[calls.index("dead") :]
    assert calls[-1] == "close"
    assert_closed(opened, pins, bus)
