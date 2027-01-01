import builtins
import dataclasses
import io
import subprocess
import types

import numpy as np
import pytest
from conftest import parts_config, square_bytes

import audio

CONFIG = parts_config("audio").audio
COMMON = ["-q", "-D", "plughw:0,0", "-t", "raw", "-f", "S32_LE", "-r", "48000", "-c", "2"]


@pytest.fixture(autouse=True)
def nothing_on_disk(monkeypatch):
    def fail(*args, **kwargs):
        raise AssertionError("audio tried to open a file")

    monkeypatch.setattr(builtins, "open", fail)
    monkeypatch.setattr(io, "open", fail)


def test_record_command_and_shape(sound):
    sound.data = square_bytes(2 * 48_000, left=5, right=9) + b"extra"
    samples = audio.record(CONFIG, 2)
    assert sound.calls == [(["arecord", *COMMON, "-d", "2"], None, 7)]
    assert samples.shape == (96_000, 2) and samples.dtype == np.dtype("<i4")
    assert samples[0].tolist() == [5, 9]


def test_play_command_puts_mono_on_both_channels(sound):
    audio.play(CONFIG, np.array([1, -2, 3], np.int32))
    command, data, timeout = sound.calls[0]
    assert command == ["aplay", *COMMON]
    assert np.frombuffer(data, "<i4").tolist() == [1, 1, -2, -2, 3, 3]
    assert timeout == pytest.approx(5 + 3 / 48_000)


CALLS = {
    "arecord": lambda: audio.record(CONFIG, 1),
    "aplay": lambda: audio.play(CONFIG, np.zeros(10, np.int32)),
}


@pytest.mark.parametrize("program", CALLS)
@pytest.mark.parametrize(
    "failure, message",
    [
        ({"error": subprocess.TimeoutExpired("x", 6)}, "did not finish in time"),
        ({"error": FileNotFoundError("no such file")}, "cannot start"),
        ({"error": PermissionError("denied")}, "cannot start"),
        ({"code": 1, "stderr": b"no such card\n"}, "failed: no such card"),
        ({"code": -9}, "failed: -9"),
        ({"code": 1, "stderr": b"\xff\xfe"}, "failed:"),
    ],
    ids=["timeout", "missing", "denied", "exit", "killed", "not-utf8"],
)
def test_failing_program(sound, program, failure, message):
    if "error" in failure:
        sound.errors[program] = failure["error"]
    else:
        sound.returncode[program] = failure["code"]
        sound.stderr = failure.get("stderr", b"")
    with pytest.raises(audio.AudioError, match=message):
        CALLS[program]()


@pytest.mark.parametrize("size", [0, 1, 48_000 * 8 - 1])
def test_short_recording(sound, size):
    sound.data = bytes(size)
    with pytest.raises(audio.AudioError, match=f"returned {size} of 384000"):
        audio.record(CONFIG, 1)


def test_tone():
    samples = audio.tone(0.5)
    assert samples.shape == (24_000,) and samples.dtype == np.int32
    assert np.abs(samples).max() / audio.FULL_SCALE == pytest.approx(0.1, rel=1e-3)


def test_peaks_ignore_the_dc_offset_and_keep_channels_apart():
    data = square_bytes(100, left=1000, right=0, offset=10**8)
    samples = np.frombuffer(data, "<i4").reshape(-1, 2)
    assert audio.peaks(samples) == [pytest.approx(1000 / audio.FULL_SCALE), 0.0]


@pytest.mark.parametrize("left, right", [(100, 100), (100, 0), (0, 100)])
def test_check_passes_if_either_channel_has_signal(sound, left, right):
    sound.data = square_bytes(48_000, left, right)
    audio.check(CONFIG)
    play, record = sound.calls
    assert play[0][0] == "aplay" and play[1] == bytes(4800 * 8)  # 0.1 s of silence
    assert record[0][-2:] == ["-d", "1"]


@pytest.mark.parametrize("offset", [0, 12345, -(2**30)], ids=["silent", "dc", "negative-dc"])
def test_check_fails_without_a_signal(sound, offset):
    sound.data = square_bytes(48_000, 0, 0, offset)
    with pytest.raises(audio.AudioError, match="no signal"):
        audio.check(CONFIG)


def test_check_does_not_record_if_playback_fails(sound):
    sound.returncode["aplay"] = 1
    with pytest.raises(audio.AudioError):
        audio.check(CONFIG)
    assert len(sound.calls) == 1


# ---------- Speaker: plays a recorded message without waiting ----------


class Process:
    def __init__(self, command):
        self.command, self.code, self.killed, self.waited = command, None, False, False
        self.stuck = False

    def poll(self):
        return self.code

    def kill(self):
        self.killed, self.code = True, -9

    def wait(self, timeout):
        self.waited = True
        if self.stuck:
            raise subprocess.TimeoutExpired("aplay", timeout)


@pytest.fixture
def started(monkeypatch, sound):
    made = []

    def popen(command, **options):
        assert set(options) == {"stdin", "stdout", "stderr"}
        made.append(Process(command))
        return made[-1]

    monkeypatch.setattr(sound, "Popen", popen)
    return made


@pytest.fixture
def message(tmp_path):
    path = tmp_path / "told.wav"
    path.touch()
    return path


def test_speaker_plays_without_waiting_and_replaces_the_running_message(started, message):
    speaker = audio.Speaker(CONFIG)
    assert not speaker.playing()
    speaker.stop()
    assert speaker.play(message) and speaker.playing()
    assert started[0].command == ["aplay", "-q", "-D", "plughw:0,0", str(message)]
    assert speaker.play(message)
    assert started[0].killed and started[0].waited and not started[1].killed
    speaker.stop()
    speaker.stop()
    assert started[1].killed and not speaker.playing()


@pytest.mark.parametrize("code", [0, 1])
def test_speaker_notices_the_end_and_logs_a_failure_once(started, message, caplog, code):
    speaker = audio.Speaker(CONFIG)
    speaker.play(message)
    started[0].code = code
    assert not speaker.playing() and not speaker.playing()
    assert caplog.text.count("aplay failed") == code


@pytest.mark.parametrize("why", ["disabled", "no file", "no aplay"])
def test_speaker_says_that_it_cannot_start(sound, tmp_path, message, why):
    config = dataclasses.replace(CONFIG, enabled=why != "disabled")
    if why == "no aplay":
        sound.errors["aplay"] = FileNotFoundError("aplay")
    speaker = audio.Speaker(config)
    assert speaker.play(tmp_path / "gone.wav" if why == "no file" else message) is False
    assert not speaker.playing() and sound.played == []


@pytest.mark.parametrize("stuck", [False, True], ids=["killed", "stuck in the driver"])
def test_a_hanging_message_is_stopped(started, message, monkeypatch, caplog, stuck):
    now = [0.0]
    monkeypatch.setattr(audio, "time", types.SimpleNamespace(monotonic=lambda: now[0]))
    speaker = audio.Speaker(CONFIG)
    speaker.play(message)
    started[0].stuck = stuck
    now[0] = audio.MESSAGE_MAX_S
    assert speaker.playing() and not speaker.failed
    now[0] += 0.1
    assert not speaker.playing() and speaker.failed and started[0].killed
    assert "hangs" in caplog.text
    assert speaker.play(message)  # the next message is tried


def test_a_failing_message_is_remembered(started, message):
    speaker = audio.Speaker(CONFIG)
    speaker.play(message)
    started[0].code = 1
    assert not speaker.playing() and speaker.failed
