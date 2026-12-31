"""Downloads the front-camera part of the UR Fall dataset (about 4.5 GB) and checks it.

  get_urfall.py

Run it again after an interruption: finished files are kept and partial ones continue.
Licence CC BY-NC-SA 4.0, so the files stay in data/ (outside git). Cite Kwolek & Kepski (2014).
The page gives no checksums. The first complete download writes ours, and later ones must match.
"""

import json
import subprocess
import sys
import zipfile
import zlib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from common import ROOT, sha256

URL = "https://fenix.ur.edu.pl/~mkepski/ds/data/"
FOLDER = ROOT / "data" / "ur-fall"
CHECKSUMS = ROOT / "eval" / "scenarios" / "ur-fall-checksums.json"
SEQUENCES = [f"fall-{i:02}" for i in range(1, 31)] + [f"adl-{i:02}" for i in range(1, 41)]
LABELS = ("urfall-cam0-falls.csv", "urfall-cam0-adls.csv")
CONNECTIONS = 3  # the server is slow; more would be impolite


def names() -> list[str]:
    small = [*LABELS, *(f"{s}-data.csv" for s in SEQUENCES)]
    return small + [f"{s}-cam0-rgb.zip" for s in SEQUENCES]


def check(path: Path) -> None:
    """Raises ValueError if the file is damaged or is an error page."""
    if path.name.removesuffix(".part").endswith(".zip"):
        try:
            with zipfile.ZipFile(path) as archive:
                bad = archive.testzip()
        except (zipfile.BadZipFile, zlib.error, EOFError) as e:
            raise ValueError(f"not a valid zip ({e})") from e
        if bad:
            raise ValueError(f"damaged image {bad}")
    elif path.stat().st_size == 0 or path.read_bytes().lstrip(b"\xef\xbb\xbf \t\r\n")[:1] == b"<":
        raise ValueError("not a CSV file")


def fetch(name: str, folder: Path = FOLDER) -> str | None:
    """Downloads one file if needed. Returns an error text or None."""
    path, part = folder / name, folder / f"{name}.part"
    if path.exists():
        return None
    command = ["curl", "-fsSL", "-C", "-", "--retry", "10", "--retry-delay", "10", "--retry-all-errors"]
    command += ["--speed-limit", "1000", "--speed-time", "60", "-o", str(part), URL + name]
    done = subprocess.run(command, capture_output=True, text=True)
    if done.returncode != 0:
        return f"{name}: {done.stderr.strip() or f'curl ended with {done.returncode}'}"
    try:
        check(part)
    except ValueError as e:
        part.unlink()  # start this file again next time
        return f"{name}: {e}"
    part.rename(path)
    print(f"ok {name} ({path.stat().st_size / 1e6:.1f} MB)", flush=True)
    return None


def require_unchanged(files: list[str], folder: Path = FOLDER, checksums: Path = CHECKSUMS) -> None:
    """Raises ValueError unless these files are the ones whose checksums are committed."""
    expected = json.loads(checksums.read_text())["files"]
    changed = [name for name in files if sha256(folder / name) != expected.get(name)]
    if changed:
        raise ValueError(f"different from our first download: {', '.join(changed)}")


def verify(folder: Path, checksums: Path) -> int:
    damaged = []
    for name in names():
        try:
            check(folder / name)
        except ValueError as e:
            damaged.append(f"{name}: {e}")
    if damaged:
        print("FAILED, delete these files and run again:\n" + "\n".join(damaged), file=sys.stderr)
        return 1
    found = {name: sha256(folder / name) for name in names()}
    if not checksums.exists():
        checksums.write_text(json.dumps({"source": URL, "files": found}, indent=1) + "\n")
        print(f"complete; checksums written to {checksums}")
        return 0
    expected = json.loads(checksums.read_text())["files"]
    changed = [name for name in found if found[name] != expected.get(name)]
    print(f"FAILED, different from our first download: {changed}" if changed else "complete, checksums match")
    return 1 if changed else 0


def main() -> int:
    FOLDER.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(CONNECTIONS) as pool:
        errors = [error for error in pool.map(fetch, names()) if error]
    if errors:
        print("\n".join(errors), file=sys.stderr)
        print(f"{len(errors)} files are missing; run the script again", file=sys.stderr)
        return 1
    return verify(FOLDER, CHECKSUMS)


if __name__ == "__main__":
    sys.exit(main())
