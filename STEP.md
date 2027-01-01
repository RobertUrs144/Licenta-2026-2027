# STEP

## Doing
M5, Pi half: check-in written; next the phone app. Of M4 only the installation on Azure is left

## Done last
Fall rule tuned on UR Fall, limits frozen, 320x256 confirmed

## Next
M4: questions and ADRs for the server. The parts, the fall recordings and the early voice test are grouped in M5b, before M6

## Before the app is started
- [x] GitHub repositories received (2027-01-01), for the look only. No code is copied:
  - React Bits (MIT + Commons Clause: its components must not be redistributed) and GSAP (own "no charge" license): do not fit AGPL-3.0, browser only
  - Lenis (MIT): allowed, but browser only
  - Similar effects are built with Reanimated, for the phone and the browser

## Blockers
None

## Run on the Pi (my steps)
- [x] `sudo apt install -y nodejs` (v20.19.2)

- [x] M1 camera check: detection and Picamera2 capture passed
- [x] `venv/bin/python src/edge/main.py --verify-hardware; echo "exit=$?"` (passed 2026-12-31, field of view included)
- [x] `timeout -s TERM 30 venv/bin/python src/edge/main.py; echo "exit=$?"` (124 expected, with "camera closed" in the log)
- [x] M2: trial, series `m2-a` (24 of 24 runs valid) and analysis

### M5b, local scenarios
- [x] UR Fall: download, boxes, tuning and comparison
- [ ] Live try: `venv/bin/python src/edge/main.py`, stop with Ctrl-C; events and clips are in `recordings/events/`
- [ ] `venv/bin/python eval/scripts/record_scenario.py --list`, then one number at a time. Another adult present
- [ ] Copy `recordings/m3-local/` to the PC as a backup

### M5: messages that I record
One file per message, quiet room, phone 20-30 cm away, slow and clear, at most 6 s. Not in git; backup on the PC.

| File | Romanian (`recordings/prompts/ro/`) | English (`recordings/prompts/en/`) |
|---|---|---|
| `question.wav` | Sunteți bine? Dacă da, apăsați butonul. | Are you okay? If so, press the button. |
| `question_voice.wav` | Sunteți bine? Apăsați butonul sau spuneți: sunt bine. | Are you okay? Press the button or say: I'm fine. |
| `cancelled.wav` | Bine. Am oprit alarma. | All right. The alarm is cancelled. |
| `told.wav` | Am trimis alerta îngrijitorilor. | I have sent the alert to your caregivers. |
| `reminder.wav` | Alerta este trimisă. Dacă sunteți bine, apăsați butonul. | The alert has been sent. If you are okay, press the button. |
| `not_reached.wav` | Nu pot anunța îngrijitorii acum. Încerc în continuare. | I cannot reach your caregivers now. I will keep trying. |
| `handled.wav` | Un îngrijitor a văzut alerta și se ocupă. | A caregiver has seen the alert and is taking care of it. |
| `told_ok.wav` | Le spun îngrijitorilor că sunteți bine. | I will tell your caregivers that you are okay. |

Convert each one: `ffmpeg -i question.m4a -af "loudnorm=I=-16:TP=-1.5,adelay=300" -ar 48000 -ac 1 -c:a pcm_s16le question.wav`
- [ ] Recorded and converted; then `venv/bin/python src/edge/try_part.py checkin` shows no missing message

### M5b, when the parts arrive (one part at a time, power off while wiring)
- [ ] Pin plan checked with Claude first
- [ ] `sudo raspi-config nonint do_i2c 0` and `echo "dtoverlay=googlevoicehat-soundcard" | sudo tee -a /boot/firmware/config.txt`, then reboot
- [ ] `arecord -l; aplay -l; i2cdetect -y 1`, then set the audio device in `config.toml`
- [ ] `venv/bin/python src/edge/try_part.py button` (then `led`, `speaker`, `mic`, `duplex`, `pan`, `tilt`, `checkin`)
- [ ] After each passed test: `enabled = true` in `config.toml`, take the part out of `test_shipped_config_has_the_part_disabled`, then `--verify-hardware`

