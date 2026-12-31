# Capture and inference pipeline

- **Status:** Accepted
- **Date:** 2026-12-30
- **Approved by user:** yes, 2026-12-30
- **Objectives affected:** O1, O2 (indirectly O3, O5 and O6 through CPU load)

## Question
How do frames flow from the camera to the decision, what happens when processing is slower than the camera, and where is FPS measured?

## Options
| Option | For | Against |
|---|---|---|
| One loop pulling the newest frame from Picamera2 | Least code; no backlog; Picamera2 already drops old frames | A frame can be about one camera period old; capture and processing share a thread |
| Own capture thread with a one-frame slot | Capture continues independently of the loop | Repeats what Picamera2 does; copies frames that are never used; more locking |
| Queue of several frames | Can process every frame if the detector keeps up | Delay grows when the detector is slower |
| Separate capture and inference processes | Isolation; separate Python interpreters | Shared memory and more failure cases; no measured need |

## Decision
One loop pulling the newest frame. Reconsider if M2 shows that the loop blocks audio.

## Rules
- The sensor runs at 1640x1232; startup fails if another mode is applied.
- Frames follow the `Frame` contract in `src/edge/vision/frames.py` (BGR, uint8, owned copy).
- Only the loop thread reads the camera; every camera request is released.
- Every read has a timeout. After a timeout the source is closed, never read again, and the program exits with code 3. A system service that restarts it is added later.
- Every other camera failure, including a hang while starting or closing, also exits with code 3. Exception: if a driver call freezes Python completely, the backup watchdog exits with code 1, so the service must restart on any error code. (Approved by user, 2026-12-30)
- FPS = frames that completed capture, detection and post-processing per 1 s window, by completion time. Empty windows count as 0.
- Capture rate and inference latency are reported separately and never called FPS.
- Skipped frames are counted and reported.
- No image is saved by default. Exceptions: the clip of a detected fall (`adr/shared/event-and-clip-formats.md`) and recordings the user starts for the local scenarios. (Approved by user, 2027-01-01)

## Evidence
- Newest-frame behaviour, BGR order and copying: read in the Picamera2 0.3.39 source.
- 640x480 without an explicit sensor mode selects a cropped mode: user check, `STEP.md` 2026-12-30.
- Target (`docs/evaluare.md`): FPS >= 15 in at least 95% of 1 s windows.
- Capture rate, frame age, CPU, power and FPS: to be measured.

## Consequences
- The detector needs only a `FrameSource`, so it can be tested without a camera.
- FPS cannot exceed the camera rate.
- Event clips need frames from before the fall; that buffer is designed later.
- Exit-and-restart would cut a voice call, so camera loss is revisited when voice shares the process.

## Open questions
- How do motion-gated windows count against the FPS criterion? (M2)
- Final frame size: 640x480 at 30 fps requested is provisional. (M2)
