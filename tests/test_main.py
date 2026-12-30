import itertools
import logging
import signal
import threading

import pytest
from conftest import SHIPPED_CONFIG, FakeSource

import main
from vision.frames import CameraError, CameraLost


@pytest.fixture
def stop():
    return threading.Event()


@pytest.fixture
def signals_restored(monkeypatch):
    saved = {s: signal.getsignal(s) for s in (signal.SIGINT, signal.SIGTERM)}
    monkeypatch.setattr(main.logging, "basicConfig", lambda **_: None)
    yield
    for sig, handler in saved.items():
        signal.signal(sig, handler)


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
    lines = [m for m in caplog.messages if m.startswith("read rate")]
    assert lines == [
        "read rate 1.0/s, skipped 3, frame age 5 ms",
        "read rate 1.0/s, skipped 5, frame age 5 ms",
    ]


@pytest.mark.parametrize("text", [None, "[camera\n", ""])
def test_bad_config_exit_code(tmp_path, capsys, text):
    path = tmp_path / "config.toml"
    if text is not None:
        path.write_text(text)
    assert main.main(["--config", str(path)]) == 2
    assert "configuration error" in capsys.readouterr().err


@pytest.mark.parametrize("sig, presses", [(signal.SIGTERM, 1), (signal.SIGINT, 1), (signal.SIGINT, 3)])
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
