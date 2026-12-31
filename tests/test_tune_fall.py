"""Tuning of the fall rule on made-up sequences and boxes."""

import dataclasses
import json
import sys
import tomllib
from pathlib import Path

import pytest

import fall_data
import tune_fall
from common import sha256
from vision.fall import Fall, FallParams

SCENARIO_PATH = Path(__file__).parents[1] / "eval" / "scenarios" / "m3-fall.toml"
SCENARIO = tomllib.loads(SCENARIO_PATH.read_text())
EVALUATION = SCENARIO["evaluation"]
STAND = [100.0, 100.0, 180.0, 300.0, 0.9]
LYING = [60.0, 260.0, 260.0, 320.0, 0.9]
SMALL = SCENARIO | {
    "grid": {
        "down_ratio": [1.0],
        "drop_fraction": [0.3, 0.45, 0.6],
        "drop_s": [0.8],
        "conf": [0.25],
        "lost_counts": [True, False],
    }  # fmt: skip
}


def seq(name, n=60, rate=30, lying_from=None):
    times = tuple(round(i / rate, 3) for i in range(n))
    labels = tuple(1 if lying_from is not None and t >= lying_from else -1 for t in times)
    frames = tuple(range(1, n + 1))
    return fall_data.Sequence(name, name.startswith("fall"), frames, times, labels)


def boxes_for(s, change_at=1.0, to=LYING):
    return [[STAND if t < change_at else to] for t in s.times]


def data():
    """6 falls, 4 activities with a quick half drop (a low drop limit is fooled), 4 quiet ones."""
    half = [100.0, 210.0, 300.0, 320.0, 0.9]  # down, dropped by 0.55 heights
    sequences, boxes = [], {}
    for i in range(1, 7):
        sequences.append(seq(f"fall-{i:02}", lying_from=1.1))
        boxes[sequences[-1].name] = boxes_for(sequences[-1])
    for i in range(1, 9):
        s = seq(f"adl-{i:02}", lying_from=1.1 if i <= 4 else None)
        sequences.append(s)
        boxes[s.name] = boxes_for(s, to=half) if i <= 4 else [[STAND] for _ in s.times]
    return sequences, boxes


@pytest.mark.parametrize("max_fps, kept", [(15, 30), (10, 20), (None, 60), (30, 60)])
def test_thinning_with_millisecond_times(max_fps, kept):
    s = seq("adl-01")
    track = tune_fall.make_track(s, boxes_for(s), max_fps, 0)
    assert len(track.times) == len(track.labels) == len(track.people) == kept
    assert set(track.times) <= set(s.times)


@pytest.mark.parametrize("name", ["fall-01", "adl-01"])
@pytest.mark.parametrize("max_fps, added", [(15, 45), (10, 30), (None, 90)])
def test_extension_for_falls_and_activities(name, max_fps, added):
    s = seq(name, lying_from=1.5)
    plain = tune_fall.make_track(s, boxes_for(s), max_fps, 0)
    track = tune_fall.make_track(s, boxes_for(s), max_fps, 3.0)
    assert len(track.times) - len(plain.times) == added
    assert track.people[-added:] == ((),) * added and set(track.labels[-added:]) == {None}
    assert track.times[-1] == pytest.approx(plain.times[-1] + 3.0)
    assert track.first_lying_s == 1.5 and track.has_lying


def test_box_count_must_match():
    s = seq("adl-01")
    with pytest.raises(ValueError, match="adl-01"):
        tune_fall.make_track(s, boxes_for(s)[:-1], 15, 0)


def rule_with_drops(monkeypatch, *drops):
    class Rule:
        down = False

        def __init__(self, params):
            self.pending = list(drops)

        def update(self, t, people):
            return Fall(self.pending.pop(0), t) if self.pending else None

    monkeypatch.setattr(tune_fall, "FallRule", Rule)


