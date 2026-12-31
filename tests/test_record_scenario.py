"""Scenario recording: adr/eval/local-fall-scenarios.md. Fake camera, everything in tmp_path."""

import collections
import contextlib
import csv
import json
import resource
import shutil
import stat
import types

import cv2
import numpy as np
import pytest

import record_scenario as rs
from common import sha256
from vision.frames import CameraLost, Frame

NOISE = np.random.default_rng(1).integers(0, 255, (64, 64, 3), np.uint8)


class Source:
    """A camera at 10 frames/s on a fake clock. `fail_at` = (read number, exception)."""

    def __init__(self, fail_at=None, image=NOISE):
        self.fail_at, self.image = fail_at, image
        self.now = 100.0
        self.reads = self.closed = 0

    def open(self):
        pass

    def read(self):
        self.reads += 1
        if self.fail_at and self.reads == self.fail_at[0]:
            raise self.fail_at[1]
        self.now += 0.1
        t = round(self.now * 1e9)
        return Frame(self.reads - 1, self.image, t, t, self.reads % 2)

    def close(self):
        self.closed += 1


@pytest.fixture
def camera(monkeypatch, tmp_path):
    """main() with a fake camera and clock, short timing and its folder in tmp_path."""
    source = Source()
    monkeypatch.setattr(rs, "FOLDER", tmp_path / "m3-local")
    monkeypatch.setattr(rs, "CameraSource", lambda config: source)
    monkeypatch.setattr(rs, "time", types.SimpleNamespace(monotonic=lambda: source.now))
    monkeypatch.setattr(rs, "COUNTDOWN_S", 1)
    monkeypatch.setattr(rs, "LENGTH_S", 0.5)
    monkeypatch.setattr("builtins.input", lambda prompt="": "again")
    monkeypatch.setattr(rs, "Pi", lambda: types.SimpleNamespace(describe=lambda: {"hardware": "fake"}))
    monkeypatch.setattr(rs, "git_state", lambda: {"commit": "abc", "changed": []})
    return source


def names(folder):
    return sorted(p.name for p in folder.iterdir())


def files(folder):
    return [p for p in folder.rglob("*") if p.is_file()]


def test_plan_matches_the_adr():
    plan = rs.read_plan()
    assert list(plan) == list(range(1, 51))
    assert collections.Counter(r["kind"] for r in plan.values()) == {"fall": 25, "everyday": 25}
    assert collections.Counter(r["action"] for r in plan.values()) == {
        "fall forward": 6,
        "fall backward": 6,
        "fall sideways to the left": 4,
        "fall sideways to the right": 3,
        "fall from a chair": 6,
        "sit down quickly on a chair": 5,
        "sit down quickly on a sofa": 3,
        "bend down and pick something up": 5,
        "lie down slowly on a sofa or bed": 4,
        "lie down slowly on the floor": 3,
        "kneel or crouch, then get up": 3,
        "walk, leave the view and come back": 2,
    }
    # About half of each fall type across the view, half along the camera axis.
    for kind in ("forward", "backward", "from a chair", "sideways"):
        rows = [r for r in plan.values() if r["kind"] == "fall" and kind in r["action"]]
        across = sum(r["direction"] == "across the view" for r in rows)
        assert abs(across - len(rows) / 2) <= 0.5, kind


def test_recording_is_saved_with_times_and_skipped_frames(camera, capsys):
    assert rs.main(["7"]) == 0
    take = rs.FOLDER / "07-take1"
    assert names(rs.FOLDER) == ["07-take1"] and camera.closed == 1
    assert stat.S_IMODE(rs.FOLDER.stat().st_mode) == stat.S_IMODE(take.stat().st_mode) == 0o700
    rows = list(csv.DictReader((take / "times.csv").open()))
    # the countdown frames are not kept
    assert camera.reads - len(rows) >= 9
    assert [int(r["frame"]) for r in rows] == list(range(1, len(rows) + 1))
    assert [float(r["time_ms"]) for r in rows] == pytest.approx([100 * i for i in range(len(rows))], abs=0.1)
    assert float(rows[-1]["time_ms"]) >= 500
    assert {r["skipped"] for r in rows} == {"0", "1"}
    assert np.array_equal(cv2.imread(str(take / "0001.png")), NOISE)
    assert len(list(take.glob("*.png"))) == len(rows)
    about = json.loads((take / "about.json").read_text())
    assert about["scenario"]["number"] == "7" and about["scenario"]["kind"] == "fall"
    assert about["commit"] == "abc" and about["hardware"] == "fake" and about["camera_config"]["fps"] == 30
    assert about["reason_for_repeat"] is None and about["started_utc"]
    assert about["sha256"].keys() == {p.name for p in take.iterdir()} - {"about.json"}
    assert about["sha256"]["0001.png"] == sha256(take / "0001.png")
    out = capsys.readouterr().out
    assert "another adult" in out and "calls out START" in out


def test_takes_are_numbered_and_earlier_ones_kept(camera, capsys):
    assert rs.main(["1"]) == 0
    first = (rs.FOLDER / "01-take1" / "about.json").read_bytes()
    assert rs.main(["1"]) == 0 and rs.main(["10"]) == 0
    assert names(rs.FOLDER) == ["01-take1", "01-take2", "10-take1"]
    assert (rs.FOLDER / "01-take1" / "about.json").read_bytes() == first
    again = json.loads((rs.FOLDER / "01-take2" / "about.json").read_text())
    assert again["reason_for_repeat"] == "again"


