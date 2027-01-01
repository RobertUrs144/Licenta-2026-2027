"""Tests one part by hand, also while it is still disabled in config.toml.

  venv/bin/python src/edge/try_part.py button|led|speaker|mic|duplex|pan|tilt|checkin

Stop the edge program first. The first pan and tilt test is done without the camera mounted.
"""

import argparse
import select
import signal
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import audio
from checkin import CheckIn
from config import Config, ConfigError, load_config
from events import new_event
from pantilt import PanTilt
from parts import StatusLed, open_button
from vision.fall import Fall

CENTRE_US, STEP_US = 1500, 100  # chosen
PLAYBACK_LEVEL = 0.2  # chosen: recordings are quiet, so they are played louder


def button(config: Config, args) -> None:
    device = open_button(config.button)
    try:
        device.when_pressed = lambda: print("pressed", flush=True)
        device.when_released = lambda: print("released", flush=True)
        print("press the button a few times (20 s); each press must print one line of each kind")
        time.sleep(20)
    finally:
        device.close()


def led(config: Config, args) -> None:
    device = StatusLed(config.led)
    try:
        for state, text in (("ok", "green"), ("fault", "red"), ("alarm", "blinking red")):
            print(text, flush=True)
            device.show(state)
            time.sleep(3)
    finally:
        device.close()


def speaker(config: Config, args) -> None:
    print("a quiet tone for 2 s")
    audio.play(config.audio, audio.tone(2))


def _print_peaks(samples) -> list[float]:
    levels = audio.peaks(samples)
    print(f"loudest sample: left {levels[0]:.4f}, right {levels[1]:.4f} (0 to 1)")
    if max(levels) == 0:
        raise audio.AudioError("the microphone sends no signal")
    return levels


def mic(config: Config, args) -> None:
    print("speak for 5 s", flush=True)
    samples = audio.record(config.audio, 5)
    levels = _print_peaks(samples)
    channel = levels.index(max(levels))
    voice = samples[:, channel] - samples[:, channel].mean()
    print("playing it back")
    audio.play(config.audio, voice * (PLAYBACK_LEVEL / levels[channel]))


def duplex(config: Config, args) -> None:
    print("records while the tone plays", flush=True)
    with ThreadPoolExecutor(1) as pool:
        recording = pool.submit(audio.record, config.audio, 4)
        time.sleep(1)
        audio.play(config.audio, audio.tone(2))
        samples = recording.result()
    _print_peaks(samples[: audio.RATE // 2])
    _print_peaks(samples[audio.RATE * 3 // 2 : audio.RATE * 5 // 2])
    print("the second line (with the tone) should be clearly higher than the first (before it)")


def servo(config: Config, args) -> None:
    device = PanTilt(config.pan_tilt)
    device.open()
    try:
        steps = (CENTRE_US, CENTRE_US + STEP_US, CENTRE_US - STEP_US, CENTRE_US)
        for pulse in steps if args.pulse is None else (args.pulse,):
            print(f"{args.part}: asked {pulse} us, applied {device.move(args.part, pulse)} us", flush=True)
            time.sleep(1)
    finally:
        device.close()


class _Printed(audio.Speaker):
    """Without the speaker or a recording, the name of the message is shown instead."""

    def play(self, path: Path) -> bool:
        print(f"message: {path.stem}", flush=True)
        return super().play(path)


def checkin(config: Config, args) -> None:
    """One invented fall in a temporary folder. Nothing is sent to the server."""
    prompts = Path(__file__).resolve().parents[2] / config.checkin.prompts / config.checkin.language
    with tempfile.TemporaryDirectory() as folder:
        # Enter stands in for a button that is not connected, so there is always one.
        enter = SimpleNamespace(when_pressed=None)
        parts = SimpleNamespace(button=enter, led=None, failed={})
        run = CheckIn(Path(folder), prompts, parts, _Printed(config.audio), None)
        real = open_button(config.button) if config.button.enabled else None
        run.start()
        if real:
            real.when_pressed = lambda: enter.when_pressed()
        try:
            now = time.monotonic()
            run.fall(new_event(Fall(now - 2, now)), now)
            print('press the button or Enter for "I\'m OK", or wait (about 20 s)', flush=True)
            if select.select([sys.stdin], [], [], 25)[0]:
                sys.stdin.readline()
                enter.when_pressed()
                time.sleep(3)
        finally:
            run.close()
            if real:
                real.close()
        for path in Path(folder).glob("*.outcome.json"):
            print(path.read_text())


TESTS = {
    "button": button,
    "led": led,
    "speaker": speaker,
    "mic": mic,
    "duplex": duplex,
    "pan": servo,
    "tilt": servo,
    "checkin": checkin,
}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    parser.add_argument("part", choices=TESTS)
    parser.add_argument("--pulse", type=int, help="one servo move, in microseconds; always limited")
    parser.add_argument("--config", type=Path, default=Path(__file__).with_name("config.toml"))
    args = parser.parse_args(argv)
    # A normal exit, so that every part is switched off.
    for sig in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, lambda number, _: sys.exit(128 + number))
    try:
        TESTS[args.part](load_config(args.config), args)
    except KeyboardInterrupt:
        print("stopped")
        return 1
    except ConfigError as e:
        print(f"configuration error: {e}", file=sys.stderr)
        return 2
    except Exception as e:
        print(f"FAILED: {type(e).__name__}: {e}", file=sys.stderr)
        return 1
    print("done; it passed only if you saw or heard the right thing")
    return 0


if __name__ == "__main__":
    sys.exit(main())
