"""Chooses the limits of the fall rule on UR Fall and reports the cross-validated result.

  tune_fall.py eval/scenarios/m3-fall.toml results/raw/m3-boxes/<file>.json

Every video is judged with limits chosen without its fold. Writes
results/derived/m3-fall/<raw file name>.json with provenance. Rules: adr/eval/metrics-and-thresholds.md.
"""

import argparse
import itertools
import json
import shlex
import sys
import tomllib
from dataclasses import asdict, dataclass
from pathlib import Path
from statistics import median

import fall_data
from common import ROOT, git_state, sha256
from get_urfall import CHECKSUMS, names, require_unchanged
from vision.detector import Detection
from vision.fall import Fall, FallParams, FallRule

DERIVED_FALL = ROOT / "results" / "derived" / "m3-fall"
JITTER_S = 0.002  # frame times are whole milliseconds


@dataclass(frozen=True, slots=True)
class Track:
    """A sequence with its boxes, as the rule sees it."""

    name: str
    is_fall: bool
    has_lying: bool
    first_lying_s: float | None
    times: tuple[float, ...]
    labels: tuple[int | None, ...]
    people: tuple[tuple[Detection, ...], ...]


@dataclass(frozen=True, slots=True)
class Outcome:
    correct: bool
    found: Fall | None  # the alarm that matches the fall
    false_alarms: int
    down: tuple[bool, ...]
    detected: tuple[bool, ...]  # a box above the score limit of the rule


def wilson(successes: int, n: int, z: float = 1.959964) -> list[float]:
    p, d = successes / n, 1 + z * z / n
    centre, half = p + z * z / (2 * n), z * ((p * (1 - p) + z * z / (4 * n)) / n) ** 0.5
    return [max(0.0, (centre - half) / d), min(1.0, (centre + half) / d)]


def make_track(s: fall_data.Sequence, boxes: list, max_fps: float | None, extension_s: float) -> Track:
    """Thins the frames to max_fps and adds frames without a person at the end."""
    if len(boxes) != len(s.frames):
        raise ValueError(f"{s.name}: {len(boxes)} frames with boxes, {len(s.frames)} images")
    lying = [t for t, label in zip(s.times, s.labels, strict=True) if label == fall_data.LYING]
    step = 1 / max_fps if max_fps else 0
    rows, last = [], None
    for t, label, people in zip(s.times, s.labels, boxes, strict=True):
        if last is None or t - last >= step - JITTER_S:
            rows.append((t, label, tuple(Detection(*p) for p in people)))
            last = t
    step = step or 1 / 30
    rows += [(last + i * step, None, ()) for i in range(1, round(extension_s / step) + 1)]
    times, labels, people = zip(*rows, strict=True)
    return Track(s.name, s.is_fall, bool(lying), min(lying, default=None), times, labels, people)


def judge(track: Track, params: FallParams, evaluation: dict) -> Outcome:
    rule, alarms, down = FallRule(params), [], []
    for t, people in zip(track.times, track.people, strict=True):
        if fall := rule.update(t, people):
            alarms.append(fall)
        down.append(rule.down)
    found = None
    if track.is_fall:
        earliest = track.first_lying_s - evaluation["drop_before_s"]
        latest = track.first_lying_s + evaluation["drop_after_s"]
        found = next((a for a in alarms if earliest <= a.t_drop <= latest), None)
    detected = tuple(any(p.score >= params.conf for p in people) for people in track.people)
    correct = found is not None if track.is_fall else not alarms
    return Outcome(correct, found, len(alarms) - (found is not None), tuple(down), detected)


def grid(scenario: dict) -> list[FallParams]:
    """All settings in the order that decides ties: larger and faster drop, flatter box, higher score."""
    g = scenario["grid"]
    combinations = itertools.product(
        sorted(g["drop_fraction"], reverse=True),
        sorted(g["drop_s"]),
        sorted(g["down_ratio"]),
        sorted(g["conf"], reverse=True),
        sorted(g["lost_counts"]),
    )
    return [
        FallParams(ratio, fraction, seconds, conf, lost, **scenario["chosen"])
        for fraction, seconds, ratio, conf, lost in combinations
    ]


