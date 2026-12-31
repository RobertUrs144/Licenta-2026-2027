import types

import pytest
from conftest import parts_config

import pantilt
from pantilt import PanTilt

CONFIG = parts_config("pan_tilt").pan_tilt
OFF = ("byte", 0x40, 0xFD, 0x10)
PAN, TILT = 0x06, 0x0A


@pytest.fixture(autouse=True)
def slept(monkeypatch, bus):
    """(seconds, number of writes done before the wait)."""
    calls = []
    fake = types.SimpleNamespace(sleep=lambda s: calls.append((s, len(bus.log))))
    monkeypatch.setattr(pantilt, "time", fake)
    return calls


@pytest.fixture
def device(bus):
    device = PanTilt(CONFIG)
    device.open()
    bus.log.clear()
    return device


def test_open_writes_all_off_first_and_moves_nothing(bus, slept):
    PanTilt(CONFIG).open()
    assert bus.numbers == [1]
    assert bus.log == [
        OFF,
        ("byte", 0x40, 0x00, 0x30),  # sleep + auto-increment
        ("byte", 0x40, 0xFE, 121),  # 50 Hz
        ("byte", 0x40, 0x00, 0x20),
    ]
    assert slept == [(0.001, 4)]


# ticks of 4.88 us: 1400 -> 287 = 0x11F, 1500 -> 307 = 0x133, 1600 -> 328 = 0x148
@pytest.mark.parametrize("axis, register", [("pan", PAN), ("tilt", TILT)])
@pytest.mark.parametrize(
    "asked, applied, low, high",
    [
        (1500, 1500, 0x33, 1),
        (1400, 1400, 0x1F, 1),
        (1600, 1600, 0x48, 1),
        (1399, 1400, 0x1F, 1),
        (1601, 1600, 0x48, 1),
        (0, 1400, 0x1F, 1),
        (-(10**9), 1400, 0x1F, 1),
        (10**9, 1600, 0x48, 1),
        (1500.4, 1500, 0x33, 1),
    ],
)
def test_move_clamps_writes_waits_and_releases(device, bus, slept, axis, register, asked, applied, low, high):
    slept.clear()
    assert device.move(axis, asked) == applied
    assert bus.log == [("block", 0x40, register, [0, 0, low, high]), OFF]
    assert slept == [(pantilt.SETTLE_S, 1)]  # released only after the wait


@pytest.mark.parametrize(
    "value, error", [(float("nan"), ValueError), (float("inf"), OverflowError), ("1500", TypeError)]
)
def test_bad_pulse_gives_no_pulse(device, bus, value, error):
    with pytest.raises(error):
        device.move("pan", value)
    assert bus.log == []


def test_unknown_axis_gives_no_pulse(device, bus):
    with pytest.raises(KeyError):
        device.move("roll", 1500)
    assert bus.log == []


@pytest.mark.parametrize("error", [OSError(121, "Remote I/O error"), TimeoutError()])
def test_release_after_an_i2c_error(device, bus, error):
    bus.fail = lambda op, reg: error if op == "block" else None
    with pytest.raises(type(error)):
        device.move("pan", 1500)
    assert bus.log == [OFF]


def test_release_after_keyboard_interrupt(device, bus, monkeypatch):
    def interrupt(seconds):
        raise KeyboardInterrupt

    monkeypatch.setattr(pantilt.time, "sleep", interrupt)
    with pytest.raises(KeyboardInterrupt):
        device.move("tilt", 1500)
    assert bus.log[-1] == OFF


@pytest.mark.parametrize("register", [0xFD, 0x00, 0xFE])
def test_bus_is_closed_if_open_fails(bus, register):
    bus.fail = lambda op, reg: OSError("no device") if reg == register else None
    device = PanTilt(CONFIG)
    with pytest.raises(OSError, match="no device"):
        device.open()
    assert bus.closed == 1
    device.close()
    assert bus.closed == 1


def test_missing_bus(bus):
    bus.fail = lambda op, reg: FileNotFoundError("/dev/i2c-1") if op == "open" else None
    device = PanTilt(CONFIG)
    with pytest.raises(FileNotFoundError):
        device.open()
    device.close()


def test_close_releases_once(device, bus):
    device.close()
    device.close()
    assert bus.log == [OFF] and bus.closed == 1


def test_bus_is_closed_if_release_in_close_fails(device, bus):
    bus.fail = lambda op, reg: OSError("gone")
    with pytest.raises(OSError):
        device.close()
    assert bus.closed == 1
    device.close()
