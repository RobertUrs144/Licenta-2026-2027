"""Reading, downloading and box detection for UR Fall, with small made-up files. No network."""

import json
import subprocess
import sys
import tomllib
import types
import zipfile
from pathlib import Path

import cv2
import numpy as np
import pytest

import detect_boxes
import fall_data
import get_urfall
from common import sha256
from vision.detector import INPUT_SIZES, Detection, candidate_count

SCENARIO = Path(__file__).parents[1] / "eval" / "scenarios" / "m3-fall.toml"
HEADER_FREE = "{name},{frame},{label},0.1\n"


def png(value: int) -> bytes:
    return cv2.imencode(".png", np.full((4, 4, 3), value, np.uint8))[1].tobytes()


def make_zip(path: Path, entries: dict[str, bytes]):
    with zipfile.ZipFile(path, "w") as archive:
        for name, data in entries.items():
            archive.writestr(name, data)


def dataset(folder: Path, frames=(1, 2, 10), times=None, labels=None, name="fall-01", order=None):
    times = {f: f * 33 for f in frames} if times is None else times
    labels = {f: -1 for f in frames} if labels is None else labels
    make_zip(folder / f"{name}-cam0-rgb.zip",
             {f"{name}-cam0-rgb/{name}-cam0-rgb-{f:03}.png": png(f) for f in (order or frames)})  # fmt: skip
    (folder / f"{name}-data.csv").write_text("".join(f"{f},{t},0\n" for f, t in times.items()))
    rows = "".join(HEADER_FREE.format(name=name, frame=f, label=v) for f, v in labels.items())
    (folder / "urfall-cam0-falls.csv").write_text(rows)
    (folder / "urfall-cam0-adls.csv").write_text("")


def test_load_unordered_zip_labels_and_unlabelled(tmp_path):
    dataset(tmp_path, order=(10, 1, 2), labels={1: -1, 10: 1})
    (s,) = fall_data.load(tmp_path, ["fall-01"])
    assert s.frames == (1, 2, 10) and s.times == (0.033, 0.066, 0.33)
    assert s.labels == (fall_data.NOT_LYING, None, fall_data.LYING) and s.is_fall
    assert [int(i[0, 0, 0]) for i in fall_data.images(s, tmp_path)] == [1, 2, 10]


@pytest.mark.parametrize(
    "changes, message",
    [
        ({"times": {1: 0, 2: 33}}, "1 of 3 images have no time"),
        ({"labels": {1: -1, 7: 1}}, "1 labels have no image"),
        ({"times": {1: 0, 2: 33, 10: 33}}, "times do not increase"),
        ({"times": {1: 50, 2: 33, 10: 90}}, "times do not increase"),
    ],
)
def test_load_refuses_what_does_not_fit(tmp_path, changes, message):
    dataset(tmp_path, **changes)
    with pytest.raises(ValueError, match=message):
        fall_data.load(tmp_path, ["fall-01"])


def test_images_after_the_end_of_the_time_file_are_left_out(tmp_path, monkeypatch):
    monkeypatch.setattr(fall_data, "WITHOUT_TIME", {"fall-01": 1})
    dataset(tmp_path, times={1: 0, 2: 33}, labels={1: -1, 2: 1, 10: 1})
    (s,) = fall_data.load(tmp_path, ["fall-01"])
    assert s.frames == (1, 2) and s.labels == (-1, 1)
    # Only the agreed number: a second missing time is still an error.
    dataset(tmp_path, times={1: 0}, labels={})
    with pytest.raises(ValueError, match="1 of 2 images have no time"):
        fall_data.load(tmp_path, ["fall-01"])


def test_unreadable_image(tmp_path):
    dataset(tmp_path, frames=(1,))
    make_zip(tmp_path / "fall-01-cam0-rgb.zip", {"x/fall-01-cam0-rgb-001.png": b"nonsense"})
    (s,) = fall_data.load(tmp_path, ["fall-01"])
    with pytest.raises(ValueError, match="image 1"):
        list(fall_data.images(s, tmp_path))


# ---------- download ----------


