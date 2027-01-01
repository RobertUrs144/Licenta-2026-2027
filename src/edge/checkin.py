"""What happens after a fall: ask the person, wait for an answer, then cancel or alert.

Rules: adr/edge/incident-check-in.md. One thread decides everything. The frame loop, the button,
the speech process and the uploader only put news into its queue, so none of them ever waits.
Every decision goes to the uploader first and to the disk second: a full disk delays no alert.
"""

import logging
import queue
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

from events import write_outcome
from uploader import Uploader, stored_falls

log = logging.getLogger(__name__)

ANSWER_S = 15.0  # user decision, counted from the end of the question
# Chosen limits
QUESTION_MAX_S = 10.0  # a sound that lasts longer hangs
ECHO_S = 0.3  # between the end of the question and the start of listening
CONFIRM_S = 10.0  # without an answer from the server the person is told that it takes longer
REMIND_S = 60.0  # user decision: one reminder, counted from the confirmation of the server
BUTTON_VALID_S = 24 * 3600.0  # how long the button still applies, counted from the escalation
OLD_CHECK_S = 600.0
SOUND_CHECK_S = 0.05
STOP_LIMIT_S = 2

MESSAGES = (
    "question",
    "question_voice",
    "cancelled",
    "told",
    "reminder",
    "not_reached",
    "handled",
    "told_ok",
)


def _utc() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class _Fall:
    def __init__(self, event_id: str, t_alarm: float | None):
        self.id = event_id
        self.t_alarm = t_alarm  # None after a restart
        self.outcome: dict = {"escalated_at": None, "ok_at": None, "answer": None, "times": {}}
        self.tell_by: float | None = None  # when to say that the server cannot be reached
        self.remind_at: float | None = None
        self.valid_until = float("inf")  # for the button
        self.confirmed = self.handled = False

    def note(self, name: str, now: float) -> None:
        """Seconds since the alarm, for the 50 trials of M5b."""
        if self.t_alarm is not None:
            self.outcome["times"].setdefault(name, round(now - self.t_alarm, 3))


