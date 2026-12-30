"""The benchmark and the correctness check with a fake Pi, camera and models.

Nothing is timed for real and nothing is written outside tmp_path.
"""

import errno
import json
import signal
import subprocess
import threading
import tomllib
import types
from datetime import UTC, datetime, timedelta
from pathlib import Path

import cv2
import numpy as np
import pytest
from conftest import FakeSource

import analyze_detector
import bench_detector as bench
import check_detector
import vision.detector
from common import file_checksums
from vision.detector import INPUT_SIZES, Detection, candidate_count
from vision.frames import CameraLost

SCENARIO = Path(__file__).parents[1] / "eval" / "scenarios" / "m2-detector.toml"
CONDITIONS = tomllib.loads(SCENARIO.read_text())["conditions"]
S = 1_000_000_000


class FakePi:
    def __init__(self):
        self.flags, self.gov, self.claude, self.busy, self.temp = 0, "ondemand", [], 2.0, 50.0
        self.after_run_error = None
        self.run_over = False

    def throttled(self):
        if self.after_run_error and self.run_over and threading.current_thread() is threading.main_thread():
            raise self.after_run_error
        return self.flags

    def clock_mhz(self):
        return 2400

    def temp_c(self):
        return self.temp

    def governor(self):
        return self.gov

    def cpu_percent(self):
        return self.busy

    def claude_pids(self):
        return self.claude

    def describe(self):
        return {"hardware": {"model": "fake"}, "software": {"kernel": "fake"}}


@pytest.fixture
def signals():
    saved = {s: signal.getsignal(s) for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)}
    yield
    for sig, handler in saved.items():
        signal.signal(sig, handler)


# ---------- scenario and plan ----------


def test_plan_holds_every_configuration_once_per_repetition():
    matrix = tomllib.loads(SCENARIO.read_text())["matrix"]
    jobs = bench.plan(matrix)
    everything = {(r, s) for r in ("onnx", "ncnn") for s in INPUT_SIZES}
    assert len(jobs) == 24
    for repetition in (1, 2, 3):
        block = [j for j in jobs if j["repetition"] == repetition]
        assert sorted(j["position"] for j in block) == list(range(1, 9))
        assert {(j["runtime"], j["size"]) for j in block} == everything
    assert jobs == bench.plan(matrix)
    assert jobs != bench.plan({**matrix, "seed": matrix["seed"] + 1})


# ---------- conditions ----------


@pytest.mark.parametrize(
    "attribute, value, message",
    [
        ("flags", 0x1, "undervoltage"),
        ("flags", 0x10000, "undervoltage"),
        ("gov", "performance", "governor"),
        ("claude", [123], "Claude Code.*123"),
        ("busy", 10.5, "other programs"),
    ],
)
def test_each_condition_refuses(attribute, value, message):
    pi = FakePi()
    setattr(pi, attribute, value)
    with pytest.raises(bench.Refused, match=message):
        bench.check_conditions(pi, CONDITIONS)


@pytest.mark.parametrize("flags", [0, 0x2, 0x4, 0x8, 0xE000E])
def test_heat_does_not_refuse(flags):
    pi = FakePi()
    pi.flags, pi.temp, pi.busy = flags, 85.0, 10.0
    assert bench.check_conditions(pi, CONDITIONS)["throttled"] == flags


class Clock:
    """Fake time: waiting on the stop event is what moves it."""

    def __init__(self, stop_after=None):
        self.now, self.stop_after, self.stopped = 0.0, stop_after, False

    def monotonic(self):
        return self.now

    def is_set(self):
        return self.stopped

    def wait(self, seconds):
        self.now += seconds
        self.stopped = self.stop_after is not None and self.now >= self.stop_after


def cool(monkeypatch, temp, stop_after=None):
    clock, pi = Clock(stop_after), FakePi()
    monkeypatch.setattr(bench, "time", clock)
    pi.temp_c = lambda: temp(clock.now)
    return bench.cool_down(pi, CONDITIONS, clock), clock.now


