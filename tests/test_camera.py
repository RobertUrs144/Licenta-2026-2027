import numpy as np
import pytest
from conftest import PERIOD_NS

from vision.camera import CameraSource
from vision.frames import CameraError, CameraLost


@pytest.fixture
def source(picam, camera_config):
    return CameraSource(camera_config)


@pytest.fixture
def opened(source):
    source.open()
    return source


def test_requested_configuration(picam, opened):
    requested = picam.cameras[0].requested
    assert requested["sensor"] == {"output_size": (1640, 1232), "bit_depth": 10}
    assert requested["main"] == {"size": (640, 480), "format": "RGB888"}
    assert requested["controls"]["FrameDurationLimits"] == (33333, 33333)
    assert requested["raw"] is None
    assert picam.cameras[0].started


def test_model_selects_camera_number(picam, source):
    picam.models = ["usbcam", "imx219"]
    source.open()
    assert picam.cameras[0].num == 1


@pytest.mark.parametrize("models, listed", [([], "none"), (["imx708"], "imx708")])
def test_camera_missing(picam, source, models, listed):
    picam.models = models
    with pytest.raises(CameraError, match=f"not found.*{listed}"):
        source.open()
    assert picam.cameras == []


def test_camera_enumeration_failure_is_a_camera_error(picam, source):
    picam.errors["info"] = RuntimeError("libcamera failed to initialise")
    with pytest.raises(CameraError):
        source.open()


@pytest.mark.parametrize("step", ["constructor", "configure", "start"])
def test_startup_failure_closes_camera(picam, source, step):
    picam.errors[step] = RuntimeError("Device or resource busy")
    with pytest.raises(CameraError, match="busy"):
        source.open()
    assert [c.closed for c in picam.cameras] == ([] if step == "constructor" else [1])
    with pytest.raises(CameraLost):
        source.read()


@pytest.mark.parametrize(
    "attribute, applied, message",
    [("applied_sensor", (640, 480), "sensor mode"), ("applied_size", (648, 480), "frame size")],
)
def test_wrong_mode_applied(picam, source, attribute, applied, message):
    setattr(picam, attribute, applied)
    with pytest.raises(CameraError, match=message):
        source.open()
    assert picam.cameras[0].closed == 1
    assert not picam.cameras[0].started


def test_frame_contract_and_release(picam, opened):
    frame = opened.read()
    assert frame.image.shape == (480, 640, 3) and frame.image.dtype == np.uint8
    assert (frame.seq, frame.skipped) == (0, 0)
    assert frame.t_received_ns - frame.t_sensor_ns == 5_000_000
    assert picam.cameras[0].requests[0].released == 1


@pytest.mark.parametrize(
    "periods, skipped",
    [(1.0, 0), (0.9, 0), (1.4, 0), (1.6, 1), (2.0, 1), (2.1, 1), (10.0, 9), (0.1, 0), (0.0, 0)],
)
def test_skipped_with_jitter(picam, opened, periods, skipped):
    picam.timestamps = [10**9, 10**9 + round(periods * PERIOD_NS)]
    opened.read()
    assert opened.read().skipped == skipped


def test_timeouts_and_seq(picam, opened, camera_config):
    assert [opened.read().seq for _ in range(3)] == [0, 1, 2]
    first, later = camera_config.first_frame_timeout_s, camera_config.read_timeout_s
    assert picam.cameras[0].waits == [first, later, later]


@pytest.mark.parametrize("frames_before", [0, 2])
def test_timeout_loses_camera(picam, opened, frames_before):
    for _ in range(frames_before):
        opened.read()
    cam = picam.cameras[0]
    picam.errors["wait"] = TimeoutError()
    with pytest.raises(CameraLost, match="no frame"):
        opened.read()
    assert (cam.flushed, cam.closed) == (1, 1)
    waits = len(cam.waits)
    with pytest.raises(CameraLost, match="not open"):
        opened.read()
    assert len(cam.waits) == waits  # never read again


def test_timeout_still_reports_loss_if_flush_fails(picam, opened):
    picam.errors["wait"] = TimeoutError()
    picam.errors["cancel"] = RuntimeError("flush failed")
    with pytest.raises(CameraLost):
        opened.read()
    assert picam.cameras[0].closed == 1


@pytest.mark.parametrize("step", ["make_array", "get_metadata"])
def test_request_released_on_failure(picam, opened, step):
    picam.errors[step] = MemoryError()
    with pytest.raises(CameraLost, match="reading the camera failed"):
        opened.read()
    assert picam.cameras[0].requests[0].released == 1
    assert picam.cameras[0].closed == 1


def test_frame_without_timestamp_is_a_camera_failure(picam, opened, monkeypatch):
    request = type(picam.cameras[0].wait(picam.cameras[0].capture_request(wait=False), timeout=1))
    monkeypatch.setattr(request, "get_metadata", lambda self: {})
    with pytest.raises(CameraLost, match="SensorTimestamp"):
        opened.read()
    assert picam.cameras[0].requests[-1].released == 1 and picam.cameras[0].closed == 1


def test_loss_is_logged_before_closing(picam, opened, caplog):
    caplog.set_level("INFO")
    picam.errors["wait"] = TimeoutError()
    with pytest.raises(CameraLost):
        opened.read()
    messages = [r.getMessage() for r in caplog.records]
    lost = next(i for i, m in enumerate(messages) if "no frame" in m)
    assert lost < messages.index("camera closed")


def test_reopen_resets_state(picam, opened, camera_config):
    opened.read()
    opened.read()
    opened.close()
    assert opened.full_view_size is None
    opened.open()
    assert opened.metadata == {}
    picam.now_ns += 100 * PERIOD_NS
    frame = opened.read()
    assert (frame.seq, frame.skipped) == (0, 0)
    assert picam.cameras[1].waits == [camera_config.first_frame_timeout_s]


def test_failed_reopen_leaves_source_closed(picam, opened):
    opened.close()
    picam.errors["start"] = RuntimeError("busy")
    with pytest.raises(CameraError):
        opened.open()
    with pytest.raises(CameraLost):
        opened.read()


@pytest.mark.parametrize("raises", [False, True])
def test_close_twice(picam, source, raises, caplog):
    source.close()  # before open
    source.open()
    if raises:
        picam.errors["close"] = RuntimeError("release failed")
    source.close()
    source.close()
    assert picam.cameras[0].closed == 1
    assert ("closing the camera failed" in caplog.text) is raises