def folds(tracks: list[Track], count: int) -> list[int]:
    """Fold of every track: falls, activities with lying and other activities spread evenly."""
    order = sorted(range(len(tracks)), key=lambda i: (not tracks[i].is_fall, not tracks[i].has_lying, i))
    result = [0] * len(tracks)
    for position, i in enumerate(order):
        result[i] = position % count
    return result


def rates(tracks: list[Track], outcomes: list[Outcome]) -> tuple[float, float]:
    falls = [o.correct for t, o in zip(tracks, outcomes, strict=True) if t.is_fall]
    others = [o.correct for t, o in zip(tracks, outcomes, strict=True) if not t.is_fall]
    return sum(falls) / len(falls), sum(others) / len(others)


def select(tracks: list[Track], results: dict[FallParams, list[Outcome]], use: list[int]) -> FallParams:
    """Highest sensitivity + specificity, then sensitivity, then the first (strictest) setting."""

    def score(params: FallParams) -> tuple[float, float]:
        sensitivity, specificity = rates([tracks[i] for i in use], [results[params][i] for i in use])
        return round(sensitivity + specificity, 9), sensitivity

    return max(results, key=score)  # max returns the first of equals


def proportion(values: list[bool]) -> dict | None:
    if not values:
        return None
    k, n = sum(values), len(values)
    return {"correct": k, "n": n, "rate": k / n, "wilson_95": wilson(k, n)}


def frame_metrics(tracks: list[Track], outcomes: list[Outcome]) -> dict:
    """Posture of each frame, class fallen: a slow lying down counts as well, without an alarm.

    Neighbouring frames depend on each other, so there is no interval.
    """
    tp = fp = fn = tn = 0
    without_box = {"lying": 0, "not_lying": 0}
    for track, outcome in zip(tracks, outcomes, strict=True):
        for label, down, detected in zip(track.labels, outcome.down, outcome.detected, strict=True):
            if label not in (fall_data.LYING, fall_data.NOT_LYING):
                continue
            lying = label == fall_data.LYING
            tp, fn = tp + (lying and down), fn + (lying and not down)
            fp, tn = fp + (not lying and down), tn + (not lying and not down)
            if not detected:
                without_box["lying" if lying else "not_lying"] += 1
    return {
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "tn": tn,
        "precision": tp / (tp + fp) if tp + fp else None,
        "recall": tp / (tp + fn) if tp + fn else None,
        "f1": 2 * tp / (2 * tp + fp + fn) if tp else 0.0,
        "frames_without_any_box": without_box,
    }


def summarize(tracks: list[Track], outcomes: list[Outcome]) -> dict:
    pairs = list(zip(tracks, outcomes, strict=True))
    offsets = [o.found.t_drop - t.first_lying_s for t, o in pairs if o.found]
    spread = {"median": median(offsets), "min": min(offsets), "max": max(offsets)} if offsets else None
    lying = [o.correct for t, o in pairs if not t.is_fall and t.has_lying]
    return {
        "sensitivity": proportion([o.correct for t, o in pairs if t.is_fall]),
        "specificity": proportion([o.correct for t, o in pairs if not t.is_fall]),
        "specificity_activities_with_lying": proportion(lying),
        "extra_alarms_in_fall_sequences": sum(o.false_alarms for t, o in pairs if t.is_fall),
        "drop_minus_first_lying_frame_s": spread,
        "wrong_sequences": [t.name for t, o in pairs if not o.correct],
        "frames": frame_metrics(tracks, outcomes),
    }


