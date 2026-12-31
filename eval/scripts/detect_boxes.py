"""Runs the person detector once over UR Fall and stores the boxes, so that tuning is fast.

  detect_boxes.py eval/scenarios/m3-fall.toml --size 320

Writes one raw file to results/raw/m3-boxes/. It contains boxes, no images. Speed is not measured.
"""

import argparse
import sys
import tomllib
from datetime import UTC, datetime
from pathlib import Path

import cv2

import fall_data
from bench_detector import Pi, Refused, model_files, write_raw
from common import MODELS, ROOT, git_state, sha256
from get_urfall import CHECKSUMS, names, require_unchanged
from vision.detector import BACKENDS, INPUT_SIZES, Detection, Detector, model_folder

RAW_BOXES = ROOT / "results" / "raw" / "m3-boxes"


def as_list(p: Detection) -> list[float]:
    # The score is not rounded, because the rule compares it with its own limit.
    return [*(round(v, 1) for v in (p.x1, p.y1, p.x2, p.y2)), p.score]


def detect(detector: Detector, sequences: list[fall_data.Sequence]) -> dict[str, list]:
    """For every sequence and image, the boxes as [x1, y1, x2, y2, score]."""
    found = {}
    for sequence in sequences:
        people = map(detector.detect, fall_data.images(sequence))
        found[sequence.name] = [[as_list(float_box(p)) for p in frame] for frame in people]
        print(f"{sequence.name}: {len(sequence.frames)} images", flush=True)
    return found


def float_box(p: Detection) -> Detection:
    return Detection(*(float(v) for v in (p.x1, p.y1, p.x2, p.y2, p.score)))  # numpy to Python


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    parser.add_argument("scenario", type=Path)
    parser.add_argument("--size", type=int, required=True)
    args = parser.parse_args()
    settings = tomllib.loads(args.scenario.read_text())["boxes"]
    if args.size not in settings["sizes"]:
        parser.error(f"--size must be one of {settings['sizes']}")
    try:
        git = git_state()
        if git["changed"]:
            raise Refused("uncommitted changes: " + ", ".join(git["changed"]))
        models = model_files()
        if not CHECKSUMS.exists():
            raise Refused("the dataset is not complete; run get_urfall.py first")
        print("checking the dataset", flush=True)
        require_unchanged(names())
        sequences = fall_data.load()
    except (Refused, OSError, ValueError) as e:
        print(f"refused: {e}", file=sys.stderr)
        return 2
    cv2.setNumThreads(1)
    runtime = settings["runtime"]
    backend = BACKENDS[runtime](model_folder(MODELS, runtime, args.size), settings["threads"])
    detector = Detector(backend, INPUT_SIZES[args.size], settings["min_conf"], settings["iou"])
    started = datetime.now(UTC)
    record = {
        "run_id": f"{started:%Y%m%dT%H%M%SZ}_ur-fall_{runtime}-{args.size}",
        "schema": 1,
        "dataset": "ur-fall",
        "dataset_checksums_sha256": sha256(CHECKSUMS),
        "commit": git["commit"],
        "command": " ".join([Path(sys.executable).name, *sys.argv]),
        "started_utc": started.isoformat(timespec="seconds"),
        "size": args.size,
        "settings": settings,
        "models": models,
        "runtime_options": backend.options,
        **Pi().describe(),
        "boxes": detect(detector, sequences),
    }
    print(f"written to {write_raw(record, RAW_BOXES)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
