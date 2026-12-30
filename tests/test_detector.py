"""Preparation, post-processing and the two backends. Fake runtimes only, no model, no inference."""

import ast
import sys
import types
from pathlib import Path

import numpy as np
import pytest

from vision.detector import (
    INPUT_SIZES,
    Detector,
    Letterbox,
    NcnnBackend,
    OnnxBackend,
    candidate_count,
    postprocess,
    preprocess,
)

# size: (scale, padding above) for a 640x480 frame
GEOMETRY = {640: (1.0, 0), 480: (0.75, 12), 416: (0.65, 4), 320: (0.5, 8)}


def raw_output(*boxes, total=10, row=4):
    """(84, total) with one (cx, cy, w, h, score) per box."""
    raw = np.zeros((84, max(total, len(boxes))), np.float32)
    for i, (cx, cy, w, h, score) in enumerate(boxes):
        raw[:4, i] = cx, cy, w, h
        raw[row, i] = score
    return raw


@pytest.mark.parametrize("size", GEOMETRY)
def test_preprocess_shape_padding_colour_and_range(size):
    image = np.empty((480, 640, 3), np.uint8)
    image[:] = (0, 51, 255)  # B, G, R
    width, height = INPUT_SIZES[size]
    scale, top = GEOMETRY[size]
    blob, box = preprocess(image, (width, height))
    assert blob.shape == (1, 3, height, width) and blob.dtype == np.float32
    assert box.pad_x == 0 and box.pad_y == top and box.scale == pytest.approx(scale)
    content = slice(top, height - top)
    for channel, value in enumerate((1.0, 0.2, 0.0)):  # R, G, B
        assert np.allclose(blob[0, channel, content], value)
    assert np.allclose(blob[0, :, :top], 114 / 255) and np.allclose(blob[0, :, height - top :], 114 / 255)
    assert blob.min() >= 0 and blob.max() <= 1
    assert image[0, 0].tolist() == [0, 51, 255]  # the frame itself is untouched


def test_preprocess_pads_a_narrow_image_at_the_sides():
    blob, box = preprocess(np.zeros((480, 320, 3), np.uint8), (640, 480))
    assert (box.pad_x, box.pad_y, box.scale) == (160, 0, 1.0)
    assert np.allclose(blob[0, :, :, :160], 114 / 255) and np.allclose(blob[0, :, :, 480:], 114 / 255)
    assert not blob[0, :, :, 160:480].any()


@pytest.mark.parametrize("size", GEOMETRY)
def test_coordinates_return_to_the_frame(size):
    _, box = preprocess(np.zeros((480, 640, 3), np.uint8), INPUT_SIZES[size])
    x1, y1, x2, y2 = 100, 40, 300, 440
    cx, cy = (x1 + x2) / 2 * box.scale + box.pad_x, (y1 + y2) / 2 * box.scale + box.pad_y
    raw = raw_output((cx, cy, (x2 - x1) * box.scale, (y2 - y1) * box.scale, 0.9))
    (person,), candidates = postprocess(raw, box, (640, 480), 0.25, 0.45)
    assert (person.x1, person.y1, person.x2, person.y2) == pytest.approx((x1, y1, x2, y2), abs=0.01)
    assert person.score == pytest.approx(0.9) and candidates == 1


@pytest.mark.parametrize("size, count", [(640, 6300), (480, 3780), (416, 2730), (320, 1680)])
def test_candidate_count(size, count):
    assert candidate_count(INPUT_SIZES[size]) == count


SAME = Letterbox(1.0, 0, 0)


@pytest.mark.parametrize(
    "raw, people, candidates",
    [
        (raw_output(), 0, 0),
        (raw_output((100, 100, 50, 50, 0.2)), 0, 0),  # below the threshold
        (raw_output((100, 100, 50, 50, 0.99), row=5), 0, 0),  # another class
        (raw_output((100, 100, 50, 80, 0.9), (102, 100, 50, 80, 0.8)), 1, 2),  # overlapping
        (raw_output((100, 100, 50, 80, 0.9), (400, 100, 50, 80, 0.8)), 2, 2),  # apart
    ],
)
def test_postprocess_counts(raw, people, candidates):
    found, seen = postprocess(raw, SAME, (640, 480), 0.25, 0.45)
    assert (len(found), seen) == (people, candidates)


def test_overlap_keeps_the_best_score():
    raw = raw_output((102, 100, 50, 80, 0.6), (100, 100, 50, 80, 0.9))
    (person,), _ = postprocess(raw, SAME, (640, 480), 0.25, 0.45)
    assert person.score == pytest.approx(0.9)


def test_boxes_are_clipped_to_the_frame():
    raw = raw_output((10, 250, 100, 600, 0.9), (630, 250, 100, 100, 0.8))
    people, _ = postprocess(raw, SAME, (640, 480), 0.25, 0.45)
    assert (people[0].x1, people[0].y1, people[0].y2) == (0, 0, 480)
    assert people[1].x2 == 640


class FakeBackend:
    def __init__(self, shape=None, person=(160, 128, 40, 100, 0.9)):
        self.shape, self.person, self.blobs = shape, person, []

    def infer(self, blob):
        self.blobs.append(blob.shape)
        if self.shape:
            return np.zeros(self.shape, np.float32)
        height, width = blob.shape[2:]
        return raw_output(self.person, total=candidate_count((width, height)))


