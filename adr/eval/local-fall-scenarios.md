# Local scenarios and false-alarm run

- **Status:** Accepted
- **Date:** 2027-01-01
- **Approved by user:** yes, 2027-01-01
- **Objectives affected:** O2

## Question
How are the 50 scenarios and the 24 h run performed, stored and annotated?

## Options
| Option | For | Against |
|---|---|---|
| Record frames, evaluate offline | Same input for every setting; repeatable | Needs disk space; stores images |
| Evaluate live | Nothing stored | Every setting needs new falls |

## Decision
Record frames. 25 falls and 25 everyday actions:

| Falls | Count | Everyday actions | Count |
|---|---|---|---|
| Forward | 6 | Sitting down quickly on a chair | 5 |
| Backward | 6 | Sitting down quickly on a sofa | 3 |
| Sideways (left 4, right 3) | 7 | Bending to pick something up | 5 |
| From a chair | 6 | Lying down slowly on a sofa or bed | 4 |
| | | Lying down slowly on the floor | 3 |
| | | Kneeling or crouching | 3 |
| | | Walking, leaving and coming back | 2 |

## Rules
- Performed only by the user, on a thick mattress that also protects the head, with another adult present; at most about 10 falls per session; stop at pain or dizziness.
- About half of each fall type across the view and half along the camera axis. After a fall, stay down until the 20 s recording ends.
- Start of the fall and first frame on the ground are noted before any detection runs on the recordings.
- The recordings are evaluated only after the limits are committed, and never change them.
- All takes are kept and listed, with the reason for a repeat.
- Images stay in `recordings/` with a backup on the PC and are deleted after the defence.
- The 24 h run is split into sessions. It keeps only alarm times, alarm clips and counts per minute. Everyone who may be filmed agrees beforehand.

## Evidence
All results: to be measured.

## Consequences
One participant, staged falls, a mattress and one room: limits stated in the thesis.

## Open questions
None.
