import signal
import subprocess
import sys
import tempfile
import time
import types

import pytest
from conftest import SHIPPED_CONFIG, square_bytes
from gpiozero import LED

import audio
import checkin
import pantilt
import parts
import try_part

RED, GREEN, BUTTON = 23, 24, 17
OFF = ("byte", 0x40, 0xFD, 0x10)
SIGNALS = (signal.SIGTERM, signal.SIGHUP)


@pytest.fixture(autouse=True)
def on_sleep(monkeypatch):
    """No waiting; append callables to act during a sleep of try_part."""
    actions = []
    nothing = types.SimpleNamespace(sleep=lambda s: None)
    monkeypatch.setattr(parts, "time", nothing)
    monkeypatch.setattr(pantilt, "time", nothing)
    monkeypatch.setattr(try_part, "time", types.SimpleNamespace(sleep=lambda s: [a(s) for a in actions]))
    return actions


@pytest.fixture(autouse=True)
def signals_restored():
    saved = {s: signal.getsignal(s) for s in SIGNALS}
    # Installed first, so a missing handler in try_part fails the test without killing pytest.
    for sig in SIGNALS:
        signal.signal(sig, lambda *_: pytest.fail("no handler was installed"))
    yield
    for sig, handler in saved.items():
        signal.signal(sig, handler)


def free(*numbers):
    for number in numbers:
        LED(number).close()


def test_a_disabled_part_can_be_tried_with_the_shipped_config(on_sleep, capsys):
    assert try_part.main(["led"]) == 0
    assert "done" in capsys.readouterr().out
    free(RED, GREEN)