def test_a_gap_in_the_take_numbers_does_not_lose_the_recording(camera):
    (rs.FOLDER / "01-take2").mkdir(parents=True)
    (rs.FOLDER / "01-take2" / "old").write_text("x")
    assert rs.main(["1"]) == 0
    assert (rs.FOLDER / "01-take2" / "old").read_text() == "x"


@pytest.mark.parametrize("read", [3, 14], ids=["countdown", "recording"])
@pytest.mark.parametrize("error", [CameraLost("no frame"), KeyboardInterrupt()], ids=["lost", "ctrl-c"])
def test_camera_failure_saves_nothing(camera, capsys, read, error):
    camera.fail_at = (read, error)
    assert rs.main(["1"]) == 1
    assert names(rs.FOLDER) == [] and camera.closed == 1
    assert "nothing was saved" in "".join(capsys.readouterr()).lower()


ERRORS = [OSError(28, "No space left"), KeyboardInterrupt()]


def interrupt_saving(monkeypatch, error):
    real, count = cv2.imencode, []

    def imencode(*args):
        count.append(1)
        if len(count) == 3:
            raise error
        return real(*args)

    monkeypatch.setattr(rs.cv2, "imencode", imencode)


@pytest.mark.parametrize("error", ERRORS, ids=["full", "ctrl-c"])
def test_interrupted_saving_leaves_no_complete_looking_take(camera, monkeypatch, error):
    with monkeypatch.context() as patch:
        interrupt_saving(patch, error)
        assert rs.main(["1"]) == 1
    assert rs.takes(1, rs.FOLDER) == []
    assert rs.main(["1"]) == 0  # the leftovers do not get in the way
    assert names(rs.FOLDER) == ["01-take1"]


@pytest.mark.parametrize("error", ERRORS, ids=["full", "ctrl-c"])
def test_interrupted_saving_leaves_no_images_behind(camera, monkeypatch, error):
    interrupt_saving(monkeypatch, error)
    assert rs.main(["1"]) == 1
    assert files(rs.FOLDER) == []


@contextlib.contextmanager
def file_size_limit(limit):
    old = resource.getrlimit(resource.RLIMIT_FSIZE)
    resource.setrlimit(resource.RLIMIT_FSIZE, (limit, old[1]))
    try:
        yield
    finally:
        resource.setrlimit(resource.RLIMIT_FSIZE, old)


def test_disk_filling_up_inside_an_image_is_noticed(tmp_path):
    """OpenCV writes the files itself; a truncated image must not end up in a finished take."""
    take = tmp_path / "01-take1"
    frames = [Source().read()]
    with file_size_limit(4000), contextlib.suppress(OSError):
        rs.save(frames, {}, take)
    assert not take.exists() or np.array_equal(cv2.imread(str(take / "0001.png")), NOISE)


def test_image_that_cannot_be_written_fails(camera, monkeypatch):
    monkeypatch.setattr(rs.cv2, "imencode", lambda *args: (False, None))
    assert rs.main(["1"]) == 1
    assert rs.takes(1, rs.FOLDER) == []


def test_ctrl_c_at_the_prompt_records_nothing(camera, monkeypatch):
    def interrupt(prompt=""):
        raise KeyboardInterrupt

    monkeypatch.setattr("builtins.input", interrupt)
    assert rs.main(["1"]) == 1 and camera.reads == 0


def test_low_disk_space_is_refused_before_recording(camera, monkeypatch, capsys):
    free = types.SimpleNamespace(free=rs.MIN_FREE_BYTES - 1)
    monkeypatch.setattr(shutil, "disk_usage", lambda path: free)
    monkeypatch.setattr("builtins.input", lambda *_: pytest.fail("must refuse before asking"))
    assert rs.main(["1"]) == 1
    assert camera.reads == 0 and "not enough free space" in capsys.readouterr().err


def test_list_shows_takes_and_records_nothing(camera, capsys):
    (rs.FOLDER / "02-take1").mkdir(parents=True)
    (rs.FOLDER / ".03-take1.part").mkdir()
    assert rs.main(["--list"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 50 and camera.reads == 0
    assert [line.split()[2] for line in lines[:3]] == ["0", "1", "0"]


@pytest.mark.parametrize("args", [[], ["0"], ["51"], ["x"]])
def test_bad_scenario_number(camera, args):
    with pytest.raises(SystemExit) as stop:
        rs.main(args)
    assert stop.value.code == 2 and camera.reads == 0 and not rs.FOLDER.exists()


@pytest.mark.parametrize("missing", [1, 100, 3000])
def test_disk_full_at_the_end_of_an_image_is_noticed(tmp_path, missing):
    """The disk fills up just before the end of a PNG: the take must not look complete."""
    cv2.imwrite(str(tmp_path / "whole.png"), NOISE, [cv2.IMWRITE_PNG_COMPRESSION, 1])
    size = (tmp_path / "whole.png").stat().st_size
    take = tmp_path / "01-take1"
    with file_size_limit(size - missing), contextlib.suppress(OSError):
        rs.save([Source().read()], {}, take)
    assert not take.exists() or (take / "0001.png").stat().st_size == size