@pytest.mark.parametrize(
    "temp, expected",
    [
        (lambda t: 50.0, (50.0, 60)),  # the minimum pause, even when cool
        (lambda t: 80.0 if t < 100 else 65.0, (65.0, 100)),
    ],
)
def test_cool_down(monkeypatch, temp, expected):
    assert cool(monkeypatch, temp) == expected


def test_cool_down_times_out(monkeypatch):
    with pytest.raises(bench.Refused, match="still 80.0 C after 602 s"):
        cool(monkeypatch, lambda t: 80.0)


def test_cool_down_ends_on_stop(monkeypatch):
    assert cool(monkeypatch, lambda t: 80.0, stop_after=10) == (80.0, 10)


# ---------- one run ----------


class FakeDetector:
    def __init__(self, fail_after=None):
        self.calls, self.fail_after = 0, fail_after

    def preprocess(self, image):
        return image, None

    def infer(self, blob):
        self.calls += 1
        if self.fail_after and self.calls > self.fail_after:
            raise RuntimeError("inference broke")

    def postprocess(self, raw, box, image):
        return ["person"], 3


def measure(monkeypatch, script, detector=None, stop=None, warmup=2, duration=3):
    """Every read takes one fake second."""
    now = [0]
    monkeypatch.setattr(bench, "time", types.SimpleNamespace(monotonic_ns=lambda: now[0]))

    def tick():
        now[0] += S

    source = FakeSource([tick if item is None else item for item in script])
    return bench.measure(source, detector or FakeDetector(), warmup, duration, stop or threading.Event())


def lengths(result):
    return {len(column) for column in result["frames"].values()}


def test_measure_marks_warmup_and_sets_t0(monkeypatch):
    result = measure(monkeypatch, [None] * 5)
    assert result["status"] == "complete" and result["t0_ns"] == 2 * S
    assert result["frames"]["warmup"] == [True, True, False, False, False]
    assert result["frames"]["detections"] == [1] * 5 and result["frames"]["candidates"] == [3] * 5
    assert set(result["frames"]) == set(bench.FRAME_COLUMNS) and lengths(result) == {5}


def test_measure_stop(monkeypatch):
    stop = threading.Event()

    def press_twice():
        stop.set()
        stop.set()

    result = measure(monkeypatch, [None, press_twice], stop=stop)
    assert (result["status"], result["reason"]) == ("aborted", "stopped by the user")
    assert lengths(result) == {2}


@pytest.mark.parametrize(
    "script, fail_after, reason",
    [
        ([None, None, CameraLost("no frame from the camera within 2 s")], None, "CameraLost: no frame"),
        ([None] * 3, 2, "RuntimeError: inference broke"),
    ],
)
def test_measure_failure_is_aborted_with_reason(monkeypatch, script, fail_after, reason):
    result = measure(monkeypatch, script, FakeDetector(fail_after))
    assert result["status"] == "aborted" and result["reason"].startswith(reason)
    assert lengths(result) == {2}


@pytest.mark.parametrize(
    "status, sampled, after, expected",
    [
        ("complete", [0, 0], 0, "complete"),
        ("complete", [0xE, 0xE0000], 0xE0000, "complete"),  # heat
        ("complete", [0, 0x1], 0, "invalid"),
        ("complete", [], 0x10000, "invalid"),
        ("aborted", [0x1], 0x10001, "aborted"),
    ],
)
def test_judge(status, sampled, after, expected):
    result = {"status": status, "reason": "x" if status == "aborted" else None}
    bench.judge(result, {"throttled": sampled}, {"throttled": after, "claude_pids": []}, True)
    assert result["status"] == expected
    assert (
        result["reason"]
        == {"complete": None, "invalid": "undervoltage during the run", "aborted": "x"}[expected]
    )


