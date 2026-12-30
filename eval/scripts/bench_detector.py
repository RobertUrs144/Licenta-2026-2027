"""M2 benchmark: person detection on the live camera, one raw file per run.

  bench_detector.py eval/scenarios/m2-detector.toml --trial
  bench_detector.py eval/scenarios/m2-detector.toml --series m2-a

--trial makes one short run, checks the setup and stores nothing; its numbers must not be
cited. --series makes all runs. Repeating the same command continues an interrupted series.

This process starts one child per run and samples temperature, clock and throttling, so that
sampling does not slow down the measured loop.
"""

import argparse
import fcntl
import json
import os
import platform
import random
import signal
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
from contextlib import contextmanager
from datetime import UTC, datetime
from importlib import metadata
from pathlib import Path

from common import DETECTOR, EDGE, MODELS, RAW, ROOT, file_checksums, git_state, sha256

SCHEMA = 1
# Bits of `vcgencmd get_throttled`: now, and since boot in the upper half.
UNDERVOLTAGE = 0x1 | 0x10000
SLOWED_DOWN = 0x2 | 0x4 | 0x8  # frequency capped, throttled, soft temperature limit
# Chosen: short, because a trial only checks the setup.
TRIAL = {"warmup_s": 5, "duration_s": 15}
FRAME_COLUMNS = ("seq", "warmup", "skipped", "candidates", "detections", "t_sensor_ns",
                 "t_read_start_ns", "t_received_ns", "t_pre_ns", "t_infer_ns", "t_done_ns")  # fmt: skip


class Refused(Exception):
    """The conditions for a measurement are not met."""


# ---------- the state of the Pi ----------


class Pi:
    """Everything read from the system, in one place so that tests can replace it."""

    def _vcgencmd(self, *args: str) -> str:
        done = subprocess.run(["vcgencmd", *args], capture_output=True, text=True, check=True, timeout=5)
        return done.stdout.strip().partition("=")[2]

    def throttled(self) -> int:
        return int(self._vcgencmd("get_throttled"), 16)

    def clock_mhz(self) -> int:
        return round(int(self._vcgencmd("measure_clock", "arm")) / 1e6)

    def temp_c(self) -> float:
        return int(Path("/sys/class/thermal/thermal_zone0/temp").read_text()) / 1000

    def governor(self) -> str:
        return Path("/sys/devices/system/cpu/cpu0/cpufreq/scaling_governor").read_text().strip()

    def cpu_percent(self, seconds: float = 5) -> float:
        def read() -> tuple[int, int]:
            # user, nice, system, idle, iowait, irq, softirq, steal; guest time is already in user
            values = [int(v) for v in Path("/proc/stat").read_text().splitlines()[0].split()[1:9]]
            return sum(values), values[3] + values[4]

        total, idle = read()
        time.sleep(seconds)
        total2, idle2 = read()
        return 100 * (1 - (idle2 - idle) / max(1, total2 - total))

    def claude_pids(self) -> list[int]:
        pids = []
        for path in Path("/proc").glob("[0-9]*/comm"):
            try:
                if path.read_text().strip() == "claude":
                    pids.append(int(path.parent.name))
            except OSError:
                pass  # the process has ended
        return pids

    def describe(self) -> dict:
        def package(name: str) -> str:
            command = ["dpkg-query", "-W", "-f=${Version}", name]
            return subprocess.run(command, capture_output=True, text=True, check=True).stdout

        release = platform.freedesktop_os_release()
        pip = ("numpy", "opencv-python-headless", "onnxruntime", "ncnn")
        return {
            "hardware": {
                "model": Path("/proc/device-tree/model").read_text().rstrip("\0"),
                "ram_kb": int(Path("/proc/meminfo").read_text().split()[1]),
            },
            "software": {
                "os": release["PRETTY_NAME"],
                "kernel": platform.release(),
                "python": platform.python_version(),
                **{name: metadata.version(name) for name in pip},
                **{name: package(name) for name in ("python3-picamera2", "python3-libcamera")},
            },
        }


