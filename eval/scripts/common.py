"""Shared by the evaluation scripts: paths, checksums and the state of the repository."""

import hashlib
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
EDGE = ROOT / "src" / "edge"
DETECTOR = EDGE / "vision" / "detector.py"
MODELS = ROOT / "models" / "yolov8n"
RAW = ROOT / "results" / "raw" / "m2-detector"
DERIVED = ROOT / "results" / "derived" / "m2-detector"

if str(EDGE) not in sys.path:
    sys.path.insert(0, str(EDGE))


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def file_checksums(folder: Path) -> dict[str, str]:
    return {p.name: sha256(p) for p in sorted(folder.iterdir())}


def git_state() -> dict:
    """The commit, and the changed files outside results/."""

    def git(*args: str) -> str:
        return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=True).stdout

    changed = git("status", "--porcelain", "--untracked-files=all", "--", ".", ":!results").splitlines()
    return {"commit": git("rev-parse", "HEAD").strip(), "changed": [line[3:] for line in changed]}
