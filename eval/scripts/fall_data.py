"""Reads UR Fall sequences: images, frame times and labels."""

import csv
import re
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from get_urfall import FOLDER, LABELS, SEQUENCES

# Images at the end of a sequence for which the dataset gives no time. They are left out
# (adr/eval/dataset-ur-fall.md). Any other missing time is an error.
WITHOUT_TIME = {"adl-37": 20}
LYING, NOT_LYING = 1, -1  # 0 is a transition


@dataclass(frozen=True, slots=True)
class Sequence:
    name: str
    is_fall: bool
    frames: tuple[int, ...]  # frame numbers of the images
    times: tuple[float, ...]  # seconds since the start
    labels: tuple[int | None, ...]  # None: no label


def _rows(path: Path) -> list[list[str]]:
    with open(path, newline="", encoding="utf-8") as file:
        return [row for row in csv.reader(file) if row]


def _image_names(archive: zipfile.ZipFile) -> dict[int, str]:
    found = {}
    for name in archive.namelist():
        if match := re.search(r"-rgb-(\d+)\.png$", name):
            found[int(match[1])] = name
    return dict(sorted(found.items()))


def load(folder: Path = FOLDER, names: list[str] = SEQUENCES) -> list[Sequence]:
    """Raises ValueError if images, times and labels of a sequence do not fit together."""
    labels: dict[str, dict[int, int]] = {}
    for file in LABELS:
        for row in _rows(folder / file):
            labels.setdefault(row[0], {})[int(row[1])] = int(row[2])
    sequences, problems = [], []
    for name in names:
        times = {int(r[0]): float(r[1]) / 1000 for r in _rows(folder / f"{name}-data.csv")}
        with zipfile.ZipFile(folder / f"{name}-cam0-rgb.zip") as archive:
            frames = tuple(_image_names(archive))
        known = labels.get(name, {})
        if (left_out := WITHOUT_TIME.get(name)) and set(frames[-left_out:]).isdisjoint(times):
            known = {f: label for f, label in known.items() if f not in frames[-left_out:]}
            frames = frames[:-left_out]
        if missing := set(frames) - times.keys():
            problems.append(f"{name}: {len(missing)} of {len(frames)} images have no time")
            continue
        if extra := known.keys() - set(frames):
            problems.append(f"{name}: {len(extra)} labels have no image")
        seconds = tuple(times[f] for f in frames)
        if any(b <= a for a, b in zip(seconds, seconds[1:], strict=False)):
            problems.append(f"{name}: times do not increase")
        is_fall = name.startswith("fall")
        sequences.append(Sequence(name, is_fall, frames, seconds, tuple(known.get(f) for f in frames)))
    if problems:
        raise ValueError("; ".join(problems))
    return sequences


def images(sequence: Sequence, folder: Path = FOLDER) -> Iterator[np.ndarray]:
    with zipfile.ZipFile(folder / f"{sequence.name}-cam0-rgb.zip") as archive:
        names = _image_names(archive)
        for frame in sequence.frames:
            image = cv2.imdecode(np.frombuffer(archive.read(names[frame]), np.uint8), cv2.IMREAD_COLOR)
            if image is None:
                raise ValueError(f"{sequence.name}: image {frame} cannot be read")
            yield image