def test_button_prints_every_press(pins, on_sleep, capsys):
    def press(seconds):
        for _ in range(3):
            pins.pin(BUTTON).drive_low()
            pins.pin(BUTTON).drive_high()

    on_sleep.append(press)
    assert try_part.main(["button"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines.count("pressed") == 3 and lines.count("released") == 3
    free(BUTTON)


def test_button_stuck_fails(pins, monkeypatch, capsys):
    monkeypatch.setattr(parts.time, "sleep", lambda s: pins.pin(BUTTON).drive_low())
    assert try_part.main(["button"]) == 1
    assert "FAILED: PartError" in capsys.readouterr().err
    free(BUTTON)


def test_led_shows_the_three_states_then_off(pins, on_sleep):
    seen = []
    on_sleep.append(lambda s: seen.append((pins.pin(RED).state, pins.pin(GREEN).state)))
    assert try_part.main(["led"]) == 0
    assert seen[:2] == [(0, 1), (1, 0)] and len(seen) == 3 and seen[2][1] == 0
    assert not pins.pin(RED).state and not pins.pin(GREEN).state
    free(RED, GREEN)


def test_speaker(sound):
    assert try_part.main(["speaker"]) == 0
    ((command, data, _),) = sound.calls
    assert command[0] == "aplay" and len(data) == 2 * 48_000 * 8


def test_mic_plays_back_the_louder_channel_at_the_playback_level(sound):
    sound.data = square_bytes(5 * 48_000, left=10, right=1000, offset=10**6)
    assert try_part.main(["mic"]) == 0
    record, play = sound.calls
    assert record[0][0] == "arecord" and record[0][-1] == "5"
    peak = max(memoryview(play[1]).cast("i"))
    assert peak == pytest.approx(try_part.PLAYBACK_LEVEL * audio.FULL_SCALE, abs=2)


def test_duplex(sound, capsys):
    assert try_part.main(["duplex"]) == 0
    assert sorted(c[0][0] for c in sound.calls) == ["aplay", "arecord"]
    assert capsys.readouterr().out.count("loudest sample") == 2


@pytest.mark.parametrize("part", ["mic", "duplex"])
def test_silent_microphone_fails(sound, capsys, part):
    sound.data = bytes(5 * 48_000 * 8)
    assert try_part.main([part]) == 1
    assert "no signal" in capsys.readouterr().err


@pytest.mark.parametrize("part", ["speaker", "mic", "duplex"])
def test_missing_sound_card_fails(sound, capsys, part):
    sound.returncode = {"aplay": 1, "arecord": 1}
    assert try_part.main([part]) == 1
    assert "FAILED: AudioError" in capsys.readouterr().err


@pytest.mark.parametrize("part, register", [("pan", 0x06), ("tilt", 0x0A)])
@pytest.mark.parametrize(
    "extra, applied",
    [
        ([], [1500, 1600, 1400, 1500]),
        (["--pulse", "2500"], [1600]),
        (["--pulse", "-5"], [1400]),
        (["--pulse", "0"], [1400]),
    ],
    ids=["steps", "high", "negative", "zero"],
)
def test_servo_moves_are_limited_and_released(bus, capsys, part, register, extra, applied):
    assert try_part.main([part, *extra]) == 0
    out = capsys.readouterr().out
    assert [int(line.split()[-2]) for line in out.splitlines() if "applied" in line] == applied
    assert [e[2] for e in bus.log if e[0] == "block"] == [register] * len(applied)
    assert bus.log[-1] == OFF and bus.closed == 1


def test_missing_servo_driver_fails(bus, capsys):
    bus.fail = lambda op, reg: OSError(121, "Remote I/O error") if op == "byte" else None
    assert try_part.main(["pan"]) == 1
    assert "Remote I/O error" in capsys.readouterr().err
    assert bus.closed == 1


@pytest.mark.parametrize("argv", [[], ["camera"], ["pan", "--pulse", "nan"]])
def test_bad_arguments(argv):
    with pytest.raises(SystemExit) as stop:
        try_part.main(argv)
    assert stop.value.code == 2


def test_bad_config(tmp_path, capsys):
    assert try_part.main(["led", "--config", str(tmp_path / "none.toml")]) == 2
    assert "configuration error" in capsys.readouterr().err


def test_ctrl_c(pins, on_sleep, capsys):
    def interrupt(seconds):
        raise KeyboardInterrupt

    on_sleep.append(interrupt)
    assert try_part.main(["led"]) == 1
    assert "stopped" in capsys.readouterr().out
    assert not pins.pin(GREEN).state
    free(RED, GREEN)


@pytest.mark.parametrize("sig", SIGNALS)
@pytest.mark.parametrize("part", ["button", "led", "pan"])
def test_signal_switches_the_part_off(pins, bus, on_sleep, sig, part):
    on_sleep.append(lambda s: signal.raise_signal(sig))
    with pytest.raises(SystemExit) as stop:
        try_part.main([part])
    assert stop.value.code == 128 + sig
    if part == "pan":
        assert bus.log[-1] == OFF and bus.closed == 1
    else:
        assert not any(pins.pin(n).state for n in (RED, GREEN))
        free(BUTTON, RED, GREEN)


@pytest.mark.parametrize("sig", SIGNALS)
def test_signal_during_a_servo_move_releases(bus, monkeypatch, sig):
    def settle(seconds):
        if seconds == pantilt.SETTLE_S:
            signal.raise_signal(sig)

    monkeypatch.setattr(pantilt, "time", types.SimpleNamespace(sleep=settle))
    with pytest.raises(SystemExit):
        try_part.main(["tilt"])
    assert bus.log[-1] == OFF and bus.closed == 1


def test_script_runs_by_path_and_shows_help():
    done = subprocess.run(
        [sys.executable, try_part.__file__, "--help"], capture_output=True, text=True, timeout=30
    )
    assert done.returncode == 0 and "duplex" in done.stdout


@pytest.mark.parametrize("how, answer", [("enter", "button"), ("button", "button"), ("wait", "none")])
def test_checkin_by_hand_stays_in_a_temporary_folder(tmp_path, monkeypatch, pins, capsys, how, answer):
    """The three ways to end it. Audio is disabled, so the messages are only printed."""
    text = SHIPPED_CONFIG.read_text().replace("recordings/prompts", str(tmp_path / "prompts"))
    if how == "button":
        head, tail = text.split("[button]", 1)
        text = head + "[button]" + tail.replace("enabled = false", "enabled = true", 1)
    config = tmp_path / "config.toml"
    config.write_text(text)
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(work))
    monkeypatch.setattr(checkin, "ANSWER_S", 0.2)

    def outcome_written(*_):
        end = time.monotonic() + 3
        while not list(work.glob("*/*.outcome.json")):
            assert time.monotonic() < end, "no outcome"
            time.sleep(0.01)

    def select(read, write, error, timeout):
        if how == "enter":
            return read, [], []
        if how == "button":
            pins.pin(BUTTON).drive_low()
            pins.pin(BUTTON).drive_high()
        outcome_written()
        return [], [], []

    clock = types.SimpleNamespace(sleep=outcome_written, monotonic=time.monotonic)
    monkeypatch.setattr(try_part, "select", types.SimpleNamespace(select=select))
    monkeypatch.setattr(try_part.sys, "stdin", types.SimpleNamespace(readline=lambda: "\n"))
    monkeypatch.setattr(try_part, "time", clock)
    assert try_part.main(["checkin", "--config", str(config)]) == 0
    out = capsys.readouterr().out
    assert "message: question" in out and f'"answer": "{answer}"' in out
    assert list(work.iterdir()) == []  # the temporary folder is removed
    free(BUTTON)