def good_zip() -> bytes:
    import io

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("a.png", b"A" * 100)
    return buffer.getvalue()


class FakeCurl:
    def __init__(self, data=b"", returncode=0, stderr=""):
        self.data, self.returncode, self.stderr, self.calls = data, returncode, stderr, []

    def run(self, command, capture_output, text):
        self.calls.append(command)
        with open(command[command.index("-o") + 1], "ab") as file:
            file.write(self.data)
        return subprocess.CompletedProcess(command, self.returncode, "", self.stderr)


@pytest.fixture
def curl(monkeypatch):
    def install(*args, **kwargs):
        fake = FakeCurl(*args, **kwargs)
        monkeypatch.setattr(get_urfall, "subprocess", fake)
        return fake

    return install


def test_download_resumes_and_keeps_finished_files(tmp_path, curl):
    data = good_zip()
    (tmp_path / "x.zip.part").write_bytes(data[:30])
    fake = curl(data[30:])
    assert get_urfall.fetch("x.zip", tmp_path) is None
    command = fake.calls[0]
    assert command[0] == "curl" and command[command.index("-C") + 1] == "-"
    assert command[-1] == get_urfall.URL + "x.zip" and {"-fsSL", "--retry", "--speed-time"} <= set(command)
    assert (tmp_path / "x.zip").read_bytes() == data and not (tmp_path / "x.zip.part").exists()
    assert get_urfall.fetch("x.zip", tmp_path) is None and len(fake.calls) == 1


@pytest.mark.parametrize(
    "returncode, stderr, text",
    [
        (6, "curl: (6) Could not resolve host\n", "resolve host"),
        (28, "", "curl ended with 28"),
        (23, "curl: (23) No space left on device", "No space left"),
    ],  # fmt: skip
)
def test_download_failure_keeps_the_partial_file(tmp_path, curl, returncode, stderr, text):
    curl(b"half", returncode, stderr)
    assert text in get_urfall.fetch("x.zip", tmp_path)
    assert (tmp_path / "x.zip.part").read_bytes() == b"half" and not (tmp_path / "x.zip").exists()


def damaged_zip() -> bytes:
    return good_zip().replace(b"A" * 100, b"B" * 100)  # wrong CRC


@pytest.mark.parametrize(
    "name, data",
    [("x.zip", b"<html>error</html>"), ("x.zip", good_zip()[:50]), ("x.zip", damaged_zip()),
     ("x.csv", b"<!DOCTYPE html>"), ("x.csv", b"")],
    ids=["html-as-zip", "cut", "crc", "html-as-csv", "empty"],
)  # fmt: skip
def test_bad_download_is_rejected_and_removed(tmp_path, curl, name, data):
    curl(data)
    assert get_urfall.fetch(name, tmp_path).startswith(name)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("data", [good_zip()[:50], damaged_zip()], ids=["cut", "crc"])
def test_check_rejects_a_broken_zip_under_its_final_name(tmp_path, data):
    (tmp_path / "x.zip").write_bytes(data)
    with pytest.raises(ValueError):
        get_urfall.check(tmp_path / "x.zip")