def test_sampler_counts_failed_reads():
    pi = FakePi()

    def missing():
        raise FileNotFoundError("vcgencmd")

    pi.clock_mhz = missing
    sampler = bench.Sampler(pi, interval_s=0.001)
    sampler.start()
    samples = sampler.finish()
    assert samples["errors"] >= 1 and samples["t_ns"] == samples["temp_c"] == []


# ---------- the measuring process ----------


def test_child_closes_the_camera_when_frames_stop(monkeypatch, tmp_path, picam, signals):
    class Backend:
        options = {"fake": True}

        def __init__(self, folder, threads):
            pass

        def infer(self, blob):
            return np.zeros((84, candidate_count((blob.shape[3], blob.shape[2]))), np.float32)

    monkeypatch.setitem(vision.detector.BACKENDS, "onnx", Backend)
    monkeypatch.setattr(cv2, "setNumThreads", lambda n: None)
    picam.errors["wait"] = TimeoutError()
    run = {"warmup_s": 0, "duration_s": 1, "threads": 4, "conf": 0.25, "iou": 0.45}
    output = tmp_path / "out.json"
    assert bench.child({"runtime": "onnx", "size": 320, "run": run}, output) == 0
    result = json.loads(output.read_text())
    assert result["status"] == "aborted" and "CameraLost" in result["reason"]
    assert picam.cameras[0].closed == 1 and result["runtime_options"] == {"fake": True}


def stand_in(monkeypatch, tmp_path, body):
    """Replaces the script that run_child starts. argv: --child JOB OUTPUT."""
    script = tmp_path / "child.py"
    script.write_text("import json, pathlib, signal, sys, time\noutput = pathlib.Path(sys.argv[3])\n" + body)
    monkeypatch.setattr(bench, "__file__", str(script))


def fast_time(monkeypatch, step):
    """Each look at the clock takes `step` fake seconds; sleeping is 10 ms real."""
    import time

    now = [0.0]

    def monotonic():
        now[0] += step
        return now[0]

    fake = types.SimpleNamespace(monotonic=monotonic, sleep=lambda s: time.sleep(0.01))
    monkeypatch.setattr(bench, "time", fake)


JOB = {"run": {"warmup_s": 10, "duration_s": 60}}


def test_child_result_is_returned(monkeypatch, tmp_path):
    stand_in(monkeypatch, tmp_path, "output.write_text(json.dumps({'status': 'complete'}))")
    fast_time(monkeypatch, 0.001)
    assert bench.run_child(JOB, threading.Event()) == {"status": "complete"}


@pytest.mark.parametrize("body, code", [("sys.exit(3)", 3), ("pass", 0)])
def test_child_that_dies_gives_aborted(monkeypatch, tmp_path, body, code):
    stand_in(monkeypatch, tmp_path, body)
    fast_time(monkeypatch, 0.001)
    result = bench.run_child(JOB, threading.Event())
    assert result["status"] == "aborted" and result["reason"].endswith(f"code {code}")
    assert result["frames"] is None and result["t0_ns"] is None


def test_hanging_child_is_killed(monkeypatch, tmp_path):
    stand_in(monkeypatch, tmp_path, "time.sleep(20)")
    fast_time(monkeypatch, 50)  # past the limit of 190 s after a few looks
    result = bench.run_child(JOB, threading.Event())
    assert (result["status"], result["reason"]) == ("aborted", "the run did not end in time")


@pytest.mark.parametrize("obeys", [True, False])
def test_stop_reaches_the_child_once(monkeypatch, tmp_path, obeys):
    ready = tmp_path / "ready"
    handler = (
        "lambda *a: (output.write_text(json.dumps({'status': 'aborted', 'reason': 'stopped'})), sys.exit(0))"
        if obeys
        else "signal.SIG_IGN"
    )
    stand_in(
        monkeypatch,
        tmp_path,
        f"signal.signal(signal.SIGTERM, {handler})\npathlib.Path({str(ready)!r}).touch()\ntime.sleep(20)",
    )
    terminated = []
    real = subprocess.Popen.terminate
    monkeypatch.setattr(subprocess.Popen, "terminate", lambda self: (terminated.append(1), real(self)))
    fast_time(monkeypatch, 0.5)  # 30 s grace = 60 looks
    stop = types.SimpleNamespace(is_set=ready.exists)  # stays set, like a button held down
    result = bench.run_child(JOB, stop)
    assert result["status"] == "aborted" and len(terminated) == 1
    assert result["reason"] == ("stopped" if obeys else "the run did not end in time")


