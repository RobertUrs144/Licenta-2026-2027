# Incident check-in after a fall

- **Status:** Accepted
- **Date:** 2027-01-01
- **Approved by user:** yes, 2027-01-01
- **Objectives affected:** O4 (O2 through CPU load)

## Question
How does the device ask the person, decide between "I'm OK" and an alert, and stay reliable when a part, the disk or the network fails?

## Options
| Option | For | Against |
|---|---|---|
| One check-in thread with a queue | Frame loop never waits; one writer of outcomes; testable with a fake clock | One more thread |
| Steps inside the frame loop | No thread | Any slow call stops detection |
| Separate check-in process | Isolated from detector crashes | Needs communication and a second service |
| Takeover: repeat the incident report | No server change | Up to 5 s late; one request every 5 s |
| Takeover: device WebSocket | Immediate | New client code, needed only in M6 |
| Speech: Whisper (whisper.cpp) in a child process | Covers Romanian and English; a crash is isolated | CPU load; accuracy unknown |
| Speech: Vosk | Light | No Romanian model listed (checked 2027-01-01) |
| Speech: none | Simplest; no false dismissal by sound | The person must reach the button |

## Decision
One thread with a queue, and repeated reports to learn that a caregiver took over. The button path is complete on its own. Speech (Whisper in a child process) is a later addition that stays off until it passes its test.

## Rules
- The button path works without speech, server or speaker.
- The question starts within 2 s of the alarm (target). The answer time is 15 s from the end of the question.
- The alert reaches the caregiver within 5 s after the answer time (target).
- Only the check-in thread writes `<id>.outcome.json`. Sending never waits for the disk.
- A second fall joins the running check-in and does not extend it.
- The button applies to all unfinished falls, for 24 h after their escalation, speech only to the running check-in.
- Without a button and without speech a fall is escalated at once.
- After a restart every fall without an outcome is escalated.
- "I have sent the alert to your caregivers" is spoken only after the server has confirmed the escalation. It does not claim that a phone rang. (Wording approved by user, 2027-01-01)
- One reminder that the button still works, 1 minute after the server has confirmed the escalation, if nobody has taken over. (Approved by user, 2027-01-01)
- Messages about an earlier fall are not spoken once a new check-in has started.
- The microphone listens only after the question has ended, for at most 15 s. Sound stays in memory on the device; only the result leaves the speech process. Exception: 1 s at the start of the program, of which only the loudness is checked.
- "Help" wins over "OK". "OK" needs a whole listed sentence, no negation, and two passes that agree. Everything else is no answer.
- Speech is enabled only after the test below passes with phone recordings and again with the real microphone.
- If the check-in thread ends, the program exits with code 4, so that the signs of life stop.
- Every spoken message has a time limit of 10 s.
- There is no buzzer. My recorded messages are in `recordings/prompts/`, outside git, with a backup on the PC.

## Speech test (chosen thresholds, fixed before the recordings)
| Set | Size | Pass |
|---|---|---|
| OK phrases at 1, 3 and 5 m, from the floor, quiet voice, half with TV | 40 | at least 80% recognised |
| Help phrases, same conditions | 20 | at least 80% recognised, none taken as OK |
| Must not dismiss: at least 40 near misses ("nu sunt bine", "ești bine?"), the rest TV, other talk, silence | 200 windows of 15 s | no dismissal |
| Speed on the Pi with the detector running | 20 windows | every pass at most 3 s |
| FPS while listening | same runs | reported; I decide if below 15 |

No error in 200 tries still allows a true rate of up to about 1.9% (Wilson 95%).

## Evidence
- A repeated report changes nothing and returns the state: `src/server/incidents.py`.
- 2 s, 15 s and 5 s: targets and user decisions (`STEP.md`, `docs/proiect.md`).
- 24 h, 10 s, 5 s, 1 h and 0.3 s in the code, and the thresholds above: chosen.
- Delays, speech accuracy, CPU, memory, power and effect on FPS: to be measured.

## Consequences
- With the server enabled, old test falls alert the caregivers at the next start, unless I empty the folder first.
- If speech is enabled, a voice from a TV or a visitor can cancel a real alarm.
- A restart takes away the person's time to answer.
- If the speaker fails, the device makes no sound at all.

## Open questions
- Speech model and its size, after the test.