def test_checksums_written_once_then_compared(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(get_urfall, "names", lambda: ["a", "b"])
    (tmp_path / "a").write_bytes(b"1")
    (tmp_path / "b").write_bytes(b"2")
    sums = tmp_path / "sums.json"
    assert get_urfall.verify(tmp_path, sums) == 0
    first = sums.read_bytes()
    assert json.loads(first)["files"]["a"] == sha256(tmp_path / "a")
    assert get_urfall.verify(tmp_path, sums) == 0
    (tmp_path / "b").write_bytes(b"changed")
    assert get_urfall.verify(tmp_path, sums) == 1 and sums.read_bytes() == first
    assert "['b']" in capsys.readouterr().out


def test_name_list():
    names = get_urfall.names()
    assert len(names) == len(set(names)) == 2 + 70 + 70


@pytest.mark.parametrize("error, code, checked", [(None, 0, 1), ("x: lost network", 1, 0)])
def test_main_verifies_only_a_complete_download(tmp_path, monkeypatch, error, code, checked):
    calls = []
    monkeypatch.setattr(get_urfall, "FOLDER", tmp_path / "data")
    monkeypatch.setattr(get_urfall, "fetch", lambda name: error)
    monkeypatch.setattr(get_urfall, "verify", lambda *a: calls.append(a) or 0)
    assert get_urfall.main() == code and len(calls) == checked


# ---------- boxes ----------


class FakeBackend:
    def __init__(self, folder, threads):
        self.options = {"num_threads": threads}

    def infer(self, blob):
        out = np.zeros((84, candidate_count(INPUT_SIZES[320])), np.float32)
        out[:5, 0] = 160, 128, 50, 100, 0.87654321
        return out


def test_box_format():
    p = Detection(*np.array([1.26, 2.0, 3.04, 4.0, 0.123456], np.float32))
    row = detect_boxes.as_list(detect_boxes.float_box(p))
    assert row == [1.3, 2.0, 3.0, 4.0, float(np.float32(0.123456))] and all(type(v) is float for v in row)
    json.dumps(row)


@pytest.fixture
def boxes_run(tmp_path, monkeypatch):
    sums = tmp_path / "sums.json"
    sums.write_text("{}")
    sequence = fall_data.Sequence("fall-01", True, (1, 2), (0.0, 0.033), (-1, 1))
    state = {"commit": "abc", "changed": []}
    monkeypatch.setattr(detect_boxes, "CHECKSUMS", sums)
    monkeypatch.setattr(detect_boxes, "require_unchanged", lambda files: None)
    monkeypatch.setattr(detect_boxes, "RAW_BOXES", tmp_path / "raw")
    monkeypatch.setattr(detect_boxes, "git_state", lambda: state)
    monkeypatch.setattr(detect_boxes, "model_files", lambda: {})
    monkeypatch.setattr(detect_boxes, "BACKENDS", {"ncnn": FakeBackend})
    monkeypatch.setattr(detect_boxes, "Pi", lambda: types.SimpleNamespace(describe=lambda: {}))
    monkeypatch.setattr(detect_boxes.cv2, "setNumThreads", lambda n: None)
    monkeypatch.setattr(fall_data, "load", lambda: [sequence])
    monkeypatch.setattr(fall_data, "images", lambda s: [np.zeros((480, 640, 3), np.uint8)] * len(s.frames))
    monkeypatch.setattr(sys, "argv", ["detect_boxes.py", str(SCENARIO), "--size", "320"])
    return types.SimpleNamespace(sums=sums, state=state, raw=tmp_path / "raw")


def test_boxes_record(boxes_run):
    assert detect_boxes.main() == 0
    (path,) = boxes_run.raw.iterdir()
    record = json.loads(path.read_text())
    assert path.stem == record["run_id"] and record["commit"] == "abc"
    assert record["dataset_checksums_sha256"] == sha256(boxes_run.sums)
    assert record["settings"] == tomllib.loads(SCENARIO.read_text())["boxes"]
    frames = record["boxes"]["fall-01"]
    assert len(frames) == 2 and len(frames[0][0]) == 5 and frames[0][0][4] == pytest.approx(0.8765, abs=1e-4)
    assert "--size 320" in record["command"]


@pytest.mark.parametrize("problem", ["dirty", "incomplete"])
def test_boxes_refused(boxes_run, capsys, problem):
    if problem == "dirty":
        boxes_run.state["changed"] = ["x.py"]
    else:
        boxes_run.sums.unlink()
    assert detect_boxes.main() == 2
    assert "refused" in capsys.readouterr().err and not boxes_run.raw.exists()


def test_files_must_be_the_recorded_ones(tmp_path):
    (tmp_path / "a.csv").write_text("1,2")
    sums = tmp_path / "sums.json"
    sums.write_text(json.dumps({"files": {"a.csv": sha256(tmp_path / "a.csv")}}))
    get_urfall.require_unchanged(["a.csv"], tmp_path, sums)
    (tmp_path / "a.csv").write_text("1,3")
    with pytest.raises(ValueError, match="a.csv"):
        get_urfall.require_unchanged(["a.csv"], tmp_path, sums)
