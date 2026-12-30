"""Turns the raw files of one M2 series into FPS, stage times and heat figures.

  analyze_detector.py --series m2-a

Writes results/derived/m2-detector/<series>.json with its provenance and prints a table.
The three repetitions are shown separately; they are too few for a confidence interval.
"""

import argparse
import json
import shlex
import sys
from pathlib import Path
from statistics import fmean, median

import numpy as np

from common import DERIVED, RAW, ROOT, git_state, sha256

SLOWED_DOWN = 0x2 | 0x4 | 0x8  # frequency capped, throttled, soft temperature limit
CAMERA_LIMIT_SHARE = 0.95  # chosen: from here on the camera, not the detector, sets the FPS
MIN_SAMPLE_SHARE = 0.8  # chosen: with fewer samples than this per second, heat data is incomplete
SAME_IN_SERIES = ("schema", "commit", "scenario", "camera_config_sha256", "models", "conversion", "hardware",
                  "software")  # fmt: skip


def fps_windows(done_ns: list[int], t0_ns: int, duration_s: int) -> list[int]:
    """Frames finished in each one-second window [t0 + k, t0 + k + 1). Empty windows count as 0."""
    windows = [0] * duration_s
    for t in done_ns:
        k = (t - t0_ns) // 1_000_000_000
        if 0 <= k < duration_s:
            windows[k] += 1
    return windows


def stage(values: list[int]) -> dict:
    ms = np.asarray(values) / 1e6
    return {"median_ms": float(np.median(ms)), "p95_ms": float(np.percentile(ms, 95))}


def analyze_run(run: dict) -> dict:
    content = run["scenario"]["content"]
    duration, target = content["run"]["duration_s"], content["target"]
    t0, columns = run["t0_ns"], run["frames"]
    end = t0 + duration * 1_000_000_000
    kept = [i for i, warm in enumerate(columns["warmup"]) if not warm and columns["t_done_ns"][i] < end]
    if len(kept) < 2:
        raise ValueError(f"{run['run_id']}: fewer than two measured frames")
    f = {name: [column[i] for i in kept] for name, column in columns.items()}

    windows = fps_windows(f["t_done_ns"], t0, duration)
    sensor_s = (f["t_sensor_ns"][-1] - f["t_sensor_ns"][0]) / 1e9
    capture_rate = (len(kept) - 1 + sum(f["skipped"][1:])) / sensor_s
    share = sum(w >= target["fps"] for w in windows) / duration

    def between(start: str, stop: str) -> dict:
        return stage([b - a for a, b in zip(f[start], f[stop], strict=True)])

    samples = run["samples"]
    inside = [i for i, t in enumerate(samples["t_ns"]) if t0 <= t < end]
    temps, clocks, flags = ([samples[k][i] for i in inside] for k in ("temp_c", "clock_mhz", "throttled"))
    slowed = sum(1 for value in flags if value & SLOWED_DOWN)
    # The upper half remembers events since boot, so it also shows slowdowns between two samples.
    before, after = run["before"]["throttled"], run["after"]["throttled"]
    new_events = 0 if after is None else (after & ~before) >> 16 & SLOWED_DOWN
    enough = len(flags) >= MIN_SAMPLE_SHARE * duration
    busy = run["after"]["other_cpu_percent"]
    return {
        "run_id": run["run_id"],
        "runtime": run["runtime"],
        "size": run["size"],
        "repetition": run["repetition"],
        "frames": len(kept),
        "fps_mean": fmean(windows),
        "fps_min_window": min(windows),
        "share_windows_at_target": share,
        "meets_target_under_m2_conditions": share >= target["window_share"],
        "capture_rate": capture_rate,
        "camera_limited": fmean(windows) >= CAMERA_LIMIT_SHARE * capture_rate,
        "skipped_frames": sum(f["skipped"]),
        "read": between("t_read_start_ns", "t_received_ns"),
        "preprocess": between("t_received_ns", "t_pre_ns"),
        "inference": between("t_pre_ns", "t_infer_ns"),
        "postprocess": between("t_infer_ns", "t_done_ns"),
        "processing": between("t_received_ns", "t_done_ns"),
        "frame_age_at_completion": between("t_sensor_ns", "t_done_ns"),
        "frames_with_person": sum(1 for n in f["detections"] if n),
        "candidates_median": median(f["candidates"]),
        "temp_start_c": run["before"]["temp_c"],
        "temp_max_c": max(temps, default=None),
        "clock_median_mhz": median(clocks) if clocks else None,
        "clock_min_mhz": min(clocks, default=None),
        "heat_samples": len(flags),
        "slowed_down_samples": slowed,
        "slowed_down": True if slowed or new_events else False if enough else None,  # None: unknown
        # Then the since-boot flags are already set, and slowdowns between two samples stay unseen.
        "slowed_down_before_run": bool(before >> 16 & SLOWED_DOWN),
        "power_check_failed": after is None,
        "other_cpu_after_percent": busy,
        "other_cpu_too_high": busy is None or busy > content["conditions"]["other_cpu_max_percent"],
    }


