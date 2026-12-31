# STATUS

Work units for Claude Code. The official calendar stays in `docs/plan-bilunar.md`; the interval mapping is approximate and to be adjusted.

## M0 Claude Code and repo setup
- [x] CLAUDE.md, STATUS.md, STEP.md, .gitignore
- [x] Folder layout decided: README layout plus `eval/` and `thesis/`
- [x] adr/ (4 folders, INDEX, TEMPLATE)
- [x] .claude/agents (9)
- [x] Node.js installed on the Pi (v20.19.2)
- [x] Hook tested with sample cases (133 cases, 0 failed)
- [x] Hook wired in .claude/settings.json
- [x] Claude Code loads all 9 agents (the `/agents` command no longer exists)
- [x] Live test of the hook (code-reviewer, eval-analyst, main session)
- [x] ~/.claude/CLAUDE.md on the Pi
- [x] ~/.claude/CLAUDE.md on the PC; Node.js on the PC (done by me)
- [x] grill-me used for the thesis scope
- [x] ponytail: skipped for now, reconsider at M1
- [x] LICENSE file with the AGPL-3.0 text
- [x] M0 commit (approved 2026-12-30)

## M1 Edge: capture and infrastructure (O1), intervals 02-03
- [x] Debian 13 / Python 3.13 software check: aiortc 1.18.1 (local Opus loopback), onnxruntime 1.32.0, ncnn 1.0.20261020 (minimal models), OpenCV 4.10.0, picamera2 0.3.39 (import)
- [x] Debian 13 camera check: IMX219 detected, 100 frames captured through Picamera2 (run by me)
- [x] requirements.txt with exact versions, project venv
- [x] ADRs accepted: platform, capture pipeline
- [x] Capture code and `--verify-hardware`, tested without a camera (101 tests)
- [x] Capture run on the real camera: 30 s, no skipped frames, clean stop
- [ ] `--verify-hardware`: field-of-view check fixed for libcamera 0.8, waiting for my rerun
- [ ] Pin plan checked against the pinout and the modules (`hardware/pin-plan.md`, unverified)
- [ ] Buttons, buzzer, LED (not connected yet)
- [ ] Microphone INMP441 and amplifier MAX98357A (not connected yet)
- [ ] Pan-tilt: servo driver, movement limits, separate 5 V supply (PCA9685 not connected yet)
## M2 Early detector benchmark (O2), interval 03
- [x] Benchmark design approved; detector code for both runtimes
- [x] Models converted to ONNX and NCNN; correctness check against the original model passed
- [x] Benchmark and analysis scripts with tests
- [ ] Measure FPS on the Pi; I decide on the 15 FPS target afterwards
## M3 Detection logic and evaluation on UR Fall (O2), intervals 04-05
- [ ] Event-level metrics, 50 local scenarios, FP32/FP16/INT8
- [ ] Pan-tilt auto-tracking (O6), including its CPU cost and its effect on detection
## M4 Self-hosted backend: API, database, login, event clips, interval 06
## M5 Client and incident resolution (O4), intervals 06-07
- [ ] Voice check-in, "I'm OK" button, escalation, push alerts
- [ ] Manual pan-tilt control from the app (O6)
## M6 WebRTC push-to-talk (O3), intervals 07-08
## M7 Transport comparison: WebRTC / WebSocket / HTTP file transfer, 4 profiles (O5), intervals 09-10
- [ ] Laptop client: full matrix; phone: confirmation subset
- [ ] Log background RTT to the VM in every run
## M8 Resilience and power: 60-minute run, power cuts without UPS (O1), intervals 10-11
- [ ] Same SD card throughout Scenario C; logs on tmpfs during measurements
## M9 Evaluation consolidation: statistics, tables, plots, intervals 12-13
## M10 Thesis text, final bibliography, defence, intervals 13-16 (writing starts from M3)

If time runs short, cut the FP16/INT8 comparison first.

## Docs edits awaiting approval (nothing in docs/ has been changed)
- [ ] proiect.md: Firebase to self-hosted backend; UPS out of the hardware list and O1; pan-tilt no longer optional; add O6; OS release after the M1 check; SHT4x sensor removed (context, O1, hardware list, scope); audio is INMP441 + MAX98357A instead of the USB speakerphone; no Active Cooler (hardware list, O1, power budget)
- [ ] evaluare.md: third transport to HTTP file transfer; Scenario C and O1 criteria without UPS; battery runtime; add a metric for O6; remove Sensor Reliability and Scenario D, and the sensor tasks in O2 and Scenario B
- [ ] literatura.md: contribution 4 (UPS comparison); transport names in contribution 3 and Paper 10; UPS wording in Paper 09; Paper 08 (microclimate sensors) no longer supports a component
- [ ] evaluare.md: O1 pass criterion and Scenario B without active cooling; ambient temperature without a thermometer
- [ ] README.md: SHT4x and Active Cooler mentions; OS release after the M1 check
- [ ] Ask the advisor about O6, O1 without UPS, sensor and active cooling, and the O5 transport change before editing

## Maintenance
- [ ] Verify Paper 10 (Sacchetto): the latency figures are unverified
- [ ] Fill in Paper 02 (authors, DOI, datasets) from the MDPI page
- [x] protect-paths.mjs: `sed -e` patterns are no longer mistaken for file paths
- [ ] README.md is UTF-16, so git shows its changes as binary: convert to UTF-8?

## Optional / Future
- Comparison with a UPS HAT, extended results, ponytail
