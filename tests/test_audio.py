import builtins
import io
import subprocess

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
