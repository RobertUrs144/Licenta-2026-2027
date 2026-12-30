"""Analysis of synthetic raw files in tmp_path."""

import copy
import json

import pytest

import analyze_detector as analyze
from common import sha256

S, MS = 1_000_000_000, 1_000_000
T0 = 100 * S


def make_run(
    per_window=(15,) * 60,
    runtime="onnx",
    size=640,
    repetition=1,
    status="complete",
    reason=None,
    samples=((0, 0), (30, 0)),  # (seconds after t0, throttle flags)
    skipped=0,
    late=0,
    warmup=0,
    before=0,
    after=0,
    busy=2.0,
):
    """Frames spread evenly in each window. Stages: read 1, pre 2, infer 30, post 3 ms."""
    done = [T0 - S] * warmup
    for k, count in enumerate(per_window):
        done += [T0 + k * S + (i + 1) * S // (count + 1) for i in range(count)]
    done += [T0 + len(per_window) * S + i for i in range(late)]
    n = len(done)
    frames = {
        "seq": list(range(n)),
        "warmup": [i < warmup for i in range(n)],
        "skipped": [skipped] * n,
        "candidates": [4] * n,
        "detections": [1] * n,
        "t_done_ns": done,
        "t_infer_ns": [t - 3 * MS for t in done],
        "t_pre_ns": [t - 33 * MS for t in done],
        "t_received_ns": [t - 35 * MS for t in done],
        "t_read_start_ns": [t - 36 * MS for t in done],
        "t_sensor_ns": [t - 45 * MS for t in done],
    }
    content = {
        "matrix": {"runtimes": ["onnx", "ncnn"], "sizes": [640, 320], "repetitions": 2},
        "run": {"duration_s": len(per_window)},
        "target": {"fps": 15, "window_share": 0.95},
        "setup": {"cooling": "none"},
        "conditions": {"other_cpu_max_percent": 10},
    }
    return {
        "schema": 1,
        "series": "m2-a",
        "run_id": f"id_m2-a_{runtime}-{size}_r{repetition}",
        "commit": "abc",
        "scenario": {"content": content},
        "camera_config_sha256": "c",
        "models": {"m": "1"},
        "conversion": {"precision": "FP32"},
        "hardware": {"model": "fake"},
        "software": {"kernel": "fake"},
        "runtime": runtime,
        "size": size,
        "repetition": repetition,
        "status": status,
        "reason": reason,
        "t0_ns": T0,
        "frames": frames,
        "before": {"temp_c": 50.0, "throttled": before},
        "after": {"throttled": after, "claude_pids": [], "other_cpu_percent": busy},
        "samples": {
            "t_ns": [T0 + s * S for s, _ in samples],
            "temp_c": [60.0 + i for i in range(len(samples))],
            "clock_mhz": [2400 if not flags else 1500 for _, flags in samples],
            "throttled": [flags for _, flags in samples],
        },
    }


def save(raw, run, name=None):
    raw.mkdir(exist_ok=True)
    path = raw / (name or f"{run['run_id']}.json")
    path.write_text(json.dumps(run))
    return path


@pytest.mark.parametrize(
    "offset, windows",
    [
        (-1, [0, 0, 0]),
        (0, [1, 0, 0]),
        (S - 1, [1, 0, 0]),
        (S, [0, 1, 0]),
        (3 * S - 1, [0, 0, 1]),
        (3 * S, [0, 0, 0]),
    ],
)
def test_window_boundaries(offset, windows):
    assert analyze.fps_windows([T0 + offset], T0, 3) == windows


def test_empty_windows_count_and_late_and_warmup_frames_do_not():
    result = analyze.analyze_run(make_run((20, 0, 0, 20), late=5, warmup=7))
    assert (result["frames"], result["fps_mean"], result["fps_min_window"]) == (40, 10.0, 0)
    assert result["share_windows_at_target"] == 0.5 and result["frames_with_person"] == 40


@pytest.mark.parametrize("good, met", [(57, True), (56, False)])
def test_target_share(good, met):
    result = analyze.analyze_run(make_run((15,) * good + (14,) * (60 - good)))
    assert result["share_windows_at_target"] == pytest.approx(good / 60)
    assert result["meets_target_under_m2_conditions"] is met


def test_stage_times():
    result = analyze.analyze_run(make_run())
    expected = {
        "read": 1,
        "preprocess": 2,
        "inference": 30,
        "postprocess": 3,
        "processing": 35,
        "frame_age_at_completion": 45,
    }
    for name, ms in expected.items():
        assert result[name] == {"median_ms": pytest.approx(ms), "p95_ms": pytest.approx(ms)}, name


def test_p95_is_above_the_median():
    values = [MS * v for v in range(1, 101)]
    assert analyze.stage(values) == {"median_ms": pytest.approx(50.5), "p95_ms": pytest.approx(95.05)}


@pytest.mark.parametrize("skipped, limited", [(0, True), (1, False)])
def test_camera_limited(skipped, limited):
    result = analyze.analyze_run(make_run((30,) * 10, skipped=skipped))
    assert result["camera_limited"] is limited
    assert result["capture_rate"] == pytest.approx(30 * (skipped + 1), rel=0.02)


def test_too_few_frames_is_refused():
    with pytest.raises(ValueError, match="fewer than two"):
        analyze.analyze_run(make_run((1, 0)))


@pytest.mark.parametrize(
    "samples, slowed, count, note",
    [
        ([(s, 0) for s in range(10)], False, 0, ""),
        ([(s, 0) for s in range(8)], False, 0, ""),  # just enough samples
        ([(s, 0) for s in range(7)], None, 0, "HEAT DATA INCOMPLETE"),
        (((0, 0), (1, 0x4), (2, 0x8)), True, 2, "SLOWED BY HEAT OR POWER LIMIT 2/3"),
        ([(s, 0x40000) for s in range(10)], False, 0, ""),  # happened earlier, not now
        (((-1, 0x4), (10, 0x4)), None, 0, "HEAT DATA INCOMPLETE"),  # outside the measured time
    ],
)
def test_slowed_down_marks(capsys, samples, slowed, count, note):
    result = analyze.analyze_run(make_run((15,) * 10, samples=samples))
    assert result["slowed_down"] is slowed and result["slowed_down_samples"] == count
    if result["heat_samples"] == 0:
        assert result["temp_max_c"] is None and result["clock_median_mhz"] is None
    analyze.print_table({"runs": [result], "missing_runs": [], "excluded_runs": []})
    row = capsys.readouterr().out.splitlines()[1]
    assert note in row
    if not note:
        assert "SLOWED" not in row and "HEAT DATA" not in row


@pytest.mark.parametrize(
    "before, after, slowed",
    [(0, 0x80000, True), (0x80000, 0x80000, False), (0x80000, 0xC0000, True), (0, None, False)],
)
def test_slowdown_between_samples_is_seen(before, after, slowed):
    samples = [(s, 0) for s in range(10)]
    run = make_run((15,) * 10, samples=samples, before=before, after=after)
    assert analyze.analyze_run(run)["slowed_down"] is slowed


@pytest.mark.parametrize("before, noted", [(0, False), (0x80000, True)])
def test_earlier_slowdown_is_noted(capsys, before, noted):
    run = make_run((15,) * 10, samples=[(s, 0) for s in range(10)], before=before, after=before)
    analyze.print_table({"runs": [analyze.analyze_run(run)], "missing_runs": [], "excluded_runs": []})
    assert ("note: the Pi had slowed down" in capsys.readouterr().out) is noted


@pytest.mark.parametrize("after, noted", [(0, False), (None, True)])
def test_failed_power_check_is_noted(capsys, after, noted):
    data = {"runs": [analyze.analyze_run(make_run(after=after))], "missing_runs": [], "excluded_runs": []}
    analyze.print_table(data)
    assert ("POWER CHECK" in capsys.readouterr().out) is noted


@pytest.mark.parametrize("busy, noted", [(2.0, False), (10, False), (10.1, True), (None, True)])
def test_busy_programs_and_missing_person_are_noted(capsys, busy, noted):
    run = make_run((15,) * 10, busy=busy)
    run["frames"]["detections"][3] = 0
    analyze.print_table({"runs": [analyze.analyze_run(run)], "missing_runs": [], "excluded_runs": []})
    row = capsys.readouterr().out.splitlines()[1]
    assert ("OTHER PROGRAMS" in row) is noted
    assert "person in 149/150 frames" in row


def test_excluded_and_missing_runs_are_listed(tmp_path):
    save(tmp_path, make_run())
    save(tmp_path, make_run(size=320, status="aborted", reason="boom"))
    save(tmp_path, make_run(runtime="ncnn", status="invalid", reason="undervoltage during the run"))
    broken = tmp_path / "x_m2-a_ncnn-320_r1.json"
    broken.write_text("{")
    other = make_run()
    other.update(series="other", commit="zzz")
    save(tmp_path, other, "y_m2-a_other.json")
    data = analyze.analyze("m2-a", tmp_path)
    assert [(r["runtime"], r["size"], r["repetition"]) for r in data["runs"]] == [("onnx", 640, 1)]
    assert sorted(e["status"] for e in data["excluded_runs"]) == ["aborted", "invalid", "unreadable"]
    assert len(data["missing_runs"]) == 7 and "onnx-320 r1" in data["missing_runs"]
    assert set(data["raw_files"]) == {p.name for p in tmp_path.glob("*.json")} - {"y_m2-a_other.json"}
    assert data["raw_files"][broken.name] == sha256(broken)


def test_repeated_run_replaces_the_aborted_one(tmp_path):
    save(tmp_path, make_run(status="aborted", reason="boom"), "1_m2-a_a.json")
    save(tmp_path, make_run(), "2_m2-a_b.json")
    data = analyze.analyze("m2-a", tmp_path)
    assert "onnx-640 r1" not in data["missing_runs"] and len(data["excluded_runs"]) == 1


@pytest.mark.parametrize("key", analyze.SAME_IN_SERIES)
def test_mixed_series_is_refused(tmp_path, key):
    first = make_run()
    save(tmp_path, first)
    second = copy.deepcopy(make_run(size=320))
    if key == "scenario":
        second[key]["content"]["setup"]["cooling"] = "active cooler"
    else:
        second[key] = "different"
    save(tmp_path, second)
    with pytest.raises(ValueError, match=f"in {key}"):
        analyze.analyze("m2-a", tmp_path)


def test_two_complete_runs_of_one_repetition_are_refused(tmp_path):
    save(tmp_path, make_run(), "1_m2-a_a.json")
    save(tmp_path, make_run(), "2_m2-a_b.json")
    with pytest.raises(ValueError, match="two complete runs"):
        analyze.analyze("m2-a", tmp_path)


@pytest.fixture
def clean(monkeypatch):
    state = {"commit": "def", "changed": []}
    monkeypatch.setattr(analyze, "git_state", lambda: state)
    return state


def test_output_has_provenance_and_raw_is_untouched(tmp_path, clean, capsys):
    raw, derived = tmp_path / "raw", tmp_path / "derived"
    path = save(raw, make_run())
    before = path.read_bytes()
    assert analyze.main(["--series", "m2-a"], raw=raw, derived=derived) == 0
    data = json.loads((derived / "m2-a.json").read_text())
    provenance = data["provenance"]
    assert provenance["script"] == "eval/scripts/analyze_detector.py"
    assert provenance["commit"] == "def" and data["measured_commit"] == "abc"
    assert len(provenance["script_sha256"]) == 64 and "--series m2-a" in provenance["command"]
    assert data["raw_files"] == {path.name: sha256(path)} and path.read_bytes() == before
    assert "not the O2 acceptance" in data["note"] and "onnx-640" in capsys.readouterr().out


@pytest.mark.parametrize("dirty, message", [(True, "uncommitted"), (False, "no raw files")])
def test_main_refuses_and_writes_nothing(tmp_path, clean, capsys, dirty, message):
    if dirty:
        clean["changed"] = ["eval/scripts/analyze_detector.py"]
        save(tmp_path / "raw", make_run())
    derived = tmp_path / "derived"
    assert analyze.main(["--series", "m2-a"], raw=tmp_path / "raw", derived=derived) == 2
    assert message in capsys.readouterr().err and not derived.exists()
