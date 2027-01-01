# STATUS

Work units for Claude Code. The official calendar stays in `docs/plan-bilunar.md`; the interval mapping is approximate and to be adjusted.
Every milestone follows the 9 steps in `CLAUDE.md`: questions, ADRs, code, tests, review, commit. It is done when all its boxes are ticked and its raw files are committed.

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
- [x] `--verify-hardware` on the real camera: Result OK (run by me, 2026-12-31)
- [x] Code for the parts, tested only with simulated parts; every part is disabled in `config.toml`

## M2 Early detector benchmark (O2), interval 03
- [x] Benchmark design approved; detector code for both runtimes
- [x] Models converted to ONNX and NCNN; correctness check against the original model passed
- [x] Benchmark and analysis scripts with tests
- [x] Trial run, then the full series of 24 runs and the analysis; I run them on the Pi (`m2-a`, all 24 valid)
- [x] Decided: 15 FPS target kept, NCNN at 320x256 until M3; detector ADR accepted

## M3 Detection logic and evaluation on UR Fall (O2, O6), intervals 04-05
Prepare
- [x] ADRs: `dataset-ur-fall`, `local-fall-scenarios`, `metrics-and-thresholds` (O2), `event-and-clip-formats`
- [x] UR Fall: source and terms checked, downloaded outside git, checksums stored
Build
- [x] Fall rule (fallen / not fallen), with tests
- [x] Scripts: dataset download, boxes per image size, tuning with 5 folds, comparison of the sizes
- [ ] Motion gating or frame skipping, only if M2 shows that it is needed
- [x] Event clip saved on the device when a fall is detected (tested without the camera)
- [x] Recorder for the 50 local scenarios (`record_scenario.py`), tested without the camera
Measure
- [x] UR Fall: frame-level precision, recall and F1; event-level sensitivity and specificity
- [x] Fall limits frozen and committed before the local test
- [x] Accuracy at 320x256 compared with 416x320: 320x256 stays
- [ ] FP32 / FP16 / INT8: accuracy and FPS (first to cut)
- [ ] Thesis: start the chapter on detection

## M4 Self-hosted backend: API, database, login, event clips, interval 06
Prepare
- [ ] Cloud VM chosen: provider, region, cost
- [x] ADRs: `backend-and-database`, `authentication-and-access-rules`, `relay-and-turn-hosting`, `clip-storage-and-retention` (includes secrets and personal data)
Build
- [x] FastAPI and PostgreSQL: data model, migrations, tests
- [x] Login for caregivers and devices; access rules tested, including refused access
- [x] API for events, device status and event clips; clips deleted after the chosen period
- [x] Edge uploader: sends falls, clips and signs of life, keeps them locally and retries; disabled until M5
- [x] Signalling for calls, the same for all three transports
- [ ] coturn installed and tested
- [ ] HTTPS, firewall, database backup; no secrets in the repo
- [x] Install script and deployment guide written (`src/server/deploy/`), not tried on a real server
- [ ] On Azure: size and region, certificate, firewall, coturn from outside, backup and restore, real memory use

## M5 Client and incident resolution (O4, O6), intervals 06-07
Prepare
- [ ] ADR `push-alerts`; Expo development build runs in the Android emulator; web version opens on my iPhone
Build
- [x] When an event cannot be stored (disk full) it is still sent, from memory
- [x] After a restart the Pi settles open falls itself: without an "I'm OK" it escalates, and the saved clip is sent
- [ ] Before `[server]` is enabled: I empty `recordings/events/`, or the falls of my tests alert the caregivers
- [x] Incident state machine on the Pi: fall, voice question, wait, dismiss or escalate, with tests
- [x] Spoken question, LED and "I'm OK" button, tested with simulated parts
- [ ] I record the 8 messages in Romanian and English (`adr/edge/incident-check-in.md`, texts in `STEP.md`)
- [ ] Speech as an answer: test with phone recordings, then decide
- [ ] The app also runs in the browser; on the iPhone with normal alerts from the home screen (to be checked)
- [ ] App: login, device status, incident list, event clip playback
- [ ] Push alert when the app is closed, without personal data in the push
- [ ] Manual pan-tilt control from the app
The 50 trial runs need the parts, so they are in M5b.