class Sampler(threading.Thread):
    """Reads temperature, clock and throttling about once a second."""

    def __init__(self, pi: Pi, interval_s: float = 1.0):
        super().__init__(daemon=True)
        self._pi, self._interval_s, self._stop_event = pi, interval_s, threading.Event()
        self.samples = {"t_ns": [], "temp_c": [], "clock_mhz": [], "throttled": []}
        self.errors = 0

    def run(self) -> None:
        while True:
            try:
                row = (time.monotonic_ns(), self._pi.temp_c(), self._pi.clock_mhz(), self._pi.throttled())
                for column, value in zip(self.samples.values(), row, strict=True):
                    column.append(value)
            except (OSError, ValueError, subprocess.SubprocessError):
                self.errors += 1
            if self._stop_event.wait(self._interval_s):
                return

    def finish(self) -> dict:
        self._stop_event.set()
        self.join(10)
        return {**self.samples, "errors": self.errors}


# ---------- one run, in its own process ----------


def measure(source, detector, warmup_s: float, duration_s: float, stop: threading.Event) -> dict:
    """Reads and processes frames. t0_ns is the end of the warm-up."""
    frames = {name: [] for name in FRAME_COLUMNS}
    clock = time.monotonic_ns
    result = {"status": "complete", "reason": None, "t0_ns": None, "frames": frames}
    warm_until = clock() + int(warmup_s * 1e9)
    end = None
    try:
        while end is None or clock() < end:
            if stop.is_set():
                result.update(status="aborted", reason="stopped by the user")
                break
            if end is None and clock() >= warm_until:
                result["t0_ns"] = clock()
                end = result["t0_ns"] + int(duration_s * 1e9)
            read_start = clock()
            frame = source.read()
            blob, box = detector.preprocess(frame.image)
            prepared = clock()
            raw = detector.infer(blob)
            inferred = clock()
            people, candidates = detector.postprocess(raw, box, frame.image)
            done = clock()
            row = (frame.seq, end is None, frame.skipped, candidates, len(people), frame.t_sensor_ns,
                   read_start, frame.t_received_ns, prepared, inferred, done)  # fmt: skip
            for column, value in zip(frames.values(), row, strict=True):
                column.append(value)
    except Exception as e:
        result.update(status="aborted", reason=f"{type(e).__name__}: {e}")
    return result


def child(job: dict, output: Path) -> int:
    import cv2

    from config import load_config
    from vision.camera import CameraSource
    from vision.detector import BACKENDS, INPUT_SIZES, Detector, model_folder

    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    cv2.setNumThreads(1)
    run, size = job["run"], job["size"]
    backend = BACKENDS[job["runtime"]](model_folder(MODELS, job["runtime"], size), run["threads"])
    detector = Detector(backend, INPUT_SIZES[size], run["conf"], run["iou"])
    source = CameraSource(load_config(EDGE / "config.toml").camera)
    try:
        source.open()
        result = measure(source, detector, run["warmup_s"], run["duration_s"], stop)
    finally:
        source.close()
    result["runtime_options"] = backend.options
    output.write_text(json.dumps(result))
    return 0


def run_child(job: dict, stop: threading.Event) -> dict:
    """Starts the child and returns its result, or an aborted result if it died."""
    # Chosen margins: 120 s for loading and closing, 30 s to stop when asked.
    limit = job["run"]["warmup_s"] + job["run"]["duration_s"] + 120
    with tempfile.TemporaryDirectory() as folder:
        output = Path(folder) / "result.json"
        command = [sys.executable, __file__, "--child", json.dumps(job), str(output)]
        # Its own session, so that Ctrl-C reaches it only through this process.
        process = subprocess.Popen(command, cwd=ROOT, start_new_session=True)
        deadline, reason, asked = time.monotonic() + limit, None, False
        while process.poll() is None:
            if stop.is_set() and not asked:
                process.terminate()
                asked, deadline = True, time.monotonic() + 30
            if time.monotonic() > deadline:
                reason = "the run did not end in time"
                process.kill()
                process.wait()
                break
            time.sleep(0.2)
        if reason is None and process.returncode == 0 and output.exists():
            return json.loads(output.read_text())
    reason = reason or f"the measuring process ended with code {process.returncode}"
    return {"status": "aborted", "reason": reason, "t0_ns": None, "frames": None, "runtime_options": None}