@pytest.mark.parametrize(
    "name, drops, correct, extra",
    [
        ("fall-01", [3.0], True, 0),  # 2 s before the first lying frame
        ("fall-01", [6.0], True, 0),  # 1 s after it
        ("fall-01", [2.9], False, 1),
        ("fall-01", [6.1], False, 1),
        ("fall-01", [1.0, 5.0, 5.5], True, 2),
        ("fall-01", [], False, 0),
        ("adl-01", [], True, 0),
        ("adl-01", [5.0, 6.0], False, 2),
    ],
)
def test_event_window_and_extra_alarms(monkeypatch, name, drops, correct, extra):
    rule_with_drops(monkeypatch, *drops)
    s = seq(name, n=10, rate=1, lying_from=5.0)
    o = tune_fall.judge(
        tune_fall.make_track(s, boxes_for(s), None, 0), tune_fall.grid(SCENARIO)[0], EVALUATION
    )
    assert (o.correct, o.false_alarms, o.found is not None) == (correct, extra, correct and bool(drops))


def test_folds_are_balanced_and_deterministic():
    kinds = [(True, True)] * 30 + [(False, True)] * 16 + [(False, False)] * 24
    tracks = [tune_fall.Track(str(i), f, ly, None, (), (), ()) for i, (f, ly) in enumerate(kinds)]
    fold = tune_fall.folds(tracks, 5)
    assert fold == tune_fall.folds(tracks, 5)
    for kind in set(kinds):
        counts = [sum(k == kind and f == n for k, f in zip(kinds, fold, strict=True)) for n in range(5)]
        assert max(counts) - min(counts) <= 1
    assert [fold.count(n) for n in range(5)] == [14] * 5


def test_grid_is_complete_and_strictest_first():
    g = tune_fall.grid(SCENARIO)
    assert len(set(g)) == len(g) == 3 * 3 * 3 * 2 * 2
    assert g[0] == FallParams(0.8, 0.6, 0.6, 0.25, False, 2.0, 1.0, 2.0)


def test_selection_and_ties():
    s = seq("fall-01", lying_from=1.0)
    fall = tune_fall.make_track(s, boxes_for(s), 15, 0)
    other = tune_fall.Track("adl-01", False, False, None, (), (), ())
    yes, no = (tune_fall.Outcome(v, None, 0, (), ()) for v in (True, False))
    select = tune_fall.select
    tracks = [fall, other]
    assert select(tracks, {"strict": [yes, no], "loose": [yes, no]}, [0, 1]) == "strict"
    assert select(tracks, {"specific": [no, yes], "sensitive": [yes, no]}, [0, 1]) == "sensitive"
    assert select(tracks, {"a": [yes, no], "b": [yes, yes]}, [0, 1]) == "b"


@pytest.fixture(scope="module")
def tuned():
    sequences, boxes = data()
    return sequences, boxes, tune_fall.tune(sequences, boxes, SMALL)


def test_tune_result(tuned):
    sequences, _, result = tuned
    assert result["final_limits"]["drop_fraction"] == 0.6
    assert result["final_limits"]["lost_counts"] is False
    assert result["final_limits_on_edge_of_grid"] == ["drop_fraction"]
    assert result["cross_validated"]["sensitivity"]["n"] == 6
    assert result["cross_validated"]["specificity"]["n"] == 8
    assert result["cross_validated"]["specificity_activities_with_lying"]["n"] == 4
    assert result["lying_frames_per_fall"]["fall-01"] == sequences[0].labels.count(1)
    assert len(result["limits_per_fold"]) == 5 and set(result["fold_of_sequence"].values()) == set(range(5))
    assert result["same_limits_without_extension"]["sensitivity"]["correct"] == 0
    json.dumps(result)


@pytest.mark.parametrize("fold", range(5))
def test_held_out_sequences_do_not_choose_their_limits(tuned, fold):
    sequences, boxes, result = tuned
    held = {name for name, k in result["fold_of_sequence"].items() if k == fold}
    ruined = {n: [[] for _ in b] if n in held else b for n, b in boxes.items()}
    again = tune_fall.tune(sequences, ruined, SMALL)
    assert again["limits_per_fold"][fold] == result["limits_per_fold"][fold]


def test_frame_metrics_by_hand():
    stand, nobody = (tune_fall.Detection(*STAND),), ()
    labels = (1, 1, 1, -1, -1, -1, -1, 0, None)
    down = (True, True, False, True, False, False, False, True, True)
    people = (stand, nobody, nobody, stand, stand, nobody, stand, nobody, nobody)
    track = tune_fall.Track("fall-01", True, True, 0.0, (), labels, people)
    m = tune_fall.frame_metrics(
        [track], [tune_fall.Outcome(True, None, 0, down, tuple(bool(p) for p in people))]
    )
    assert (m["tp"], m["fn"], m["fp"], m["tn"]) == (2, 1, 1, 3)
    assert m["precision"] == m["recall"] == m["f1"] == pytest.approx(2 / 3)
    assert m["frames_without_any_box"] == {"lying": 2, "not_lying": 1}


