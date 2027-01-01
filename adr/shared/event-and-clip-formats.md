# Events and clips

- **Status:** Accepted
- **Date:** 2027-01-01
- **Approved by user:** yes, 2027-01-01
- **Objectives affected:** O2, O4

## Question
What does a fall event contain, and how is its clip made?

## Options
| Option | For | Against |
|---|---|---|
| Raw frames in memory, encoded after a fall | No constant computing cost; simple | About 276 MB of memory |
| JPEG frames in memory | Less memory | Constant computing cost; quality loss |
| Continuous H.264 | Least memory | Constant software encoding beside the detector |

## Decision
Raw frames in memory at 10 per second, then an H.264 MP4 through PyAV.

## Rules
- The event file `<id>.json` is written first and never edited: `schema`, `id` (random), `type` = "fall", `fall_at` and `detected_at` in UTC.
- Two more files per fall, replaced atomically: `<id>.outcome.json` (`escalated_at`, `ok_at`, and for the trials `answer` and `times`, which are not sent; written by `checkin.py`) and `<id>.sent.json` (what the server has confirmed; written by the uploader). (Approved by user, 2027-01-01)
- The clip is `<id>.mp4` in the same folder, written under a temporary name and then renamed: if it exists, it is complete.
- The clip covers 10 s before to 10 s after the drop.
- A fall that cannot be stored is still reported, from memory.
- Frames reach the disk only after an alarm. A clip that fails never stops detection and never delays the alarm.

## Evidence
- Buffer: 30 s x 10 frames x 640 x 480 x 3 bytes = 276 MB (calculated). The clip needs 20 s; the rest covers alarms that come up to 20 s after the drop. A later alarm gets a shorter clip. (Approved by user, 2027-01-01)
- Clip size, encoding time and effect on FPS: to be measured.

## Consequences
Upload, device identity and deletion are in `adr/cloud/`. Until the evaluation is finished, clips stay on the device and are deleted by hand.

## Open questions
None. The clip is uploaded only at escalation (`adr/cloud/clip-storage-and-retention.md`).