# ---------- series ----------


def plan(matrix: dict) -> list[dict]:
    """All runs in order: each repetition holds every configuration once, shuffled."""
    rng = random.Random(matrix["seed"])
    jobs = []
    for repetition in range(1, matrix["repetitions"] + 1):
        block = [(runtime, size) for runtime in matrix["runtimes"] for size in matrix["sizes"]]
        rng.shuffle(block)
        jobs += [
            {"runtime": runtime, "size": size, "repetition": repetition, "position": position}
            for position, (runtime, size) in enumerate(block, 1)
        ]
    return jobs


def model_files() -> dict:
    """Checksums of the converted models, provided that they passed check_detector.py."""
    try:
        check = json.loads((MODELS / "check.json").read_text())
        files = {name: file_checksums(MODELS / name) for name in check["files"]}
        json.loads((MODELS / "manifest.json").read_text())
    except (OSError, ValueError) as e:
        raise Refused(f"run eval/scripts/check_detector.py first ({e})") from e
    if not check["passed"] or files != check["files"] or check.get("detector_sha256") != sha256(DETECTOR):
        raise Refused("check_detector.py did not pass, or the models or detector.py changed; run it again")
    return files


def check_conditions(pi: Pi, conditions: dict) -> dict:
    """Checks what must hold before every run. Heat is no reason to refuse here."""
    flags, governor, claude = pi.throttled(), pi.governor(), pi.claude_pids()
    if flags & UNDERVOLTAGE:
        raise Refused(f"undervoltage since the last boot ({flags:#x}); check the supply, reboot")
    if governor != conditions["governor"]:
        raise Refused(f"the CPU governor is {governor}, expected {conditions['governor']}")
    if claude:
        raise Refused(f"Claude Code is running (process {', '.join(map(str, claude))}); close it first")
    busy = pi.cpu_percent()
    if busy > conditions["other_cpu_max_percent"]:
        raise Refused(f"other programs use {busy:.0f}% of the CPU; close them (for example the browser)")
    return {"throttled": flags, "governor": governor, "other_cpu_percent": round(busy, 1)}


def cool_down(pi: Pi, conditions: dict, stop: threading.Event) -> float:
    """Waits at least the minimum pause, until the Pi is cool enough. Returns its temperature.

    The first run waits as well, so that no run gets a different start.
    """
    started = time.monotonic()
    minimum = conditions["cooldown_min_s"]
    while not stop.is_set():
        waited, temp = time.monotonic() - started, pi.temp_c()
        if waited >= minimum and temp <= conditions["start_temp_max_c"]:
            return temp
        if waited > max(minimum, conditions["cooldown_max_s"]):
            limit = conditions["start_temp_max_c"]
            raise Refused(f"still {temp:.1f} C after {waited:.0f} s, the limit is {limit} C")
        stop.wait(2)
    return pi.temp_c()


def existing_runs(series: str, raw: Path) -> list[dict]:
    runs = []
    for path in sorted(raw.glob(f"*_{series}_*.json")):
        try:
            data = json.loads(path.read_text())
        except ValueError:
            print(f"warning: {path.name} is not readable and counts as aborted")
            continue
        if data.get("series") == series:
            runs.append(data)
    return runs


def write_raw(record: dict, raw: Path) -> Path:
    raw.mkdir(parents=True, exist_ok=True)
    path = raw / f"{record['run_id']}.json"
    with open(path, "x", encoding="utf-8") as file:  # "x" never overwrites
        json.dump(record, file)
        file.flush()
        os.fsync(file.fileno())
    return path