def test_boxes_below_the_limit_count_as_not_detected():
    weak = (tune_fall.Detection(0, 0, 10, 20, 0.2),)
    track = tune_fall.Track("adl-01", False, False, None, (0.0,), (-1,), (weak,))
    p = tune_fall.grid(SCENARIO)[0]
    assert p.conf == 0.25 and tune_fall.judge(track, p, SCENARIO["evaluation"]).detected == (False,)


def test_fall_without_a_lying_label_is_refused():
    sequences, boxes = data()
    first = dataclasses.replace(sequences[0], labels=(None,) * len(sequences[0].labels))
    with pytest.raises(ValueError, match="without a lying label"):
        tune_fall.tune([first, *sequences[1:]], boxes, SMALL)


def test_frame_metrics_without_positives():
    m = tune_fall.frame_metrics([], [])
    assert m["precision"] is None and m["recall"] is None and m["f1"] == 0.0
    assert tune_fall.proportion([]) is None


@pytest.mark.parametrize(
    "k, n, low, high",
    # z = 1.959964: 8/10 by hand is (0.992073 -+ 0.313617) / 1.384146
    [(8, 10, 0.490162, 0.943318), (0, 10, 0.0, 0.277533), (10, 10, 0.722467, 1.0)],
)
def test_wilson(k, n, low, high):
    assert tune_fall.wilson(k, n) == pytest.approx([low, high], abs=1e-5)


@pytest.fixture
def cli(tmp_path, monkeypatch):
    sequences, boxes = data()
    sums = tmp_path / "sums.json"
    sums.write_text("{}")
    scenario = tmp_path / "m3.toml"
    scenario.write_text(SCENARIO_PATH.read_text())
    raw = {"dataset_checksums_sha256": sha256(sums), "settings": SCENARIO["boxes"], "boxes": boxes,
           "size": 320, "commit": "boxcommit"}  # fmt: skip
    state = {"commit": "abc", "changed": []}
    monkeypatch.setattr(tune_fall, "CHECKSUMS", sums)
    monkeypatch.setattr(tune_fall, "require_unchanged", lambda files: None)
    monkeypatch.setattr(tune_fall, "DERIVED_FALL", tmp_path / "derived")
    monkeypatch.setattr(tune_fall, "git_state", lambda: state)
    monkeypatch.setattr(fall_data, "load", lambda: sequences)
    monkeypatch.setattr(tune_fall, "grid", lambda s, g=tune_fall.grid: g(SMALL))

    def run():
        path = tmp_path / "boxes with space.json"
        path.write_text(json.dumps(raw))
        return tune_fall.main([str(scenario), str(path)]), path

    return run, raw, state, scenario, tmp_path / "derived"


def test_provenance(cli):
    run, _, _, scenario, derived = cli
    code, path = run()
    assert code == 0
    out = json.loads((derived / path.name).read_text())
    p = out["provenance"]
    assert p["script"] == "eval/scripts/tune_fall.py" and p["commit"] == "abc"
    assert p["raw_file"] == path.name and p["raw_commit"] == "boxcommit"
    assert p["raw_sha256"] == sha256(path) and p["scenario_sha256"] == sha256(scenario)
    assert p["command"].startswith(Path(sys.executable).name) and f"'{path}'" in p["command"]
    assert out["size"] == 320 and out["target"] == SCENARIO["target"]


@pytest.mark.parametrize(
    "problem, message",
    [
        ("dirty", "uncommitted"),
        ("dataset", "another copy"),
        ("settings", "other settings"),
        ("short", "frames with boxes"),
    ],  # fmt: skip
)
def test_refusals(cli, capsys, problem, message):
    run, raw, state, _, derived = cli
    if problem == "dirty":
        state["changed"] = ["a.py"]
    elif problem == "dataset":
        raw["dataset_checksums_sha256"] = "0"
    elif problem == "settings":
        raw["settings"] = SCENARIO["boxes"] | {"iou": 0.5}
    else:
        raw["boxes"]["fall-01"] = raw["boxes"]["fall-01"][:-1]
    assert run()[0] == 2
    assert message in capsys.readouterr().err and not derived.exists()
