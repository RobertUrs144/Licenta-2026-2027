# Platform: Raspberry Pi OS and Python

- **Status:** Accepted
- **Date:** 2026-12-30
- **Approved by user:** yes, 2026-12-30
- **Objectives affected:** O1-O6

## Question
Which OS release, Python version and package sources are pinned for all experiments? It must be fixed before the first measurement.

## Options
| Option | For | Against |
|---|---|---|
| Debian 13, system Python 3.13.5, venv with --system-site-packages | Installed; software and camera checks passed; Picamera2 from apt | docs/ and README still name Debian 12; apt and pip packages can shadow each other |
| Debian 12, system Python 3.11 | Matches the current docs | Reinstall; all checks must be repeated |
| Debian 13 with a separately installed Python or a container | Isolated from system Python | Picamera2/libcamera bindings are built for system Python; extra camera access setup |

## Decision
Debian 13, system Python 3.13.5 and a virtual environment that sees the apt packages.

## Rules
- All reported runs use Debian 13 and Python 3.13.5.
- Picamera2, libcamera and numpy come from apt; pip must not install another numpy.
- The venv is created with `--system-site-packages`.
- pip packages are pinned with `==` in `requirements.txt`.
- No package upgrade inside a series of compared runs. After an upgrade, `--verify-hardware` is repeated and the new versions are recorded.
- Every run file records the OS, kernel, Python and package versions.

## Evidence
- Software check, 2026-12-30, run by Claude Code on the Pi in a temporary environment: aiortc 1.18.1, onnxruntime 1.32.0, ncnn 1.0.20261020, OpenCV 4.10.0, Picamera2 0.3.39 (import).
- Camera check, 2026-12-30, run by the user: 100 frames captured.
- These are compatibility checks, not performance results. Performance: to be measured.

## Consequences
- `docs/proiect.md` (software stack) and `README.md` (prerequisites) need edits.
- Runs from before and after an upgrade are not directly comparable.

## Open questions
- YOLOv8 itself is confirmed on this platform only in M2.
