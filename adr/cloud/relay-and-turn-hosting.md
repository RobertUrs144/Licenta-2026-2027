# Signalling, relay and TURN hosting

- **Status:** Accepted
- **Date:** 2027-01-01
- **Approved by user:** yes, 2027-01-01
- **Objectives affected:** O3, O5

## Question
Where do signalling, the WebSocket relay and TURN run, so that the three voice transports stay comparable?

## Options
| Option | For | Against |
|---|---|---|
| All on one server | Same network path; one cost | Services share processor time |
| Separate server for media | Isolation | Cost; paths may differ |
| Managed TURN service | Less to operate | Different path; another provider |

## Decision
One server. Signalling and, in M7, the relay and the file transfer run inside the FastAPI process; coturn runs beside it.

## Rules
- All three transports use the same signalling and the same call setup.
- The relay forwards messages unchanged: no database access, logging or compression per message.
- TURN credentials are temporary and given only to devices and to caregivers who are linked to a device. (Approved by user, 2027-01-01)
- coturn refuses private, loopback and link-local addresses, including 169.254.169.254.
- One call per device; the link is checked at every call.
- Every M7 run records: direct or TURN, server location, round trip time, and how far the server was slowed down (CPU steal, burst credit).

## Evidence
Delay added by Caddy, the relay and coturn: to be measured in M7.

## Consequences
If other work disturbs the relay, it gets its own process of the same application.

## Open questions
- Do two clients reach each other through the same coturn? (M6)
- Is WebRTC measured directly, through TURN, or both? (M7)
