# Fall rule and metrics for O2

- **Status:** Accepted
- **Date:** 2027-01-01
- **Approved by user:** yes, 2027-01-01
- **Objectives affected:** O2 (O4 through the alarm delay)

## Question
Which rule decides that someone has fallen, how is it tuned, and how is it judged?

## Options
| Option | For | Against |
|---|---|---|
| Rule on the box shape and movement | No training; explainable; little computing expected | Weak for falls along the camera axis |
| Trained classifier on box features | May fit better | Only 30 falls; easy to overfit |
| Pose model or our own model | May see lying people better | New model; speed must be measured again |

## Decision
The box rule. A quick drop of the top of the box starts a candidate. It becomes a fall if the person is not seen upright again for 2 s.

## Rules
- The rule uses timestamps, not frame counts, and the same code runs live and offline.
- Upright means box height / width above `down_ratio`. The drop is measured in heights of the person within `drop_s`.
- After a drop, a person who is not detected counts as down (`lost_counts`). The variant that needs at least one box of the lying person is tuned as an alternative.
- The time down and the time seen upright are added up separately, so one wrong or missed frame does not cancel a fall. Being seen upright for 1 s does. One alarm per fall; a new one only after the person was upright again.
- One person is followed. After a gap, a box counts as the same person only within a distance that grows with the length of the gap.
- Tuned on UR Fall: `down_ratio`, `drop_fraction`, `drop_s`, `conf`, `lost_counts`. Chosen: 2 s staying down, 1 s upright, 2 s until a lost person is forgotten.
- 5 folds by video. Selection: highest sensitivity + specificity, then higher sensitivity, then the stricter setting. The final limits use all 70 sequences.
- Input size: 320x256 stays unless 416x320 gets at least 2 more of the 70 sequences right (chosen margin), counted on the cross-validated results (approved by user, 2027-01-01). Decided before the local test.
- Sensitivity and specificity with Wilson 95% intervals; false alarms per day with a Poisson interval; frame metrics without an interval.
- If too many falls are missed on UR Fall, the user decides on the next option before recording. First candidate: a second detection on the image turned by 90 degrees, only after a drop.

## Evidence
- Informal check on three sequences (fall-02, fall-05, adl-31), not a thesis result: standing people were detected in nearly all frames, lying people often not, and in adl-31 never at 320 and 416. These sequences are therefore not fully unseen.
- Targets (`docs/proiect.md`): fall sensitivity >= 90%; FPS >= 15 in at least 95% of 1 s windows.
- Accuracy, delay and false alarms: to be measured.

## Consequences
- Slow collapses, falls towards the camera, hidden falls and a second person's fall can be missed.
- Someone who drops quickly out of view can cause a false alarm.
- If the detector loses the person before or during the drop, no candidate starts and the fall is missed.
- A helper standing right next to an undetected fallen person can cancel the fall before the alarm.
- The alarm comes at least 2 s after the person is down.

## Open questions
- Metrics for O3-O6 are added with their milestones.