## M5b Hands-on block: parts, fall recordings and early voice test (O1, O2, O3, O4, O6), before M6
Moved here from M1, M3 and M5, because all of it needs me at the Pi. M6 and M7 cannot be measured without the microphone and amplifier, so this block comes before them.
Parts
- [ ] Pin plan checked against the pinout and the modules (`hardware/pin-plan.md`, unverified)
- [ ] Button and LED connected, `try_part.py` passed, enabled (parts not here yet)
- [ ] Microphone INMP441 and amplifier MAX98357A connected, `speaker`, `mic` and `duplex` passed, enabled (parts not here yet)
- [ ] Pan-tilt with separate 5 V supply connected, limits set after the mechanical check, `pan` and `tilt` passed, enabled (parts not here yet)
- [ ] Crash check: does a servo or a sound stop when the program is killed?
Falls (mattress, another adult present; the fall limits stay frozen until then)
- [ ] Live try on the Pi: one fall on the mattress gives one event and one clip
- [ ] On the Pi: effect of writing a clip on the FPS
- [ ] Scripts: marking tool, final test, 24 h run
- [ ] Start of each fall and first frame on the ground marked, before any detection runs on the recordings
- [ ] 50 local scenarios performed by me (25 falls, 25 everyday actions): results and detection delay
- [ ] False alarms per day: 24 hours in total
Early voice delay test (feasibility check from the risk list in `proiect.md`, not a thesis result)
- [ ] Choose the software echo cancellation (ADR `audio-hardware-i2s-or-usb`)
- [ ] Minimal two-way Opus call between the Pi and a laptop with aiortc, on the local network
- [ ] Mouth-to-ear delay measured with the single-clock method; compared with the 200 ms target
- [ ] CPU cost of echo cancellation and Opus while the detector runs
- [ ] I decide whether the voice design stays or changes
Alarm and answer (targets from `proiect.md`: prompt within 2 s, 15 s to answer, alert in the app within 5 s)
- [ ] Android phone borrowed; alarm sound tested, also in silent mode
- [ ] 50 trial runs: prompt delay, escalation time, button reliability, missed escalations, Wilson intervals
- [ ] False alarms with and without the voice check
Pan-tilt tracking
- [ ] ADR `pan-tilt-control-and-tracking`, metric and target for O6
- [ ] pan-tilt auto-tracking; detection behaviour defined while the camera moves
- [ ] O6: tracking result, CPU cost, effect on detection

## M6 WebRTC push-to-talk (O3), intervals 07-08
- [ ] Two-way voice between the app and the Pi, one talker at a time, only for logged-in caregivers
- [ ] Echo cancellation with the final microphone, amplifier and speaker
- [ ] Reconnects after a network loss; works directly and through TURN
- [ ] Voice and detection run together; decide again what a camera failure does to an active call
- [ ] Time to first audio after the button press
- [ ] Mouth-to-ear delay in both directions under Typical Wi-Fi (target: below 200 ms)
- [ ] Optional: live view on request (software encoding), including its CPU cost

## M7 Transport comparison: WebRTC / WebSocket / HTTP file transfer, 4 profiles (O5), intervals 09-10
Core claim of the thesis: protected first.
Prepare
- [ ] ADRs: `transports-compared`, `network-profiles-tc-netem`, `single-clock-latency-method`, `statistics-wilson-and-medians`
- [ ] Two-channel audio recorder available; the measuring setup's own delay checked first
- [ ] Speech clips for PESQ and STOI: source and license checked
Build
- [ ] WebSocket and HTTP file transfer transports, same codec and bitrate as WebRTC or differences documented
- [ ] Scripted laptop client; network impairment applied in both directions and verified
Measure
- [ ] Trial of the full matrix, then 3 transports x 4 profiles x at least 30 repetitions, both directions
- [ ] Delay (median, p95, p99), time to first audio, jitter, loss or stalls, PESQ, STOI
- [ ] Phone: confirmation subset
- [ ] Log background RTT to the VM in every run
- [ ] Analysis script and plots from the raw files