@pytest.mark.parametrize("shape", [(84, 8400), (85, 1680), (1680, 84), (1, 84, 1680)])
def test_detector_rejects_wrong_output_shape(shape):
    with pytest.raises(ValueError, match="unexpected model output"):
        Detector(FakeBackend(shape), (320, 256), 0.25, 0.45)


def test_detect_chains_the_three_steps():
    backend = FakeBackend()
    detector = Detector(backend, (320, 256), 0.25, 0.45)
    (person,) = detector.detect(np.zeros((480, 640, 3), np.uint8))
    assert (person.x1, person.x2, person.y1, person.y2) == pytest.approx((280, 360, 140, 340))
    assert backend.blobs == [(1, 3, 256, 320)] * 2  # shape check, then the frame


def test_export_uses_the_same_input_sizes():
    source = Path(__file__).parents[1] / "eval" / "scripts" / "export_yolov8n.py"
    sizes = next(
        ast.literal_eval(node.value)
        for node in ast.parse(source.read_text()).body
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", None) == "SIZES"
    )
    assert sizes == INPUT_SIZES


# ---------- backends ----------


@pytest.fixture
def fake_ort(monkeypatch):
    seen = {}

    class Options:
        pass

    class Session:
        def __init__(self, path, options, providers):
            if seen.get("error"):
                raise seen["error"]
            seen.update(path=path, options=options, providers=providers)

        def get_inputs(self):
            return [types.SimpleNamespace(name="images", type="tensor(float)")]

        def get_providers(self):
            return seen["providers"]

        def run(self, names, feed):
            seen["feed"] = list(feed)
            return [np.ones((1, 84, 5), np.float32)]

    module = types.ModuleType("onnxruntime")
    module.SessionOptions, module.InferenceSession = Options, Session
    module.ExecutionMode = types.SimpleNamespace(ORT_SEQUENTIAL="seq")
    module.GraphOptimizationLevel = types.SimpleNamespace(ORT_ENABLE_ALL="all")
    monkeypatch.setitem(sys.modules, "onnxruntime", module)
    return seen


def test_onnx_backend_settings(fake_ort):
    backend = OnnxBackend(Path("m"), threads=3)
    options = fake_ort["options"]
    assert (options.intra_op_num_threads, options.inter_op_num_threads) == (3, 1)
    assert (options.execution_mode, options.graph_optimization_level) == ("seq", "all")
    assert fake_ort["providers"] == ["CPUExecutionProvider"] and fake_ort["path"] == "m/model.onnx"
    assert backend.options["intra_op_num_threads"] == 3 and backend.options["input_type"] == "tensor(float)"
    assert backend.infer(np.zeros((1, 3, 32, 32))).shape == (84, 5)
    assert fake_ort["feed"] == ["images"]


def test_onnx_load_failure_is_not_swallowed(fake_ort):
    fake_ort["error"] = RuntimeError("bad model")
    with pytest.raises(RuntimeError, match="bad model"):
        OnnxBackend(Path("m"), threads=4)


@pytest.fixture
def fake_ncnn(monkeypatch):
    state = {"param": 0, "model": 0, "extract": 0, "at_load": []}

    class Net:
        def __init__(self):
            # NCNN's defaults have half precision on.
            self.opt = types.SimpleNamespace(
                use_vulkan_compute=True,
                num_threads=1,
                use_fp16_packed=True,
                use_fp16_storage=True,
                use_fp16_arithmetic=True,
                use_bf16_packed=True,
                use_bf16_storage=True,
                openmp_blocktime=20,
                use_packing_layout=True,
                use_winograd_convolution=True,
                use_sgemm_convolution=True,
            )

        def load_param(self, path):
            state["at_load"].append(dict(vars(self.opt)))
            return state["param"]

        def load_model(self, path):
            state["at_load"].append(dict(vars(self.opt)))
            return state["model"]

        def create_extractor(self):
            class Extractor:
                def __enter__(self):
                    return self

                def __exit__(self, *exc):
                    return False

                def input(self, name, mat):
                    state["input"] = name

                def extract(self, name):
                    return state["extract"], np.ones((84, 5), np.float32)

            return Extractor()

    module = types.ModuleType("ncnn")
    module.Net = Net
    module.Mat = lambda array: types.SimpleNamespace(clone=lambda: array)
    monkeypatch.setitem(sys.modules, "ncnn", module)
    return state


def test_ncnn_half_precision_is_off_before_loading(fake_ncnn):
    backend = NcnnBackend(Path("m"), threads=4)
    assert len(fake_ncnn["at_load"]) == 2
    for options in fake_ncnn["at_load"]:
        assert not any(options[name] for name in NcnnBackend.HALF_PRECISION)
        assert options["use_vulkan_compute"] is False and options["num_threads"] == 4
    assert {backend.options[name] for name in NcnnBackend.HALF_PRECISION} == {False}
    assert backend.options["num_threads"] == 4
    assert backend.infer(np.zeros((1, 3, 32, 32), np.float32)).shape == (84, 5)


@pytest.mark.parametrize("step, file", [("param", "model.ncnn.param"), ("model", "model.ncnn.bin")])
def test_ncnn_load_failure(fake_ncnn, step, file):
    fake_ncnn[step] = -1
    with pytest.raises(RuntimeError, match=file):
        NcnnBackend(Path("m"), threads=4)


def test_ncnn_inference_failure(fake_ncnn):
    backend = NcnnBackend(Path("m"), threads=4)
    fake_ncnn["extract"] = -100
    with pytest.raises(RuntimeError, match="-100"):
        backend.infer(np.zeros((1, 3, 32, 32), np.float32))
