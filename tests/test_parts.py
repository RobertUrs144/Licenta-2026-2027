import dataclasses
import logging
import subprocess
import sys
import types
from pathlib import Path

import pytest
from conftest import PART_NAMES, parts_config
from gpiozero import LED, Button, Buzzer, GPIOPinInUse

import parts
from parts import PartError, Parts, StatusLed, open_button, open_buzzer

CONFIG = parts_config(*PART_NAMES)
RED, GREEN, BUTTON, BUZZER = 23, 24, 17, 22


def lit(pins):
    return pins.pin(RED).state, pins.pin(GREEN).state


@pytest.fixture(autouse=True)
def on_sleep(monkeypatch):
    """No waiting; append callables to act during a sleep of parts."""
    actions = []
    monkeypatch.setattr(parts, "time", types.SimpleNamespace(sleep=lambda s: [a() for a in actions]))
    return actions


def test_disabled_parts_load_no_library_and_start_nothing(monkeypatch, pins):
    monkeypatch.setitem(sys.modules, "gpiozero", None)
    device = Parts(parts_config())  # smbus2, arecord and aplay are blocked by the guard
    device.open()
    device.close()
    assert device.failed == {}
    assert all(getattr(device, n) is None for n in ("button", "buzzer", "led", "pan_tilt"))
    assert not pins.pins


def test_importing_the_program_loads_no_part_library():
    code = "import sys, main; print([m for m in ('gpiozero', 'smbus2', 'lgpio') if m in sys.modules])"
    src = Path(__file__).parents[1] / "src" / "edge"
    done = subprocess.run([sys.executable, "-c", code], cwd=src, capture_output=True, text=True, timeout=30)
    assert done.stdout.strip() == "[]", done.stderr


def test_lgpio_is_requested_so_that_there_is_no_silent_fallback(monkeypatch):
    monkeypatch.delenv("GPIOZERO_PIN_FACTORY")
    parts._gpiozero()
    assert parts.os.environ["GPIOZERO_PIN_FACTORY"] == "lgpio"


def test_all_parts_open_and_close(pins, sound, bus):
    device = Parts(CONFIG)
    device.open()
    assert device.failed == {}
    assert device.button and device.buzzer and device.led and device.pan_tilt
    assert [c[0][0] for c in sound.calls] == ["aplay", "arecord"]
    assert lit(pins) == (0, 1)  # steady green
    assert not pins.pin(BUZZER).state
    assert not any(entry[0] == "block" for entry in bus.log)  # nothing moved
    led = device.led
    device.close()
    device.close()
    assert lit(pins) == (0, 0) and bus.closed == 1
    assert led._red.closed and led._green.closed
    for pin in (BUTTON, BUZZER, RED, GREEN):
        LED(pin).close()  # all pins are free again


@pytest.mark.parametrize("broken", PART_NAMES)
def test_one_failure_does_not_stop_the_others(pins, sound, bus, caplog, broken):
    blockers = []
    if broken in ("button", "buzzer", "led"):
        blockers.append(LED({"button": BUTTON, "buzzer": BUZZER, "led": RED}[broken]))
    elif broken == "audio":
        sound.errors["aplay"] = FileNotFoundError("aplay")
    else:
        bus.fail = lambda op, reg: OSError(121, "Remote I/O error") if op == "byte" else None
    device = Parts(CONFIG)
    with caplog.at_level(logging.ERROR):
        device.open()
    assert list(device.failed) == [broken]
    assert f"{broken} failed" in caplog.text
    for name in ("button", "buzzer", "led", "pan_tilt"):
        assert (getattr(device, name) is None) == (name == broken)
    if broken != "led":
        assert lit(pins) == (1, 0)  # steady red
    if broken == "pan_tilt":
        assert bus.closed == 1
    device.close()


def test_led_error_at_startup_does_not_stop_the_program(pins, sound, bus, monkeypatch):
    def broken(self, state):
        raise OSError("GPIO busy")

    monkeypatch.setattr(StatusLed, "show", broken)
    device = Parts(CONFIG)
    device.open()
    assert list(device.failed) == ["led"] and device.button
    device.close()


@pytest.mark.parametrize("active_high", [True, False])
def test_led_states(pins, active_high):
    led = StatusLed(dataclasses.replace(CONFIG.led, active_high=active_high))
    on, off = (1, 0) if active_high else (0, 1)
    assert lit(pins) == (off, off)
    for state, expected in (("ok", (off, on)), ("fault", (on, off)), ("off", (off, off))):
        led.show(state)
        assert lit(pins) == expected, state
    led.show("alarm")
    assert led._red._blink_thread.is_alive() and pins.pin(GREEN).state == off
    led.show("ok")
    assert led._red._blink_thread is None and lit(pins) == (off, on)
    led.close()


def test_unknown_led_state_changes_nothing(pins):
    led = StatusLed(CONFIG.led)
    led.show("ok")
    with pytest.raises(ValueError, match="unknown LED state"):
        led.show("green")
    assert lit(pins) == (0, 1)
    led.close()


def test_second_led_pin_failing_closes_the_first():
    blocker = LED(GREEN)
    with pytest.raises(GPIOPinInUse):
        StatusLed(CONFIG.led)
    LED(RED).close()
    blocker.close()


def test_button_released_opens():
    button = open_button(CONFIG.button)
    assert not button.is_pressed and button.pull_up
    button.close()


def test_button_held_at_start_fails_and_frees_the_pin(pins, on_sleep):
    on_sleep.append(lambda: pins.pin(BUTTON).drive_low())
    with pytest.raises(PartError, match="held down"):
        open_button(CONFIG.button)
    Button(BUTTON).close()


@pytest.mark.parametrize("active", ["alarm blink", "beep"])
def test_close_stops_a_running_pattern(pins, active):
    device = Parts(parts_config("led", "buzzer"))
    device.open()
    if active == "beep":
        device.buzzer.beep(10, 10, n=3)
        thread = device.buzzer._blink_thread
    else:
        device.led.show("alarm")
        thread = device.led._red._blink_thread
    assert thread.is_alive()
    device.close()
    assert not thread.is_alive()
    # A released pin floats (the mock keeps the last level); the pull-down resistor silences the buzzer.
    assert pins.pin(BUZZER).function == "input" and lit(pins) == (0, 0)


@pytest.mark.parametrize("broken", ["buzzer", "pan_tilt", "button"])
def test_close_continues_after_an_error(pins, bus, monkeypatch, caplog, broken):
    device = Parts(parts_config("button", "buzzer", "led", "pan_tilt"))
    device.open()
    others = [getattr(device, n) for n in ("button", "buzzer") if n != broken]
    if broken == "pan_tilt":
        bus.fail = lambda op, reg: OSError("bus gone")
    else:

        def fail(self):
            raise RuntimeError("close failed")

        monkeypatch.setattr(Buzzer if broken == "buzzer" else Button, "close", fail)
    with caplog.at_level(logging.ERROR):
        device.close()
    assert f"closing {broken} failed" in caplog.text
    assert all(d.closed for d in others)
    assert bus.closed == 1 and lit(pins) == (0, 0)
    device.close()
    monkeypatch.undo()


@pytest.mark.parametrize("opener, config", [(open_button, CONFIG.button), (open_buzzer, CONFIG.buzzer)])
def test_missing_gpio_library(monkeypatch, opener, config):
    monkeypatch.setitem(sys.modules, "gpiozero", None)
    with pytest.raises(ImportError):
        opener(config)
