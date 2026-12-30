"""YOLOv8n person detection on ONNX Runtime or NCNN, both in FP32.

Preparation and post-processing are shared, so that the runtimes can be compared.
"""

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import cv2
import numpy as np

PERSON_ROW = 4  # rows of the output: cx, cy, w, h, then one score per COCO class; person is first
OUTPUT_ROWS = 84
PAD_VALUE = 114  # grey used by Ultralytics
INPUT_SIZES = {640: (640, 480), 480: (480, 384), 416: (416, 320), 320: (320, 256)}  # width, height


@dataclass(frozen=True, slots=True)
class Detection:
    """A person, in pixels of the original frame."""

    x1: float
    y1: float
    x2: float
    y2: float
    score: float


@dataclass(frozen=True, slots=True)
class Letterbox:
    scale: float
    pad_x: int
    pad_y: int


class Backend(Protocol):
    def infer(self, blob: np.ndarray) -> np.ndarray: ...  # (1, 3, H, W) RGB 0..1 -> (84, N)


def candidate_count(size: tuple[int, int]) -> int:
    """Number of boxes YOLOv8 proposes for an input size, over its three strides."""
    width, height = size
    return sum((width // s) * (height // s) for s in (8, 16, 32))


def preprocess(image: np.ndarray, size: tuple[int, int]) -> tuple[np.ndarray, Letterbox]:
    """Scales a BGR image to fit size (width, height), pads it and returns an RGB blob."""
    width, height = size
    h, w = image.shape[:2]
    scale = min(width / w, height / h)
    new_w, new_h = round(w * scale), round(h * scale)
    if (new_w, new_h) != (w, h):
        image = cv2.resize(image, (new_w, new_h), interpolation=cv2.INTER_LINEAR)
    left, top = (width - new_w) // 2, (height - new_h) // 2
    right, bottom = width - new_w - left, height - new_h - top
    if left or top or right or bottom:
        image = cv2.copyMakeBorder(
            image, top, bottom, left, right, cv2.BORDER_CONSTANT, value=(PAD_VALUE,) * 3
        )
    return cv2.dnn.blobFromImage(image, 1 / 255, swapRB=True), Letterbox(scale, left, top)


def postprocess(
    raw: np.ndarray, box: Letterbox, frame_size: tuple[int, int], conf: float, iou: float
) -> tuple[list[Detection], int]:
    """Returns the people found and the number of candidates before overlap removal."""
    scores = raw[PERSON_ROW]
    keep = scores >= conf
    candidates = int(np.count_nonzero(keep))
    if not candidates:
        return [], 0
    scores = scores[keep]
    cx, cy, w, h = raw[:4, keep]
    boxes = np.stack([cx - w / 2, cy - h / 2, w, h], axis=1)
    chosen = cv2.dnn.NMSBoxes(boxes.tolist(), scores.tolist(), conf, iou)
    frame_w, frame_h = frame_size
    people = []
    for i in np.asarray(chosen, dtype=int).flatten():
        x, y, bw, bh = boxes[i]
        x1, x2 = np.clip([(x - box.pad_x) / box.scale, (x + bw - box.pad_x) / box.scale], 0, frame_w)
        y1, y2 = np.clip([(y - box.pad_y) / box.scale, (y + bh - box.pad_y) / box.scale], 0, frame_h)
        people.append(Detection(float(x1), float(y1), float(x2), float(y2), float(scores[i])))
    return people, candidates


class OnnxBackend:
    def __init__(self, folder: Path, threads: int):
        import onnxruntime as ort

        options = ort.SessionOptions()
        options.intra_op_num_threads = threads
        options.inter_op_num_threads = 1
        options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        self._session = ort.InferenceSession(
            str(folder / "model.onnx"), options, providers=["CPUExecutionProvider"]
        )
        self._input = self._session.get_inputs()[0].name
        self.options = {
            "providers": self._session.get_providers(),
            "input_type": self._session.get_inputs()[0].type,
            "intra_op_num_threads": options.intra_op_num_threads,
            "inter_op_num_threads": options.inter_op_num_threads,
            "execution_mode": "sequential",
            "graph_optimization": "all",
            "thread_spinning": "library default",
        }

    def infer(self, blob: np.ndarray) -> np.ndarray:
        return self._session.run(None, {self._input: blob})[0][0]


class NcnnBackend:
    # NCNN switches to half precision by itself on CPUs that support it, such as the Pi 5.
    HALF_PRECISION = (
        "use_fp16_packed",
        "use_fp16_storage",
        "use_fp16_arithmetic",
        "use_bf16_packed",
        "use_bf16_storage",
    )

    def __init__(self, folder: Path, threads: int):
        import ncnn

        self._ncnn = ncnn
        self._net = ncnn.Net()
        self._net.opt.use_vulkan_compute = False
        self._net.opt.num_threads = threads
        for name in self.HALF_PRECISION:
            setattr(self._net.opt, name, False)
        # The options must be set before loading, because loading converts the weights.
        if self._net.load_param(str(folder / "model.ncnn.param")) != 0:
            raise RuntimeError(f"NCNN cannot load {folder / 'model.ncnn.param'}")
        if self._net.load_model(str(folder / "model.ncnn.bin")) != 0:
            raise RuntimeError(f"NCNN cannot load {folder / 'model.ncnn.bin'}")
        names = (*self.HALF_PRECISION, "use_vulkan_compute", "num_threads", "openmp_blocktime",
                 "use_packing_layout", "use_winograd_convolution", "use_sgemm_convolution")  # fmt: skip
        self.options = {name: getattr(self._net.opt, name) for name in names}

    def infer(self, blob: np.ndarray) -> np.ndarray:
        with self._net.create_extractor() as extractor:
            # clone() because a Mat made from an array only borrows its memory.
            extractor.input("in0", self._ncnn.Mat(blob[0]).clone())
            status, out = extractor.extract("out0")
            if status != 0:
                raise RuntimeError(f"NCNN inference failed with status {status}")
            return np.array(out)


BACKENDS = {"onnx": OnnxBackend, "ncnn": NcnnBackend}


def model_folder(models: Path, runtime: str, size: int) -> Path:
    return models / f"{runtime}-{size}"


class Detector:
    def __init__(self, backend: Backend, size: tuple[int, int], conf: float, iou: float):
        self._backend = backend
        self._size, self._conf, self._iou = size, conf, iou
        width, height = size
        shape = self.infer(np.zeros((1, 3, height, width), np.float32)).shape
        if shape != (OUTPUT_ROWS, candidate_count(size)):
            raise ValueError(f"unexpected model output {shape} for input {width}x{height}")

    def preprocess(self, image: np.ndarray) -> tuple[np.ndarray, Letterbox]:
        return preprocess(image, self._size)

    def infer(self, blob: np.ndarray) -> np.ndarray:
        return self._backend.infer(blob)

    def postprocess(self, raw: np.ndarray, box: Letterbox, image: np.ndarray) -> tuple[list[Detection], int]:
        return postprocess(raw, box, (image.shape[1], image.shape[0]), self._conf, self._iou)

    def detect(self, image: np.ndarray) -> list[Detection]:
        blob, box = self.preprocess(image)
        return self.postprocess(self.infer(blob), box, image)[0]
