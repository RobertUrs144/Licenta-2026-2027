# STEP

## Doing
M1, first task: compatibility check on Debian 13 (software and camera parts passed); design questions next

## Done last
M0 files, agents and hook; hook tested with sample cases and live

## Next
Questions, design and ADRs for M1

## Blockers
- (resolved) OS release: Debian 13 with Python 3.13.5 is pinned; ADR and docs edits await approval
- Advisor's opinion on O6, O1 without UPS and sensor, and the O5 transport change

## Run on the Pi (my steps)
- [x] `sudo apt install -y nodejs` (v20.19.2)

- [x] M1 camera check: detection and Picamera2 capture passed

## Open questions
- Which software echo cancellation for INMP441 + MAX98357A, and at what CPU cost?
- O6 (pan-tilt): what is the metric and the target?
- Auto-tracking: how does detection behave while the camera moves (frame differencing breaks), and does the CPU budget allow it?
- Without a UPS, what remains testable of the graceful shutdown part of O1?
- Is LaTeX accepted by the faculty? Which template?
- Cloud VM: provider, region, cost?
- Convert README.md from UTF-16 to UTF-8?

## Decisions (2026-12-30)
Answers I gave in the setup session. They become binding ADRs only after I approve each ADR.

| Topic | Decision |
|---|---|
| Core claim | Voice transports (O3 + O5) protected first |
| Fall detection | Full protocol in evaluare.md; first cut if late: FP16/INT8 comparison |
| FPS below target at M2 | Prefer a smaller input size and report the accuracy cost; I decide |
| Latency rig | Scripted laptop client for the full matrix; phone confirms a subset |
| Relay and TURN | Cloud VM |
| Local fall scenarios | Performed only by me; the single-participant limit is stated in the thesis |
| Layout | README layout plus eval/ and thesis/ |
| Claude Code host | PC for development; the Pi only for runs |
| Stack | Python edge, React Native (Expo), LaTeX |
| Cloud | No BaaS: FastAPI, PostgreSQL, coturn; FCM only as push wake-up |
| O5 third transport | HTTP file transfer to my own server |
| Pan-tilt | In scope: manual control and auto-tracking, objective O6 |
| Pi OS | Debian 13, Python 3.13.5, pinned for all experiments |
| Camera mode | Sensor at 1640x1232 (full view), scaled down for the detector |
| Audio parts | INMP441 microphone + MAX98357A amplifier (I2S) |
| SHT4x sensor | Cancelled: not relevant to this project (O1 and Scenario D are affected) |
| UPS HAT | Not bought; the comparison moves to future work |
| Code license | AGPL-3.0 |
| ponytail | Skipped for now |

These replace the Firebase, UPS and pan-tilt parts of `plan-claude-code-thesis-en.txt`.

## Log
- 2026-12-29: setup plan created
- 2026-12-30: scope and setup decisions taken; M0 files created
- 2026-12-30: hook tested and wired in; one gap found (inline code after a heredoc) and fixed
- 2026-12-30: M1 started with only the camera connected; sensor cancelled; software compatibility check passed
- 2026-12-30: camera check passed. At 640x480 libcamera selects a cropped sensor mode (1280x960 of 3280x2464); the 1640x1232 mode has the full field of view
