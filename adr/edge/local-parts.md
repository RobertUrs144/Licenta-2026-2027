# Local parts: button, buzzer, LED, audio devices and servos

- **Status:** Accepted
- **Date:** 2026-12-31
- **Approved by user:** yes, 2026-12-31
- **Objectives affected:** O1, O4, O6 (indirectly O3)

## Question
How does the edge program drive the local parts, and what happens when one fails? The code is written before the parts arrive.

## Options
| Option | For | Against |
|---|---|---|
| GPIO: gpiozero with lgpio | Installed; debouncing, blinking and a mock for tests included | Leaves pins floating after close |
| GPIO: lgpio directly | One layer less | Debouncing, blinking and fakes written by hand |
| Servos: smbus2 to the PCA9685 | Installed; limits and release in our code; needs only I2C enabled | We maintain a small register driver |
| Servos: kernel overlay i2c-pwm-pca9685a | No register code | Sysfs access rights to set up; another boot setting |
| Audio: arecord/aplay processes | Installed; easy to time out and stop | Not suitable for streaming |
| Audio: Python streaming library | Could also serve the calls | New package; the choice belongs to M1b |

## Decision
gpiozero with lgpio, smbus2, and arecord/aplay for tests and fixed prompts only.

## Rules
- Every part is disabled in `config.toml` until its test (`try_part.py`) passes on the Pi.
- An enabled part that fails at startup is logged and shown on the LED; the program continues. A camera failure still exits with code 3.
- LED: steady green = working, steady red = a part failed, blinking red = fall alarm, off = not running.
- The device has no push-to-talk button; the person at home talks hands-free.
- Servo pulses are clamped to the configured limits, which must lie inside fixed limits in the code.
- Opening the servo driver moves nothing. Servos are released after every move and on exit.
- The buzzer only sounds in finite patterns.
- Every audio call has a time limit. Test recordings are never written to disk.
- Servo moves never run in the frame loop.

## Evidence
- gpiozero leaves a closed pin as an input without pull: read in the installed source (2.0.1).
- PCA9685 registers and prescale formula: NXP datasheet PCA9685 rev. 4 (2015-04-16), compared with the Linux driver `pwm-pca9685.c`.
- Amplifier on/off is GPIO16 with the `googlevoicehat-soundcard` overlay: read from the installed overlay.
- Pulse limits, settle time and time limits: chosen, not measured.
- INMP441 channel selection: datasheet not available yet; the microphone test shows both channels.
- Microphone and amplifier at the same time, pin state after a crash, CPU and power: to be checked or measured on the Pi.

## Consequences
- The buzzer needs an external pull-down resistor.
- Software cannot detect missing wiring of the button, buzzer, LED, speaker or servos.
- `docs/proiect.md` needs edits: one button instead of several.
- Boot settings change (I2C, sound overlay); record them before any later measurement.

## Open questions
- Echo cancellation and streaming audio library (M1b).
- Manual control and auto-tracking (M3, M5).
- Does the `googlevoicehat-soundcard` overlay work with these modules on this Pi?
- Does the tilt axis hold its position when released?
- Hands-free talk with one talker at a time: how does the turn pass back to the person at home? (M6)