## M8 Resilience and power: 60-minute run, power cuts without UPS (O1), intervals 10-11
Prepare
- [ ] ADRs: `scenarios-a-b-c-d`, `power-and-power-measurement`, `filesystem-resilience`
- [ ] O1 criteria without UPS and cooler decided
- [ ] USB-C power meter available
- [ ] Program starts on boot and restarts after any error code; the service needs a writable working directory (lgpio) and must switch the LED off after a crash
Measure
- [ ] Power budget table: idle and peak current
- [ ] Scenario B: 60 minutes with camera, detection and voice; temperature, clock, throttling, power, FPS per 1 s window. This is the O2 acceptance run
- [ ] Scenario C: 30-50 power cuts during writes; boot success, filesystem errors, program restart
- [ ] Same SD card throughout Scenario C; logs on tmpfs during measurements

## M9 Evaluation consolidation: statistics, tables, plots, intervals 12-13
- [ ] Every objective O1-O6 compared with its target: met, not met or partly met
- [ ] All tables and plots regenerated from `results/raw/` by the committed scripts
- [ ] Every number traced to its raw files; missing or invalid runs repeated or reported
- [ ] Limitations written down: one participant, no cooler, no UPS, no thermometer
- [ ] Comparison with the papers in `literatura.md`, using verified figures only

## M10 Thesis text, final bibliography, defence, intervals 13-16 (writing starts from M3)
- [ ] Faculty requirements checked: template, LaTeX, length, language, deadlines, originality check, rules on AI use
- [ ] Chapters: introduction, literature, design, implementation, evaluation, conclusions
- [ ] Every source verified; every number checked by thesis-reviewer
- [ ] Corrections to the draft
- [ ] README and docs match the final system; the installation steps work on a clean Pi
- [ ] Presentation, demo and a recorded backup of the demo
- [ ] Final hand-in

If time runs short, cut the FP16/INT8 comparison first.

## Docs edits awaiting approval (nothing in docs/ has been changed)
- [ ] proiect.md: Firebase to self-hosted backend; UPS out of the hardware list and O1; pan-tilt no longer optional; add O6; OS release after the M1 check; SHT4x sensor removed (context, O1, hardware list, scope); audio is INMP441 + MAX98357A instead of the USB speakerphone; no Active Cooler (hardware list, O1, power budget); one button, no push-to-talk button
- [ ] evaluare.md: third transport to HTTP file transfer; Scenario C and O1 criteria without UPS; battery runtime; add a metric for O6; remove Sensor Reliability and Scenario D, and the sensor tasks in O2 and Scenario B
- [ ] literatura.md: contribution 4 (UPS comparison); transport names in contribution 3 and Paper 10; UPS wording in Paper 09; Paper 08 (microclimate sensors) no longer supports a component
- [ ] evaluare.md: O1 pass criterion and Scenario B without active cooling; ambient temperature without a thermometer
- [ ] proiect.md, Video Path: clips are sent only after an escalation, not when a fall is detected; "I'm OK" is one button; no buzzer and no alarm sound, only the voice (O4, hardware list, scope)
- [ ] evaluare.md, Alert Verification: answer by button or voice, 15 s from the end of the question, one recorder for the time until the phone alerts
- [ ] literatura.md, contribution 2: dismissal by voice only if the speech test passes
- [ ] README.md: SHT4x and Active Cooler mentions; OS release after the M1 check

## Planning
- [ ] ADRs for decisions already taken: `scope-objectives`, `repo-layout`, `code-license`
- [ ] Fill in `docs/plan-bilunar.md` (dates, tasks, evidence); it is empty, and its intervals do not match the ones used here

## Maintenance
- [ ] Verify Paper 10 (Sacchetto): the latency figures are unverified
- [ ] Fill in Paper 02 (authors, DOI, datasets) from the MDPI page
- [x] protect-paths.mjs: `sed -e` patterns are no longer mistaken for file paths
- [ ] README.md is UTF-16, so git shows its changes as binary: convert to UTF-8?

## Optional / Future
- Comparison with a UPS HAT, extended results, ponytail