def tracked_state(scenario_path: Path) -> dict:
    """What identifies the code, settings and models. It must stay the same for a whole series."""
    git = git_state()
    if git["changed"]:
        raise Refused("uncommitted changes, so runs could not be traced: " + ", ".join(git["changed"]))
    content = tomllib.loads(scenario_path.read_text())
    models = model_files()
    manifest = json.loads((MODELS / "manifest.json").read_text())
    return {
        "commit": git["commit"],
        "scenario": {"path": scenario_path.name, "sha256": sha256(scenario_path), "content": content},
        "camera_config_sha256": sha256(EDGE / "config.toml"),
        "models": models,
        "conversion": {key: manifest[key] for key in ("weights", "precision", "versions")},
    }


def state_after(pi: Pi) -> dict:
    """The conditions right after a run. A failed reading must not lose the run."""

    def read(function):
        try:
            return function()
        except (OSError, ValueError, subprocess.SubprocessError):
            return None

    busy = read(pi.cpu_percent)
    return {
        "throttled": read(pi.throttled),
        "claude_pids": read(pi.claude_pids),
        "other_cpu_percent": None if busy is None else round(busy, 1),
    }


def judge(result: dict, samples: dict, after: dict, unchanged: bool) -> None:
    """Decides whether a complete run counts. Slowing down from heat does not make it invalid."""
    if result["status"] != "complete":
        return
    seen = after["throttled"] or 0
    for flags in samples["throttled"]:
        seen |= flags
    if seen & UNDERVOLTAGE:
        result.update(status="invalid", reason="undervoltage during the run")
    elif after["claude_pids"]:
        result.update(status="invalid", reason="Claude Code was started during the run")
    elif not unchanged:
        result.update(status="invalid", reason="code, settings or models changed during the run")


@contextmanager
def only_one_benchmark():
    """Two benchmarks at the same time would slow each other down."""
    if not MODELS.is_dir():
        raise Refused(f"{MODELS} is missing; run export_yolov8n.py and check_detector.py first")
    with open(MODELS / "bench.lock", "w") as file:
        try:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Refused("another benchmark is already running") from None
        yield


def run_series(scenario_path: Path, series: str, pi: Pi, stop: threading.Event, raw: Path = RAW,
               start=run_child) -> int:  # fmt: skip
    tracked = tracked_state(scenario_path)
    scenario = tracked["scenario"]["content"]
    fixed = {"schema": SCHEMA, "series": series, **tracked, **pi.describe()}

    def unchanged() -> bool:
        try:
            return tracked_state(scenario_path) == tracked
        except (Refused, OSError, ValueError, subprocess.SubprocessError):
            return False

    earlier = existing_runs(series, raw)
    for run in earlier:
        differs = [key for key, value in fixed.items() if run.get(key) != value]
        if differs:
            raise Refused(f"series {series} started with a different {', '.join(differs)}; use a new name")
    finished = {(r["runtime"], r["size"], r["repetition"]) for r in earlier if r["status"] == "complete"}
    jobs = plan(scenario["matrix"])
    todo = [job for job in jobs if (job["runtime"], job["size"], job["repetition"]) not in finished]
    print(f"series {series}: {len(jobs) - len(todo)} of {len(jobs)} runs done, {len(todo)} to go")

    for index, job in enumerate(todo):
        start_temp = cool_down(pi, scenario["conditions"], stop)
        if stop.is_set():
            break
        if not unchanged():
            raise Refused("code, settings or models changed since the series started; use a new name")
        before = check_conditions(pi, scenario["conditions"])
        started = datetime.now(UTC)
        name = f"{job['runtime']}-{job['size']}_r{job['repetition']}"
        print(f"[{index + 1}/{len(todo)}] {name}, start at {start_temp:.1f} C", flush=True)
        sampler = Sampler(pi)
        sampler.start()
        result = start({**job, "run": scenario["run"]}, stop)
        samples = sampler.finish()
        after = state_after(pi)
        judge(result, samples, after, unchanged())
        record = {
            "run_id": f"{started:%Y%m%dT%H%M%SZ}_{series}_{name}",
            **fixed,
            **job,
            "started_utc": started.isoformat(timespec="seconds"),
            "boot_id": Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
            "command": " ".join([Path(sys.executable).name, *sys.argv]),
            "before": {**before, "temp_c": start_temp},
            "after": after,
            **result,
            "samples": samples,
        }
        path = write_raw(record, raw)
        print(f"    {result['status']}{': ' + result['reason'] if result['reason'] else ''}, {path.name}")
        if result["status"] != "complete":
            print("series stopped; repeat the command to continue")
            return 1
    if stop.is_set():
        print("stopped by the user; repeat the command to continue")
        return 1
    print("series complete")
    return 0


