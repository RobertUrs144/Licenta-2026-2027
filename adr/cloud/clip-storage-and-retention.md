# Clips, secrets and personal data

- **Status:** Accepted
- **Date:** 2027-01-01
- **Approved by user:** yes, 2027-01-01
- **Objectives affected:** O4

## Question
Where are clips and secrets stored, for how long, and who deletes them? Includes the former entry `security-secrets-and-data`.

## Options
| Option | For | Against |
|---|---|---|
| Files on the server, sent by the API | Same access rules; no extra service | Uses the disk of the server |
| Cloud object storage | Automatic expiry | Another service, key and access system |
| In PostgreSQL | One store | Clips end up in backups |

## Decision
Files on the server, reachable only through the API.

## Rules
- A clip leaves the home only after an escalation. The server refuses it before that and after "I'm OK".
- "I'm OK" after the upload deletes the clip from the server at once. (Approved by user, 2027-01-01)
- The server deletes clips 7 days after the upload; the event stays.
- Clips are never in backups, snapshots or git.
- Notifications carry no name, place, time or event content.
- Secrets are in files on the server that only root can read. The device key is in a file on the Pi outside the repository that only its user can read.
- The server keeps no access logs.
- On the device, clips are deleted by hand until the evaluation is finished, then automatically after 7 days.

## Evidence
Clip size and upload time: to be measured. The 7 days are a user decision (`STEP.md`).

## Consequences
- Losing the server loses at most the clips of the last 7 days.
- A deleted account remains in the database backups for up to 7 days.

## Open questions
- Legal basis and information for the monitored person and for visitors: to be clarified by a competent person.