# ---------- series and trial ----------


def complete(t0=S):
    """Two measured frames, enough for the analysis."""
    frames = {name: [0, 0] for name in bench.FRAME_COLUMNS}
    frames["warmup"] = [False, False]
    for name in ("t_sensor_ns", "t_read_start_ns", "t_received_ns", "t_pre_ns", "t_infer_ns", "t_done_ns"):
        frames[name] = [t0 + 1, t0 + S // 30]
    return {"status": "complete", "reason": None, "t0_ns": t0, "frames": frames, "runtime_options": {}}


class Rig:
    def __init__(self, tmp_path, monkeypatch):
        self.pi, self.stop, self.raw = FakePi(), threading.Event(), tmp_path / "raw"
        self.git = {"commit": "abc", "changed": []}
        self.scenario = tmp_path / "m2.toml"
        self.scenario.write_text(SCENARIO.read_text().replace("cooldown_min_s = 60", "cooldown_min_s = 0"))
        self.models = tmp_path / "models"
        folder = self.models / "onnx-640"
        folder.mkdir(parents=True)
        (folder / "model.onnx").write_bytes(b"fake")
        self.code = bench.sha256(bench.DETECTOR)
        self.check(True)
        manifest = {"weights": {}, "precision": "FP32", "versions": {}}
        (self.models / "manifest.json").write_text(json.dumps(manifest))
        monkeypatch.setattr(bench, "MODELS", self.models)
        monkeypatch.setattr(bench, "git_state", lambda: self.git)
        clock = [datetime(2026, 1, 1, tzinfo=UTC)]

        def now(tz):
            clock[0] += timedelta(minutes=2)
            return clock[0]

        monkeypatch.setattr(bench, "datetime", types.SimpleNamespace(now=now))
        self.started = []

    def check(self, passed):
        files = {"onnx-640": file_checksums(self.models / "onnx-640")}
        result = {"passed": passed, "files": files, "detector_sha256": self.code}
        (self.models / "check.json").write_text(json.dumps(result))

    def start(self, outcomes=()):
        outcomes = list(outcomes)

        def start(job, stop):
            self.started.append((job["runtime"], job["size"], job.get("repetition")))
            self.pi.run_over = True
            return outcomes.pop(0)() if outcomes else complete()

        return start

    def run(self, *outcomes, series="m2-a"):
        return bench.run_series(
            self.scenario, series, self.pi, self.stop, raw=self.raw, start=self.start(outcomes)
        )

    def files(self):
        return sorted(self.raw.glob("*.json"))


@pytest.fixture
def rig(tmp_path, monkeypatch):
    return Rig(tmp_path, monkeypatch)


def aborted():
    return {
        "status": "aborted",
        "reason": "boom",
        "t0_ns": None,
        "frames": None,
        "runtime_options": None,
    }


def test_full_series_can_be_analysed(rig):
    assert rig.run() == 0
    assert len(rig.files()) == 24
    record = json.loads(rig.files()[0].read_text())
    for key in ("run_id", "commit", "series", "started_utc", "hardware", "software", "scenario", "command"):
        assert record[key], key
    assert record["run_id"] == rig.files()[0].stem and record["samples"]["temp_c"]
    data = analyze_detector.analyze("m2-a", rig.raw)  # the two scripts agree on the format
    assert len(data["runs"]) == 24 and data["missing_runs"] == data["excluded_runs"] == []


def test_resume_skips_complete_repeats_aborted_and_keeps_files(rig):
    assert rig.run(complete, aborted) == 1
    assert len(rig.started) == 2 and len(rig.files()) == 2
    before = {p: p.read_bytes() for p in rig.files()}
    first, failed = rig.started
    rig.started.clear()
    assert rig.run() == 0
    assert rig.started[0] == failed and first not in rig.started and len(rig.started) == 23
    assert len(rig.files()) == 25
    assert all(path.read_bytes() == content for path, content in before.items())
    rig.started.clear()
    assert rig.run() == 0 and rig.started == []


def test_unreadable_file_counts_as_aborted(rig, capsys):
    rig.raw.mkdir()
    broken = rig.raw / "20250101T000000Z_m2-a_onnx-640_r1.json"
    broken.write_text('{"series": "m2-a", "status": "comp')
    assert rig.run() == 0
    assert len(rig.started) == 24 and "not readable" in capsys.readouterr().out
    assert broken.read_text().endswith('"comp')


def test_undervoltage_run_is_stored_as_invalid_and_stops(rig):
    def brownout():
        rig.pi.flags = 0x10000
        return complete()

    assert rig.run(brownout) == 1
    (path,) = rig.files()
    assert json.loads(path.read_text())["status"] == "invalid"


@pytest.mark.parametrize(
    "change",
    ["commit", "scenario", "models", "software"],
)
def test_resume_with_a_different_setup_is_refused(rig, change):
    rig.run(complete, aborted)
    if change == "commit":
        rig.git = {"commit": "def", "changed": []}
    elif change == "scenario":
        rig.scenario.write_text(rig.scenario.read_text() + "\n# edited\n")
    elif change == "models":
        (rig.models / "onnx-640" / "model.onnx").write_bytes(b"other")
        rig.check(True)
    else:
        rig.pi.describe = lambda: {"hardware": {"model": "fake"}, "software": {"kernel": "new"}}
    with pytest.raises(bench.Refused, match=f"different {change}"):
        rig.run()
    assert len(rig.files()) == 2


def test_dirty_tree_is_refused(rig):
    rig.git = {"commit": "abc", "changed": ["src/edge/vision/detector.py"]}
    with pytest.raises(bench.Refused, match="detector.py"):
        rig.run()
    assert rig.started == [] and not rig.raw.exists()


@pytest.mark.parametrize("problem", ["no check", "failed", "changed", "deleted"])
def test_unchecked_models_are_refused(rig, problem):
    if problem == "no check":
        (rig.models / "check.json").unlink()
    elif problem == "failed":
        rig.check(False)
    elif problem == "changed":
        (rig.models / "onnx-640" / "model.onnx").write_bytes(b"other")
    else:
        (rig.models / "onnx-640" / "model.onnx").unlink()
        (rig.models / "onnx-640").rmdir()
    with pytest.raises(bench.Refused, match="check_detector"):
        rig.run()
    assert rig.started == []


def test_bad_conditions_before_a_run_start_nothing(rig):
    rig.pi.claude = [7]
    with pytest.raises(bench.Refused):
        rig.run()
    assert rig.started == [] and rig.files() == []


def test_stop_during_a_run_ends_the_series(rig):
    def interrupted():
        rig.stop.set()
        rig.stop.set()
        return aborted()

    assert rig.run(interrupted) == 1
    assert len(rig.started) == 1 and len(rig.files()) == 1
    assert rig.run() == 1  # stop already pressed: nothing starts
    assert len(rig.started) == 1


def test_write_raw_never_overwrites(tmp_path):
    path = bench.write_raw({"run_id": "a", "n": 1}, tmp_path)
    with pytest.raises(FileExistsError):
        bench.write_raw({"run_id": "a", "n": 2}, tmp_path)
    assert json.loads(path.read_text())["n"] == 1


def test_full_disk_stops_the_series_and_the_run_is_repeated(rig, monkeypatch):
    def full(record, file):
        file.write('{"series": "m2-a", ')
        raise OSError(errno.ENOSPC, "No space left on device")

    with monkeypatch.context() as patch:
        patch.setattr(bench.json, "dump", full)
        with pytest.raises(OSError, match="No space"):
            rig.run()
    assert len(rig.started) == 1
    first = rig.started.pop()
    assert rig.run() == 0 and rig.started[0] == first


def test_run_is_kept_when_the_reading_after_it_fails(rig):
    rig.pi.after_run_error = subprocess.TimeoutExpired("vcgencmd", 5)
    try:
        rig.run()
    except subprocess.TimeoutExpired:
        pass
    assert rig.files(), "the finished run left no raw file"


@pytest.mark.parametrize("status", ["complete", "aborted"])
def test_trial_stores_nothing(rig, monkeypatch, capsys, status):
    def forbidden(*args):
        raise AssertionError("a trial wrote a raw file")

    monkeypatch.setattr(bench, "write_raw", forbidden)
    rig.pi.gov = "performance"  # shown, not refused
    start = rig.start([complete if status == "complete" else aborted])
    code = bench.run_trial(rig.scenario, "onnx-640", rig.pi, rig.stop, start=start)
    out = capsys.readouterr().out
    assert code == (0 if status == "complete" else 1)
    assert "nothing is stored" in out and "NOT met" in out
    assert rig.started == [("onnx", 640, None)]
    assert not rig.raw.exists()


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["s.toml"],
        ["s.toml", "--trial", "--series", "a"],
        ["s.toml", "--series", "a_b"],
        ["s.toml", "--series", "../a"],
    ],
)
def test_main_rejects_bad_arguments(argv):
    with pytest.raises(SystemExit) as exit_info:
        bench.main(argv)
    assert exit_info.value.code == 2


