"""Local parts next to the camera. A part that fails is reported, and the program continues."""

import logging
import os
import time

import audio
from config import ButtonConfig, BuzzerConfig, Config, LedConfig
from pantilt import PanTilt

log = logging.getLogger(__name__)

DEBOUNCE_S = 0.05  # chosen
BLINK_S = 0.5  # chosen


class PartError(Exception):
    pass


def _gpiozero():
    # Without this, gpiozero falls back to other pin libraries when lgpio fails.
    os.environ.setdefault("GPIOZERO_PIN_FACTORY", "lgpio")
    import gpiozero

    return gpiozero


def open_button(config: ButtonConfig):
    """The "I'm OK" button, between the pin and ground."""
    button = _gpiozero().Button(config.pin, pull_up=True, bounce_time=DEBOUNCE_S)
    time.sleep(DEBOUNCE_S)
    if button.is_pressed:
        button.close()
        # It would dismiss every alarm.
        raise PartError("the button is held down or its wire touches ground")
    return button


def open_buzzer(config: BuzzerConfig):
    """Use only beep(on, off, n) with a fixed n, never on(), so that it cannot stay on."""
    return _gpiozero().Buzzer(config.pin)


class StatusLed:
    """Steady green: working. Steady red: a part failed. Blinking red: fall alarm. Off: not running."""

    def __init__(self, config: LedConfig):
        led = _gpiozero().LED
        self._red = led(config.red_pin, active_high=config.active_high)
        try:
            self._green = led(config.green_pin, active_high=config.active_high)
        except BaseException:
            self._red.close()
            raise

    def show(self, state: str) -> None:
        if state not in ("ok", "fault", "alarm", "off"):
            raise ValueError(f"unknown LED state {state}")
        self._red.off()
        self._green.off()
        if state == "ok":
            self._green.on()
        elif state == "fault":
            self._red.on()
        elif state == "alarm":
            self._red.blink(BLINK_S, BLINK_S)

    def close(self) -> None:
        try:
            self.show("off")
        finally:
            self._red.close()
            self._green.close()


def _open_pan_tilt(config) -> PanTilt:
    pan_tilt = PanTilt(config)
    pan_tilt.open()
    return pan_tilt


class Parts:
    """Opens the enabled parts. A part that is disabled or failed is None."""

    NAMES = ("button", "buzzer", "led", "audio", "pan_tilt")

    def __init__(self, config: Config):
        self._config = config
        self.button = self.buzzer = self.led = self.pan_tilt = None
        self.failed: dict[str, str] = {}

    def enabled(self, name: str) -> bool:
        return getattr(self._config, name).enabled

    def open(self) -> None:
        openers = {
            "button": open_button,
            "buzzer": open_buzzer,
            "led": StatusLed,
            "audio": audio.check,
            "pan_tilt": _open_pan_tilt,
        }
        for name in self.NAMES:
            if not self.enabled(name):
                continue
            try:
                part = openers[name](getattr(self._config, name))
            except Exception as e:
                self.failed[name] = f"{type(e).__name__}: {e}"
                log.error("%s failed and is not used: %s", name, self.failed[name])
                continue
            if name != "audio":  # only checked, nothing stays open
                setattr(self, name, part)
        if self.led:
            try:
                self.led.show("fault" if self.failed else "ok")
            except Exception as e:
                self.failed["led"] = f"{type(e).__name__}: {e}"
                log.error("led failed: %s", self.failed["led"])

    def close(self) -> None:
        for name in ("buzzer", "pan_tilt", "button", "led"):
            part = getattr(self, name)
            setattr(self, name, None)
            if part is None:
                continue
            try:
                part.close()
            except Exception:
                log.exception("closing %s failed", name)