def tune(sequences: list[fall_data.Sequence], boxes: dict, scenario: dict) -> dict:
    evaluation = scenario["evaluation"]
    count, fps, extension = evaluation["folds"], evaluation["max_fps"], evaluation["extension_s"]

    def tracks_for(max_fps: float | None, extension_s: float) -> list[Track]:
        return [make_track(s, boxes[s.name], max_fps, extension_s) for s in sequences]

    tracks = tracks_for(fps, extension)
    if unusable := [t.name for t in tracks if t.is_fall and not t.has_lying]:
        raise ValueError(f"falls without a lying label: {unusable}")
    results = {p: [judge(t, p, evaluation) for t in tracks] for p in grid(scenario)}
    fold = folds(tracks, count)
    everything = list(range(len(tracks)))
    chosen = [select(tracks, results, [i for i in everything if fold[i] != k]) for k in range(count)]
    final = select(tracks, results, everything)

    def held_out(variant: list[Track]) -> dict:
        return summarize(variant, [judge(t, chosen[fold[i]], evaluation) for i, t in enumerate(variant)])

    edges = [
        name
        for name, values in scenario["grid"].items()
        if len(values) > 2 and getattr(final, name) in (min(values), max(values))
    ]
    by_lost = {
        str(lost): max(sum(o.correct for o in r) for p, r in results.items() if p.lost_counts is lost)
        for lost in scenario["grid"]["lost_counts"]
    }
    return {
        "note": "Cross-validated by video. With the extension, UR Fall mainly tests the drop.",
        "activities_with_lying": [t.name for t in tracks if t.has_lying and not t.is_fall],
        "lying_frames_per_fall": {s.name: s.labels.count(fall_data.LYING) for s in sequences if s.is_fall},
        "cross_validated": held_out(tracks),
        "same_limits_without_extension": held_out(tracks_for(fps, 0)),
        "same_limits_at_10_fps": held_out(tracks_for(10, extension)),
        "same_limits_at_full_rate": held_out(tracks_for(None, extension)),
        "limits_per_fold": [asdict(p) for p in chosen],
        "fold_of_sequence": {t.name: k for t, k in zip(tracks, fold, strict=True)},
        "final_limits": asdict(final),
        "final_limits_on_edge_of_grid": edges,
        "final_limits_on_the_tuning_data": summarize(tracks, results[final]),
        "best_correct_on_tuning_data_by_lost_counts": by_lost,
    }


def print_summary(data: dict) -> None:
    for name in ("cross_validated", "same_limits_without_extension"):
        for key in ("sensitivity", "specificity", "specificity_activities_with_lying"):
            if r := data[name][key]:
                low, high = r["wilson_95"]
                print(f"{name}, {key}: {r['correct']}/{r['n']} = {r['rate']:.0%} ({low:.0%} to {high:.0%})")
        print(f"{name}, wrong: {', '.join(data[name]['wrong_sequences']) or 'none'}")
    print("final limits:", data["final_limits"])
    print("on the edge of the grid:", ", ".join(data["final_limits_on_edge_of_grid"]) or "none")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    parser.add_argument("scenario", type=Path)
    parser.add_argument("boxes", type=Path)
    args = parser.parse_args(argv)
    try:
        git = git_state()
        if git["changed"]:
            raise ValueError("uncommitted changes: " + ", ".join(git["changed"]))
        scenario = tomllib.loads(args.scenario.read_text())
        raw = json.loads(args.boxes.read_text())
        if raw["dataset_checksums_sha256"] != sha256(CHECKSUMS):
            raise ValueError("the boxes were made from another copy of the dataset")
        if raw["settings"] != scenario["boxes"]:
            raise ValueError("the boxes were made with other settings")
        require_unchanged([name for name in names() if name.endswith(".csv")])
        data = tune(fall_data.load(), raw["boxes"], scenario)
    except (OSError, ValueError) as e:
        print(f"refused: {e}", file=sys.stderr)
        return 2
    arguments = sys.argv if argv is None else [__file__, *argv]
    data |= {
        "size": raw["size"],
        "target": scenario["target"],
        "provenance": {
            "script": str(Path(__file__).resolve().relative_to(ROOT)),
            "commit": git["commit"],
            "command": shlex.join([Path(sys.executable).name, *arguments]),
            "scenario_sha256": sha256(args.scenario),
            "raw_file": args.boxes.name,
            "raw_sha256": sha256(args.boxes),
            "raw_commit": raw["commit"],
        },
    }
    DERIVED_FALL.mkdir(parents=True, exist_ok=True)
    output = DERIVED_FALL / args.boxes.name
    output.write_text(json.dumps(data, indent=1) + "\n")
    print_summary(data)
    print(f"written to {output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