def test_main_refusal_exits_2(rig, monkeypatch, capsys, signals):
    def refuse(*args):
        raise bench.Refused("not now")

    monkeypatch.setattr(bench, "run_series", refuse)
    assert bench.main(["s.toml", "--series", "m2-a"]) == 2
    assert "refused: not now" in capsys.readouterr().err


@pytest.mark.parametrize(
    "after, unchanged, reason",
    [
        ({"throttled": None, "claude_pids": None}, True, None),  # unknown is stored, not judged
        ({"throttled": 0, "claude_pids": [7]}, True, "Claude Code was started during the run"),
        ({"throttled": 0, "claude_pids": []}, False, "code, settings or models changed during the run"),
    ],
)
def test_judge_after_the_run(after, unchanged, reason):
    result = {"status": "complete", "reason": None}
    bench.judge(result, {"throttled": [0]}, after, unchanged)
    assert result == {"status": "invalid" if reason else "complete", "reason": reason}


def test_code_changed_during_a_run_is_invalid(rig):
    def edited():
        rig.git = {"commit": "abc", "changed": ["src/edge/vision/detector.py"]}
        return complete()

    assert rig.run(edited) == 1
    assert json.loads(rig.files()[0].read_text())["status"] == "invalid"


def test_code_changed_between_runs_is_refused(rig, monkeypatch):
    def pull(pi, conditions, stop):
        rig.git = {"commit": "def", "changed": []}
        return 50.0

    monkeypatch.setattr(bench, "cool_down", pull)
    with pytest.raises(bench.Refused, match="changed since the series started"):
        rig.run()
    assert not rig.files() and not rig.started