class CheckIn:
    """`speech` is optional: an object with ready(), listen(callback) and stop()."""

    def __init__(self, folder: Path, prompts: Path, parts, speaker, uploader: Uploader | None, speech=None):
        self._folder, self._prompts, self._parts = folder, prompts, parts
        self._speaker, self._uploader, self._speech = speaker, uploader, speech
        self._news: queue.SimpleQueue[tuple] = queue.SimpleQueue()
        self._wake, self._stop = threading.Event(), threading.Event()
        self._thread = threading.Thread(target=self._run, name="checkin", daemon=True)
        self._state = "idle"  # idle, question or answer
        self._deadline = 0.0
        self._listen_at: float | None = None
        self._asked: list[_Fall] = []  # falls of the running check-in
        self._alerted: dict[str, _Fall] = {}  # falls the button can still answer
        self._cancelled: set[str] = set()  # answered in time; has the server alerted anyway?
        self._window = 0  # number of the current answer time
        self._to_say: list[str] = []
        self._faulty = uploader is None
        for name in MESSAGES:
            if not (prompts / f"{name}.wav").exists():
                log.error("the spoken message %s is missing in %s", name, prompts)
                self._faulty = True

    # ---------- called from other threads ----------

    def start(self) -> None:
        if self._uploader:
            self._uploader.on_state = lambda *news: self._put("server", *news)
        if self._parts.button:
            self._parts.button.when_pressed = lambda: self._put("button")
        self._settle_old_falls(time.monotonic())
        self._show()
        self._thread.start()

    def fall(self, event: dict, t_alarm: float) -> None:
        self._put("fall", event, t_alarm)

    def alive(self) -> bool:
        return self._thread.is_alive()

    def close(self) -> None:
        """Decides nothing: an open fall is escalated by the server, and by the next start."""
        self._stop.set()
        self._wake.set()
        if self._thread.ident:
            self._thread.join(STOP_LIMIT_S)
        self._speaker.stop()
        if self._speech:
            self._speech.stop()

    def _put(self, *news) -> None:
        self._news.put(news)
        self._wake.set()

    # ---------- the thread ----------

    def _run(self) -> None:
        while not self._stop.is_set():
            self._wake.clear()
            self._wake.wait(self.step(time.monotonic()))
        # A fall of the last moment is still handed to the uploader, but nobody is asked any more.
        while not self._news.empty():
            kind, *details = self._news.get()
            if kind == "fall":
                self._report(details[0])

    def step(self, now: float) -> float | None:
        """Handles all news and timers. Returns the seconds until it must be called again."""
        while not self._news.empty():
            kind, *details = self._news.get()
            getattr(self, f"_on_{kind}")(now, *details)
        self._tick(now)
        falls = self._alerted.values()
        times = [t for f in falls for t in (f.tell_by, f.remind_at) if t is not None]
        if falls:
            times.append(now + OLD_CHECK_S)
        if self._state != "idle":
            times.append(self._deadline)
        if self._listen_at is not None:
            times.append(self._listen_at)
        if self._state == "question" or self._to_say:
            times.append(now + SOUND_CHECK_S)
        return max(0.0, min(times) - now) if times else None

    def _tick(self, now: float) -> None:
        if self._state == "question" and (not self._speaker.playing() or now >= self._deadline):
            self._speaker.stop()
            self._state, self._deadline = "answer", now + ANSWER_S
            for fall in self._asked:
                fall.note("question_end", now)
            if self._can_listen():
                self._listen_at = now + ECHO_S
        if self._listen_at is not None and now >= self._listen_at:
            self._listen_at = None
            self._window += 1
            # The number tells a late result of an earlier answer time from a new one.
            self._speech.listen(lambda word, window=self._window: self._put("voice", word, window))
        if self._state == "answer" and now >= self._deadline:
            self._alert(now, "none")
        self._forget_old(now)
        for fall in self._alerted.values():
            if fall.tell_by is not None and now >= fall.tell_by:
                fall.tell_by = None
                self._say("not_reached")
            if fall.remind_at is not None and now >= fall.remind_at:
                fall.remind_at = None
                self._say("reminder")
        if self._state == "idle" and self._to_say and not self._speaker.playing():
            self._play(self._to_say.pop(0))

    # ---------- news ----------

    def _on_fall(self, now: float, event: dict, t_alarm: float) -> None:
        fall = _Fall(event["id"], t_alarm)
        self._report(event)
        self._asked.append(fall)
        self._show()
        if self._state != "idle":
            return  # joins the running check-in, whose deadline stays
        if not self._parts.button and not self._can_listen():
            self._alert(now, "no_input")  # nobody could answer, so waiting would be pointless
            return
        self._state, self._deadline = "question", now + QUESTION_MAX_S
        self._to_say.clear()  # they are about an earlier fall and would be misunderstood now
        self._play("question_voice" if self._can_listen() else "question")
        fall.note("question_start", now)

    def _report(self, event: dict) -> None:
        if self._uploader:
            self._uploader.update(event["id"], fall_at=event["fall_at"], detected_at=event["detected_at"])

    def _on_button(self, now: float) -> None:
        self._forget_old(now)
        if self._asked:
            self._ok(now, self._asked, "button", "cancelled")
        if self._alerted:
            # Without a server nobody was alerted, so nobody can be told.
            message = "told_ok" if self._uploader else "cancelled"
            self._ok(now, list(self._alerted.values()), "button", message)

    def _on_voice(self, now: float, word: str, window: int) -> None:
        if self._state != "answer" or window != self._window:
            return  # too late, or already decided
        if word == "help":
            self._alert(now, "help")
        elif word == "ok":
            self._ok(now, self._asked, "voice", "cancelled")

    def _on_server(self, now: float, event_id: str, report: dict, state: str) -> None:
        if event_id in self._cancelled and report["ok_at"]:
            self._cancelled.discard(event_id)
            if state != "dismissed":  # the connection was lost, and the server had already alerted
                self._say("told_ok")
        fall = self._alerted.get(event_id)
        if not fall or not report["escalated_at"]:
            return
        taken_over = state in ("handled", "closed")
        if not fall.confirmed:
            fall.confirmed, fall.tell_by = True, None
            fall.note("server_confirmed", now)
            if "not_reached" in self._to_say:
                self._to_say.remove("not_reached")  # no longer true
            if fall.t_alarm is not None and not taken_over:
                self._say("told")
                fall.remind_at = now + REMIND_S
        if taken_over and not fall.handled:
            fall.handled, fall.remind_at = True, None
            fall.note("handled", now)
            self._say("handled")
        self._store(fall)
        self._show()

    # ---------- decisions ----------

    def _alert(self, now: float, answer: str) -> None:
        falls, self._asked = self._asked, []
        self._end_question()
        for fall in falls:
            self._escalate(now, fall, answer)
        for fall in falls:  # only now: a slow disk must not delay the alert of the next fall
            self._store(fall)
        self._show()

    def _escalate(self, now: float, fall: _Fall, answer: str) -> None:
        fall.outcome |= {"escalated_at": _utc(), "answer": answer}
        fall.note("decided", now)
        fall.valid_until = now + BUTTON_VALID_S
        self._alerted[fall.id] = fall
        if self._uploader:
            self._uploader.update(fall.id, escalated_at=fall.outcome["escalated_at"])
            self._uploader.follow(fall.id)
            fall.tell_by = now + CONFIRM_S if fall.t_alarm is not None else None
            log.warning("fall %s: the caregivers are alerted (%s)", fall.id, answer)
        else:
            log.error("fall %s: nobody can be alerted without a server (%s)", fall.id, answer)

    def _ok(self, now: float, falls: list[_Fall], answer: str, message: str) -> None:
        for fall in falls:
            fall.outcome |= {"ok_at": _utc(), "answer": fall.outcome["answer"] or answer}
            fall.note("ok", now)
            if self._uploader:
                self._uploader.update(fall.id, ok_at=fall.outcome["ok_at"])
                if not self._alerted.pop(fall.id, None):
                    self._cancelled.add(fall.id)
            self._alerted.pop(fall.id, None)
            log.warning("fall %s: the person is fine (%s)", fall.id, answer)
        done = list(falls)
        if falls is self._asked:
            self._asked = []
            self._end_question()
        self._to_say = [message]  # older messages are no longer true
        for fall in done:
            self._store(fall)
        self._show()

    def _end_question(self) -> None:
        self._state, self._listen_at = "idle", None
        self._speaker.stop()
        if self._speech:
            self._speech.stop()

    def _settle_old_falls(self, now: float) -> None:
        """After a restart: nobody can say any more what the answer was, so open falls are alerted."""
        if not self._uploader:
            return
        for event_id, report in stored_falls(self._folder):
            if report["ok_at"]:
                continue
            fall = _Fall(event_id, None)
            if not report["escalated_at"]:
                self._escalate(now, fall, "restart")
                self._store(fall)
                continue
            try:
                age = (datetime.now(UTC) - datetime.fromisoformat(report["escalated_at"])).total_seconds()
            except (TypeError, ValueError):  # a damaged file must not stop the program
                log.error("the outcome of fall %s has no valid time", event_id)
                continue
            if age >= BUTTON_VALID_S:
                continue
            fall.outcome |= {"escalated_at": report["escalated_at"], "answer": "restart"}
            fall.handled = True  # whether someone took over is not asked again
            fall.valid_until = now + min(BUTTON_VALID_S, BUTTON_VALID_S - age)
            self._alerted[event_id] = fall

    def _forget_old(self, now: float) -> None:
        old = [event_id for event_id, fall in self._alerted.items() if now >= fall.valid_until]
        for event_id in old:
            del self._alerted[event_id]
        if old:
            self._show()

    # ---------- parts and files ----------

    def _can_listen(self) -> bool:
        return bool(self._speech and self._speech.ready())

    def _say(self, message: str) -> None:
        """Not during a check-in: there it would be taken for news about the new fall."""
        if self._state == "idle" and message not in self._to_say:
            self._to_say.append(message)

    def _play(self, message: str) -> None:
        """If it cannot be played, the check-in goes on without sound."""
        log.info("message: %s", message)
        if not self._speaker.play(self._prompts / f"{message}.wav"):
            self._faulty = True

    def _show(self) -> None:
        if not self._parts.led:
            return
        alarm = self._asked or any(not f.handled for f in self._alerted.values())
        fault = self._faulty or self._parts.failed or getattr(self._speaker, "failed", False)
        try:
            self._parts.led.show("alarm" if alarm else "fault" if fault else "ok")
        except Exception:
            log.exception("the LED does not work")

    def _store(self, fall: _Fall) -> None:
        try:
            write_outcome(self._folder, fall.id, fall.outcome)
        except OSError as e:
            log.error("the outcome of fall %s could not be stored: %s", fall.id, e)
