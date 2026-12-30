"""Converts the official pretrained YOLOv8n to ONNX and NCNN, in FP32, for each input size.

Run it with venv-export, not with the edge environment. It writes to models/yolov8n/, which
git ignores: the models, manifest.json with checksums, and reference detections of the
original PyTorch model for check_detector.py.
"""

import hashlib
import json
import os
import shutil
import sys
from importlib import metadata
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "models" / "yolov8n"
# Read by Ultralytics on import: no silent installs, settings kept out of the home folder.
os.environ["YOLO_AUTOINSTALL"] = "false"
os.environ["YOLO_CONFIG_DIR"] = str(OUT / "work")

SIZES = {640: (640, 480), 480: (480, 384), 416: (416, 320), 320: (320, 256)}  # as in detector.py
CONF, IOU = 0.25, 0.45
PACKAGES = ("ultralytics", "torch", "torchvision", "onnx", "pnnx", "ncnn", "numpy", "opencv-python")


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> int:
    if OUT.exists() and any(OUT.glob("*-*")):
        print(f"{OUT} already holds converted models; remove it first to convert again", file=sys.stderr)
        return 1
    work = OUT / "work"
    work.mkdir(parents=True, exist_ok=True)

    import cv2
    from ultralytics import YOLO, settings
    from ultralytics.utils import ASSETS

    settings.update({"sync": False})  # no usage statistics
    weights = work / "yolov8n.pt"
    YOLO(str(weights))  # downloads the official weights if they are missing

    files = {}
    for size, (width, height) in SIZES.items():
        for runtime in ("onnx", "ncnn"):
            model = YOLO(str(weights))  # fresh, because exporting changes the model
            options = {"simplify": False} if runtime == "onnx" else {}
            result = Path(
                model.export(format=runtime, imgsz=(height, width), quantize=32, device="cpu", **options)
            )
            folder = OUT / f"{runtime}-{size}"
            folder.mkdir()
            if runtime == "onnx":
                shutil.move(result, folder / "model.onnx")
            else:
                for name in ("model.ncnn.param", "model.ncnn.bin"):
                    shutil.move(result / name, folder / name)
                shutil.rmtree(result)
            files[folder.name] = {p.name: sha256(p) for p in sorted(folder.iterdir())}

    # Test pictures in the camera's frame size, with the detections of the original model.
    check = OUT / "check"
    check.mkdir(exist_ok=True)
    reference = {}
    for name in ("bus.jpg", "zidane.jpg"):
        image = cv2.imread(str(ASSETS / name))
        scale = min(640 / image.shape[1], 480 / image.shape[0])
        image = cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)[:480, :640]
        pad_y, pad_x = 480 - image.shape[0], 640 - image.shape[1]
        image = cv2.copyMakeBorder(
            image, pad_y // 2, pad_y - pad_y // 2, pad_x // 2, pad_x - pad_x // 2, cv2.BORDER_CONSTANT
        )
        path = check / name.replace(".jpg", ".png")
        cv2.imwrite(str(path), image)
        reference[path.name] = {}
        for size, (width, height) in SIZES.items():
            found = YOLO(str(weights)).predict(
                image, imgsz=(height, width), conf=CONF, iou=IOU, classes=[0], device="cpu", verbose=False
            )[0]
            reference[path.name][size] = found.boxes.data[:, :5].tolist()
    (check / "reference.json").write_text(json.dumps(reference, indent=1))

    manifest = {
        "weights": {"name": weights.name, "sha256": sha256(weights)},
        "precision": "FP32",
        "input_wh": SIZES,
        "reference": {"conf": CONF, "iou": IOU},
        "versions": {p: metadata.version(p) for p in PACKAGES},
        "files": files,
    }
    (OUT / "manifest.json").write_text(json.dumps(manifest, indent=1))
    print(f"models written to {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
