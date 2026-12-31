"""Records one of the 50 local scenarios as single images. No detection runs here.

  record_scenario.py 1            record scenario 1
  record_scenario.py --list       show the plan and what is already recorded

Images stay in recordings/m3-local/ (outside git) and are deleted after the defence.
Safety and rules: adr/eval/local-fall-scenarios.md. Never practise falls alone.
"""

import argparse
import csv
import json
import os
import shutil
import sys
import time
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

import cv2

from bench_detector import Pi
from common import EDGE, ROOT, file_checksums, git_state
from config import load_config
from vision.camera import CameraSource
from vision.frames import CameraError, Frame, FrameSource

PLAN = ROOT / "eval" / "scenarios" / "m3-local-50.csv"
FOLDER = ROOT / "recordings" / "m3-local"
COUNTDOWN_S, LENGTH_S = 10, 20
MIN_FREE_BYTES = 2_000_000_000  # chosen: more than one recording needs


def read_plan(path: Path = PLAN) -> dict[int, dict]:
    with open(path, newline="", encoding="utf-8") as file:
        return {int(row["number"]): row for row in csv.DictReader(file)}


def takes(number: int, folder: Path) -> list[int]:
    """Numbers of the takes that exist, also if some were moved away."""
    return sorted(int(path.name.rpartition("take")[2]) for path in folder.glob(f"{number:02}-take*"))


def record(source: FrameSource, countdown_s: float, length_s: float) -> list[Frame]:
    """Counts down with the camera already running, then keeps length_s of frames in memory."""
    source.open()
    try:
        begin = time.monotonic() + countdown_s
        shown = None
        while (left := begin - time.monotonic()) > 0:
            source.read()
            if (seconds := int(left) + 1) != shown:
                shown = seconds
                print(f"{seconds} ", end="", flush=True)
        print("\n\aSTART (recording)", flush=True)
        frames = [source.read()]
        while frames[-1].t_sensor_ns - frames[0].t_sensor_ns < length_s * 1e9:
            frames.append(source.read())
        print("\aSTOP, you can get up", flush=True)
        return frames
    finally:
        source.close()


def describe(scenario: dict, reason: str | None) -> dict:
    """How the recording was made, so that results can be traced to it. Read before recording."""
    git = git_state()
    return {
        "scenario": scenario,
        "started_utc": datetime.now(UTC).isoformat(timespec="seconds"),
        "reason_for_repeat": reason,
        "commit": git["commit"],
        "uncommitted_changes": git["changed"],
        "command": " ".join([Path(sys.executable).name, *sys.argv]),
        "camera_config": asdict(load_config(EDGE / "config.toml").camera),
        "countdown_s": COUNTDOWN_S,
        "length_s": LENGTH_S,
        **Pi().describe(),
    }


def save(frames: list[Frame], about: dict, take: Path) -> None:
    """Writes to a temporary folder first. If anything fails, no images are left behind."""
    part = take.with_name(f".{take.name}.part")
    part.mkdir(parents=True, mode=0o700)
    start = frames[0].t_sensor_ns
    try:
        with open(part / "times.csv", "w", newline="", encoding="utf-8") as file:
            writer = csv.writer(file)
            writer.writerow(("frame", "time_ms", "skipped"))
            for i, frame in enumerate(frames, 1):
                ok, png = cv2.imencode(".png", frame.image, [cv2.IMWRITE_PNG_COMPRESSION, 1])
                if not ok:
                    raise OSError(f"image {i} could not be encoded")
                # Not cv2.imwrite, which does not notice when the disk becomes full.
                (part / f"{i:04}.png").write_bytes(png.tobytes())
                writer.writerow((i, round((frame.t_sensor_ns - start) / 1e6, 1), frame.skipped))
        about = {**about, "sha256": file_checksums(part)}
        (part / "about.json").write_text(json.dumps(about, indent=1) + "\n")
        os.sync()
        part.rename(take)
    except BaseException:
        shutil.rmtree(part, ignore_errors=True)
        raise


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    parser.add_argument("number", type=int, nargs="?")
    parser.add_argument("--list", action="store_true")
    args = parser.parse_args(argv)
    plan = read_plan()
    if args.list:
        for number, row in plan.items():
            print(f"{number:>2}  takes: {len(takes(number, FOLDER))}  {row['kind']:<8} {row['action']}")
        return 0
    if args.number not in plan:
        parser.error(f"give a scenario number from 1 to {len(plan)}, or --list")
    scenario = plan[args.number]
    FOLDER.mkdir(parents=True, exist_ok=True, mode=0o700)
    if shutil.disk_usage(FOLDER).free < MIN_FREE_BYTES:
        print("not enough free space on the disk", file=sys.stderr)
        return 1
    earlier, reason = takes(args.number, FOLDER), None
    take = FOLDER / f"{args.number:02}-take{max(earlier, default=0) + 1}"
    print(f"scenario {args.number}: {scenario['action']} ({scenario['direction']})")
    try:
        while earlier and not reason:
            reason = input("Earlier takes are kept. Why do you repeat this scenario? ").strip()
        if scenario["kind"] == "fall":
            print("Mattress in place, another adult present? After the fall stay down until STOP.")
        print("The other person reads the screen and calls out START, STOP or FAILED.")
        input(f"Press Enter; recording starts {COUNTDOWN_S} s later and lasts {LENGTH_S} s. ")
        about = describe(scenario, reason)
        frames = record(CameraSource(load_config(EDGE / "config.toml").camera), COUNTDOWN_S, LENGTH_S)
        print("saving, please wait", flush=True)
        save(frames, about, take)
    except (KeyboardInterrupt, EOFError):
        print("\nstopped, nothing was saved")
        return 1
    except (CameraError, OSError) as e:
        print(f"\a\a\aFAILED, get up. Nothing was saved: {e}", flush=True)
        return 1
    seconds = (frames[-1].t_sensor_ns - frames[0].t_sensor_ns) / 1e9
    print(f"saved {len(frames)} images, {seconds:.1f} s, in {take}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