def test_detector_changed_after_the_check_is_refused(rig):
    rig.code = "older"
    rig.check(True)
    with pytest.raises(bench.Refused, match="run it again"):
        rig.run()
    assert not rig.started


def test_missing_models_folder_is_refused(monkeypatch, tmp_path):
    monkeypatch.setattr(bench, "MODELS", tmp_path / "none")
    with pytest.raises(bench.Refused, match="is missing"), bench.only_one_benchmark():
        pass


@pytest.mark.parametrize("nohup", [True, False])
def test_closed_terminal_stops_unless_nohup(rig, monkeypatch, signals, nohup):
    signal.signal(signal.SIGHUP, signal.SIG_IGN if nohup else signal.SIG_DFL)
    monkeypatch.setattr(bench, "run_series", lambda *args: 0)
    assert bench.main(["s.toml", "--series", "m2-a"]) == 0
    assert (signal.getsignal(signal.SIGHUP) == signal.SIG_IGN) is nohup


def test_second_benchmark_is_refused(rig):
    with bench.only_one_benchmark():
        with pytest.raises(bench.Refused, match="already running"), bench.only_one_benchmark():
            pass
    with bench.only_one_benchmark():
        pass


@pytest.mark.parametrize("config", ["ncnn", "ncnn-100", "tflite-640", "-640"])
def test_unknown_trial_configuration_is_refused(rig, config):
    with pytest.raises(bench.Refused, match="unknown configuration"):
        bench.run_trial(rig.scenario, config, rig.pi, rig.stop, start=rig.start())