def run_trial(scenario_path: Path, config: str, pi: Pi, stop: threading.Event, start=run_child) -> int:
    """One short run that stores nothing. Problems that would stop a series are only shown."""
    scenario = tomllib.loads(scenario_path.read_text())
    model_files()
    runtime, _, size = config.partition("-")
    if runtime not in scenario["matrix"]["runtimes"] or size not in map(str, scenario["matrix"]["sizes"]):
        raise Refused(f"unknown configuration {config}, use for example ncnn-640")
    print(f"TRIAL of {config}: nothing is stored, do not cite these numbers")
    print(f"temperature before: {pi.temp_c():.1f} C, limit for a series: "
          f"{scenario['conditions']['start_temp_max_c']} C")  # fmt: skip
    try:
        check_conditions(pi, scenario["conditions"])
        print("conditions for a series: met")
    except Refused as e:
        print(f"conditions for a series: NOT met: {e}")
    sampler = Sampler(pi)
    sampler.start()
    result = start({"runtime": runtime, "size": int(size), "run": {**scenario["run"], **TRIAL}}, stop)
    samples = sampler.finish()
    if result["status"] != "complete":
        print(f"trial {result['status']}: {result['reason']}")
        return 1
    frames, t0 = result["frames"], result["t0_ns"]
    counted = [i for i, warm in enumerate(frames["warmup"]) if not warm]
    in_time = [i for i in counted if frames["t_done_ns"][i] < t0 + TRIAL["duration_s"] * 1e9]
    with_person = sum(1 for i in counted if frames["detections"][i])
    slowed = sum(1 for flags in samples["throttled"] if flags & SLOWED_DOWN)
    print(f"about {len(in_time) / TRIAL['duration_s']:.1f} frames processed per second")
    print(f"person found in {with_person} of {len(counted)} frames")
    print(f"highest temperature {max(samples['temp_c'], default=float('nan')):.1f} C, "
          f"slowed down in {slowed} of {len(samples['throttled'])} samples")  # fmt: skip
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    parser.add_argument("scenario", type=Path, nargs="?")
    parser.add_argument("--series", help="name of the series: letters, digits and '-'")
    parser.add_argument("--trial", action="store_true")
    parser.add_argument("--config", default="ncnn-640", help="configuration of the trial")
    parser.add_argument("--child", nargs=2, metavar=("JOB", "OUTPUT"), help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.child:
        return child(json.loads(args.child[0]), Path(args.child[1]))
    if not args.scenario or args.trial == bool(args.series):
        parser.error("give a scenario and either --trial or --series NAME")
    if args.series and not args.series.replace("-", "").isalnum():
        parser.error("the series name may contain only letters, digits and '-'")

    stop = threading.Event()
    signals = [signal.SIGINT, signal.SIGTERM]
    # SIGHUP: the terminal or SSH session was closed. It is ignored when started with nohup.
    if signal.getsignal(signal.SIGHUP) != signal.SIG_IGN:
        signals.append(signal.SIGHUP)
    for sig in signals:
        signal.signal(sig, lambda *_: stop.set())
    try:
        with only_one_benchmark():
            if args.trial:
                return run_trial(args.scenario, args.config, Pi(), stop)
            return run_series(args.scenario, args.series, Pi(), stop)
    except Refused as e:
        print(f"refused: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