def analyze(series: str, raw: Path) -> dict:
    results, excluded, inputs, first = [], [], {}, None
    for path in sorted(raw.glob(f"*_{series}_*.json")):
        try:
            run = json.loads(path.read_text())
        except ValueError:
            inputs[path.name] = sha256(path)
            excluded.append({"file": path.name, "status": "unreadable", "reason": "not valid JSON"})
            continue
        if run.get("series") != series:
            continue
        inputs[path.name] = sha256(path)
        first = first or run
        differs = [key for key in SAME_IN_SERIES if run.get(key) != first.get(key)]
        if differs:
            raise ValueError(f"{path.name} differs from the rest of the series in {', '.join(differs)}")
        if run["status"] == "complete":
            results.append(analyze_run(run))
        else:
            excluded.append({"file": path.name, "status": run["status"], "reason": run["reason"]})
    if first is None:
        raise ValueError(f"no raw files for series {series} in {raw}")
    keys = [(r["runtime"], r["size"], r["repetition"]) for r in results]
    if len(keys) != len(set(keys)):
        raise ValueError("a configuration has two complete runs for the same repetition")

    matrix = first["scenario"]["content"]["matrix"]
    expected = {
        (runtime, size, repetition)
        for runtime in matrix["runtimes"]
        for size in matrix["sizes"]
        for repetition in range(1, matrix["repetitions"] + 1)
    }
    results.sort(key=lambda r: (r["runtime"], -r["size"], r["repetition"]))
    return {
        "series": series,
        "note": "Detector alone, short runs: this is not the O2 acceptance result.",
        "target": first["scenario"]["content"]["target"],
        "setup": first["scenario"]["content"]["setup"],
        "measured_commit": first["commit"],
        "missing_runs": [f"{r}-{s} r{n}" for r, s, n in sorted(expected - set(keys))],
        "excluded_runs": excluded,
        "runs": results,
        "raw_files": inputs,
    }


def print_table(data: dict) -> None:
    print(f"{'config':<10} {'rep':>3} {'FPS':>6} {'min':>4} {'>=target':>8} {'proc ms':>8} {'p95':>7} "
          f"{'start C':>7} {'max C':>6} {'MHz':>5}  notes")  # fmt: skip
    for r in data["runs"]:
        notes = []
        if r["slowed_down"] is None:
            notes.append("HEAT DATA INCOMPLETE")
        elif r["slowed_down"]:
            notes.append(f"SLOWED BY HEAT OR POWER LIMIT {r['slowed_down_samples']}/{r['heat_samples']}")
        if r["camera_limited"]:
            notes.append("camera-limited")
        if r["frames_with_person"] < r["frames"]:
            notes.append(f"person in {r['frames_with_person']}/{r['frames']} frames")
        if r["power_check_failed"]:
            notes.append("POWER CHECK AFTER THE RUN FAILED")
        if r["other_cpu_too_high"]:
            notes.append("OTHER PROGRAMS WERE BUSY AFTER THE RUN, OR UNKNOWN")
        temp = "-" if r["temp_max_c"] is None else f"{r['temp_max_c']:.1f}"
        clock = "-" if r["clock_median_mhz"] is None else f"{r['clock_median_mhz']:.0f}"
        config = f"{r['runtime']}-{r['size']}"
        print(f"{config:<10} {r['repetition']:>3} {r['fps_mean']:>6.1f} {r['fps_min_window']:>4} "
              f"{r['share_windows_at_target']:>8.0%} {r['processing']['median_ms']:>8.1f} "
              f"{r['processing']['p95_ms']:>7.1f} {r['temp_start_c']:>7.1f} "
              f"{temp:>6} {clock:>5}  {', '.join(notes)}")  # fmt: skip
    if any(r["slowed_down_before_run"] and r["slowed_down"] is False for r in data["runs"]):
        print("note: the Pi had slowed down earlier since boot, so in later runs a slowdown shorter than "
              "the 1 s sampling could be missed")  # fmt: skip
    if data["missing_runs"]:
        print("missing:", ", ".join(data["missing_runs"]))
    for run in data["excluded_runs"]:
        print(f"excluded: {run['file']} ({run['status']}: {run['reason']})")


def main(argv: list[str] | None = None, raw: Path = RAW, derived: Path = DERIVED) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--series", required=True)
    args = parser.parse_args(argv)
    git = git_state()
    if git["changed"]:
        print("refused: uncommitted changes: " + ", ".join(git["changed"]), file=sys.stderr)
        return 2
    try:
        data = analyze(args.series, raw)
    except ValueError as e:
        print(f"refused: {e}", file=sys.stderr)
        return 2
    arguments = sys.argv if argv is None else [__file__, *argv]
    data["provenance"] = {
        "script": str(Path(__file__).resolve().relative_to(ROOT)),
        "script_sha256": sha256(Path(__file__)),
        "commit": git["commit"],
        "command": shlex.join([Path(sys.executable).name, *arguments]),
    }
    derived.mkdir(parents=True, exist_ok=True)
    output = derived / f"{args.series}.json"
    output.write_text(json.dumps(data, indent=1))
    print_table(data)
    print(f"written to {output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
