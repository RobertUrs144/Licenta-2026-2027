"""Checks that the converted models find the same people as the original one. Nothing is timed.

Writes models/yolov8n/check.json with the model checksums; the benchmark refuses to run
without it. Run it with the edge environment.
"""

import argparse
import json
import sys
from pathlib import Path

import cv2

from common import DETECTOR, MODELS, file_checksums, sha256
from vision.detector import BACKENDS, INPUT_SIZES, Detection, Detector, model_folder

# Chosen tolerances. If a check fails, find the cause instead of loosening them.
MIN_IOU_RUNTIMES, MAX_SCORE_DIFFERENCE, MIN_IOU_ORIGINAL = 0.99, 0.01, 0.95


def iou(a: Detection, b: Detection) -> float:
    w = min(a.x2, b.x2) - max(a.x1, b.x1)
    h = min(a.y2, b.y2) - max(a.y1, b.y1)
    if w <= 0 or h <= 0:
        return 0.0
    area = (a.x2 - a.x1) * (a.y2 - a.y1) + (b.x2 - b.x1) * (b.y2 - b.y1)
    return w * h / (area - w * h)


def compare(found: list[Detection], expected: list[Detection]) -> tuple[float, float] | None:
    """Worst IoU and largest score difference over matched people, None if the counts differ."""
    if len(found) != len(expected) or not expected:
        return None
    left, worst_iou, worst_score = list(found), 1.0, 0.0
    for person in expected:
        match = max(left, key=lambda other: iou(person, other))
        left.remove(match)
        worst_iou = min(worst_iou, iou(person, match))
        worst_score = max(worst_score, abs(person.score - match.score))
    return worst_iou, worst_score


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--models", type=Path, default=MODELS)
    models = parser.parse_args().models
    manifest = json.loads((models / "manifest.json").read_text())
    reference = json.loads((models / "check" / "reference.json").read_text())
    conf, iou_limit = manifest["reference"]["conf"], manifest["reference"]["iou"]
    ok, checksums = bool(reference), {}

    def report(good: bool, text: str) -> None:
        nonlocal ok
        ok = ok and good
        print("PASS" if good else "FAIL", text)

    for size, input_wh in INPUT_SIZES.items():
        detectors = {}
        for runtime, backend in BACKENDS.items():
            folder = model_folder(models, runtime, size)
            checksums[folder.name] = file_checksums(folder)
            if checksums[folder.name] != manifest["files"][folder.name]:
                report(False, f"{folder.name}: files differ from the manifest")
            detectors[runtime] = Detector(backend(folder, threads=4), input_wh, conf, iou_limit)
        for name, expected_by_size in reference.items():
            image = cv2.imread(str(models / "check" / name))
            expected = [Detection(*row) for row in expected_by_size[str(size)]]
            found = {runtime: d.detect(image) for runtime, d in detectors.items()}
            for runtime, people in found.items():
                result = compare(people, expected)
                text = f"{runtime}-{size} vs original, {name}: {len(people)} of {len(expected)} people"
                if result:
                    text += f", worst IoU {result[0]:.4f}"
                report(result is not None and result[0] >= MIN_IOU_ORIGINAL, text)
            result = compare(found["onnx"], found["ncnn"])
            text = f"onnx vs ncnn at {size}, {name}: "
            text += f"worst IoU {result[0]:.4f}, score {result[1]:.4f}" if result else "counts differ"
            good = result is not None and result[0] >= MIN_IOU_RUNTIMES and result[1] <= MAX_SCORE_DIFFERENCE
            report(good, text)

    result = {"passed": ok, "detector_sha256": sha256(DETECTOR), "files": checksums}
    (models / "check.json").write_text(json.dumps(result, indent=1))
    print("Result:", "OK" if ok else "FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