# ---------- the correctness check ----------


def person(x1=0.0, y1=0.0, x2=100.0, y2=100.0, score=0.9):
    return Detection(x1, y1, x2, y2, score)


@pytest.mark.parametrize(
    "found, expected, result",
    [
        ([person()], [person()], (1.0, 0.0)),
        ([], [person()], None),
        ([], [], None),
        ([person(), person()], [person()], None),
        ([person(200, 200, 300, 300, 0.5)], [person()], (0.0, 0.4)),
    ],
)
def test_compare(found, expected, result):
    got = check_detector.compare(found, expected)
    assert got == (None if result is None else pytest.approx(result))


@pytest.mark.parametrize("ncnn_shift, passed", [(0, True), (5, False)])
def test_check_gates_the_benchmark(tmp_path, monkeypatch, ncnn_shift, passed):
    def backend(shift):
        class Backend:
            def __init__(self, folder, threads):
                self.size = int(folder.name.split("-")[1])

            def infer(self, blob):
                height, width = blob.shape[2:]
                scale, top = width / 640, (height - 480 * width / 640) / 2
                raw = np.zeros((84, candidate_count((width, height))), np.float32)
                raw[:5, 0] = (200 + shift) * scale, 200 * scale + top, 100 * scale, 200 * scale, 0.9
                return raw

        return Backend

    monkeypatch.setattr(check_detector, "BACKENDS", {"onnx": backend(0), "ncnn": backend(ncnn_shift)})
    files = {}
    for size in INPUT_SIZES:
        for runtime in ("onnx", "ncnn"):
            folder = tmp_path / f"{runtime}-{size}"
            folder.mkdir()
            (folder / "model").write_bytes(b"fake")
            files[folder.name] = file_checksums(folder)
    (tmp_path / "manifest.json").write_text(
        json.dumps({"files": files, "reference": {"conf": 0.25, "iou": 0.45}})
    )
    (tmp_path / "check").mkdir()
    cv2.imwrite(str(tmp_path / "check" / "a.png"), np.zeros((480, 640, 3), np.uint8))
    expected = {str(size): [[150, 100, 250, 300, 0.9]] for size in INPUT_SIZES}
    (tmp_path / "check" / "reference.json").write_text(json.dumps({"a.png": expected}))
    monkeypatch.setattr("sys.argv", ["check_detector.py", "--models", str(tmp_path)])
    assert check_detector.main() == (0 if passed else 1)
    code = bench.sha256(bench.DETECTOR)
    stored = json.loads((tmp_path / "check.json").read_text())
    assert stored == {"passed": passed, "files": files, "detector_sha256": code}
    monkeypatch.setattr(bench, "MODELS", tmp_path)
    if passed:
        assert bench.model_files() == files
    else:
        with pytest.raises(bench.Refused):
            bench.model_files()