## Open questions
- Without a cooler: can O1 still require no throttling? In `m2-a` every 60 s run was slowed down by heat (up to 90.8 C). Reconsider a cooler?
- No room thermometer: evaluare.md requires ambient conditions for every run
- Which software echo cancellation for INMP441 + MAX98357A, and at what CPU cost?
- O6 (pan-tilt): what is the metric and the target?
- Auto-tracking: how does detection behave while the camera moves (frame differencing breaks), and does the CPU budget allow it?
- Without a UPS, what remains testable of the graceful shutdown part of O1?
- Is LaTeX accepted by the faculty? Which template?
- Azure for Students ($100 credit): which small server, and which European region? Create it only when the memory need is known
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
| Camera loss | Exit with an error; a service restarts the program later. Revisit when voice shares the process |
| Updates | No package upgrades within a series of compared runs |
| Cooling | None: no heatsink, fan or Active Cooler. O1 (no throttling) and the hardware list are affected |
| Throttled runs | Valid and clearly marked; only undervoltage makes a run invalid |
| Power supply | Official 27 W |
| M2 input shape | Rectangular (4:3 plus padding), matching the 640x480 frames |
| M2 scene | Photo of a person, full screen on a laptop or tablet (no sleep, fixed brightness), constant lighting |
| M2 benchmark | Pretrained YOLOv8n detector, FP32, ONNX Runtime and NCNN, inputs 640/480/416/320, 3 runs of 60 s each; FP16/INT8 in M3 |
| Detector after M2 | NCNN, FP32, 320x256 until M3; then compared with 416x320 on accuracy |
| Fall rule (M3) | Box shape and movement from the M2 detector. A quick drop followed by staying down counts; slow lying down does not (a slow collapse can be missed: stated limit) |
| Classes | Fallen or not fallen, as in UR Fall; sitting is tested as a non-fall activity |
| Choosing the limits | UR Fall with 5-fold cross-validation by video, then frozen; my 50 scenarios are the untouched final test |
| My 50 scenarios | Recorded as frames on the Pi with a backup on the PC, never in git, tested offline with every setting, deleted after the defence |
| False alarms | 24 hours in total of normal daily life; only alarm times and alarm clips are kept, locally |
| Event clip | 10 s before and 10 s after the fall; earlier frames only in memory |
| O6 in M3 | Postponed until the servos arrive |
| Advisor | I handle all contact with the advisor myself; it blocks nothing here |
| Hosting (M4) | Azure for Students, European region; nothing is rented until the code works locally |
| Users | Several caregivers and devices; each caregiver sees only linked devices |
| Accounts | Open sign-up, which shows nothing until linked with a one-time pairing code from the owner of the device |
| Clip upload | Only when a fall is escalated; after "I'm OK" the clip never leaves the device |
| Clip storage | Deleted from the server after 7 days; the event without video stays |
| Alerts | All linked caregivers at once; the others see who is handling it |
| Device offline | Shown in the app, notification after 5 minutes without contact; falls are stored on the device and sent later |
| "I'm OK" after the upload | The server deletes the clip at once; the incident stays visible |
| Power cut after a fall | The server alerts after 60 s; after the restart the Pi escalates and sends the clip, unless "I'm OK" was pressed (M5) |
| Old test falls | I empty `recordings/events/` before the server is enabled; no automatic age limit |
| Web app | The same app in the browser, built from the same code: login, devices, falls, videos. Alerts with the app closed and the voice measurements stay on the phone |
| Spoken messages | Romanian and English, one setting; I record them myself |
| Answer of the person | Button or voice. Only clear phrases ("sunt bine", "I'm fine") dismiss a fall; "ajutor"/"help" alerts at once; anything unclear counts as no answer |
| Microphone in the check-in | Listens only during the 15 s after the question; the sound never leaves the device |
| Sound after a fall | No buzzer, only the voice |
| After the alert | The device says that the caregivers were told, and when one takes over; the button still works, tells them and deletes the video |
| Message after the alert | "I have sent the alert to your caregivers", because nobody knows yet whether a phone rang; one reminder after 1 minute if nobody has taken over |
| Devices for the app | Android app (developed in the Android Studio emulator with Google Play, not BlueStacks) and the web version on the home screen of my iPhone. No paid Apple programme. The loud alarm exists only in the Android app |
| Real phone for the tests | I borrow an Android phone for a few days: 50 alarm trials (M5b) and the phone subset of M7 |
| Look of the app | Calm animations of our own (Reanimated) in the style of React Bits, GSAP and Lenis; in an alert only what is needed |
| Phone alert | Like an alarm: loud, repeated, own channel. Offline notices stay quiet |
| TURN relay | Only for devices and for caregivers linked to a device |
| False alarms in the history | Listed as dismissed by the person, without a notification or video |
| Model conversion | On the Pi, in an environment separate from the edge venv |
| Audio parts | INMP441 microphone + MAX98357A amplifier (I2S) |
| Part failure at startup | Continue without the part, log it, red LED. The camera still exits with code 3 |
| Talking at home | Hands-free; no push-to-talk button on the device |
| Status LED | Green working, red fault, blinking red fall alarm, off not running |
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
- 2026-12-30: M1 capture design approved; code and tests written with a simulated camera; pin plan saved as unverified
- 2026-12-30: M2 benchmark design approved; decided to work without a cooler
- 2026-12-30: 30 s camera run passed. Models converted; during conversion the Pi reported its soft temperature limit (get_throttled 0x80000)
- 2026-12-30: M2 benchmark, analysis scripts and tests written and reviewed; scene changed from a printed photo to a photo on a screen
- 2026-12-31: AGPL-3.0 license added; PC setup done, M0 complete
- 2026-12-31: detailed steps for M3 to M10 and an early voice delay test (M1b) added to STATUS.md
- 2026-12-31: local parts design approved (`adr/edge/local-parts.md`); code written before the parts arrive, all parts disabled
- 2026-12-31: camera check passed; benchmark trial ran without errors (nothing stored). Claude Code was open, so its figures are not used
- 2027-01-01: M2 series `m2-a` complete and analysed; NCNN at 320x256 approved as the working choice
- 2027-01-01: M3 started; eight questions answered. UR Fall page checked: CC BY-NC-SA 4.0, about 4.5 GB of front-camera colour images, labels for the front camera only
- 2027-01-01: informal check on three UR Fall sequences: the detector often misses people lying down. M3 design approved with the rule "not seen upright again for 2 s after a quick drop"
- 2027-01-01: event clips and the scenario recorder written and reviewed; clip buffer of 276 MB approved
- 2027-01-01: UR Fall tuned and compared; 320x256 and the fall limits frozen before the local test
- 2027-01-01: everything that needs me at the Pi (parts, live try, 50 scenarios, 24 h run, early voice test, 50 alarm trials, tracking) moved to a new milestone M5b, before M6
- 2027-01-01: M4 started; eight questions answered
- 2027-01-01: M4 design and four cloud ADRs approved; PostgreSQL 17 installed on the Pi for the server tests, service disabled
- 2027-01-01: M4 server written, tested and reviewed for security; not deployed
- 2027-01-01: edge uploader and deployment files written; rough local check: server and database about 115 MB together with 20 busy clients (not a thesis measurement)
- 2027-01-01: M5 started with the questions
- 2027-01-01: eight M5 questions answered; a web version of the app is new in the scope
- 2027-01-01: check-in design approved and built with simulated parts; buzzer removed from the project
