# Backend and database

- **Status:** Accepted
- **Date:** 2027-01-01
- **Approved by user:** yes, 2027-01-01
- **Objectives affected:** O4 (O3 and O5 through the shared server)

## Question
How is the self-hosted backend structured, and what is its data model?

## Options
| Option | For | Against |
|---|---|---|
| One FastAPI process, plain SQL | Least code; one thing to operate | One crash stops everything until the restart |
| FastAPI with SQLAlchemy and Alembic | Generated migrations | Two more libraries for six tables |
| Separate API and relay services | Isolated relay | More to operate; no measured need |
| Docker Compose | Same setup everywhere | More memory and upkeep on a small server |

## Decision
One FastAPI process with plain SQL on PostgreSQL, run by systemd behind Caddy. Hosted on one server from Azure for Students in a European region.

## Rules
- One worker: sockets, calls and rate limits live in its memory. Blocking work never runs in the event loop.
- Migrations are numbered SQL files, applied once and never edited after deployment.
- The edge creates the incident id and always sends the whole incident. The server fills in empty times and never changes one, so repeated or reordered messages are harmless.
- States: detected, then dismissed or escalated; escalated, handled, closed. Any linked caregiver handles or closes; the first one wins.
- If the device reports a fall and then no outcome for 60 s, the server escalates it. The job runs every 30 s, so this takes 60 to 90 s.
- A device reads the state of an incident by sending the same report again.
- "I'm OK" after the escalation is shown but does not close the incident.
- Only an escalation notifies caregivers. A dismissed fall is listed without a notification.
- A device is offline after 5 minutes without contact; its caregivers are notified once.
- The application listens on localhost and PostgreSQL on a local socket.
- Nightly backup, 7 copies; the restore is tested before use. No updates during a measurement series.

## Evidence
Time limits are chosen or user decisions, not measured. Memory, delay and limits of the server: to be measured.

## Consequences
- A server outage stops alerts; the edge keeps its falls and sends them later.
- `docs/proiect.md` needs edits (Firebase).

## Open questions
- Which server size and region does Azure for Students offer, and is its memory enough?
