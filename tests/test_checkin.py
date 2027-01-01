"""The check-in after a fall: adr/edge/incident-check-in.md.

Most tests call CheckIn.step(now) with an invented time, without the thread. Fake speaker, button,
LED, uploader and speech; everything in tmp_path.
"""

import errno
import json
import logging
import threading
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

import checkin
import events

T = 1000.0


class FakeSpeaker:
    def __init__(self):
        self.played, self.stops, self.busy = [], 0, False
        self.hold, self.broken = set(), set()  # message names that do not end / cannot start

    def play(self, path):
        self.stop()
        self.played.append(path.stem)
        if path.stem in self.broken or not path.exists():
            return False
        self.busy = path.stem in self.hold
        return True

    def playing(self):
        return self.busy

    def stop(self):
        self.stops += 1
        self.busy = False


class FakeUploader:
    def __init__(self):
        self.sent, self.calls, self.followed = {}, [], []

    def update(self, event_id, **times):
        self.calls.append((event_id, times))
        self.sent.setdefault(event_id, {}).update(times)

    def follow(self, event_id):
        self.followed.append(event_id)


class FakeSpeech:
    def __init__(self):
        self.is_ready, self.callback, self.listens, self.stops = True, None, 0, 0

    def ready(self):
        return self.is_ready

    def listen(self, callback):
        self.callback, self.listens = callback, self.listens + 1

    def stop(self):
        self.stops += 1


def event(event_id):
    return {"id": event_id, "fall_at": "2027-01-01T12:00:00Z", "detected_at": "2027-01-01T12:00:02Z"}


class Rig:
    def __init__(self, tmp_path):
        self.folder, self.prompts = tmp_path / "events", tmp_path / "prompts"
        self.folder.mkdir()
        self.prompts.mkdir()
        for name in checkin.MESSAGES:
            (self.prompts / f"{name}.wav").write_bytes(b"x")
        self.speaker, self.uploader, self.speech = FakeSpeaker(), FakeUploader(), None
        self.button = SimpleNamespace(when_pressed=None)
        self.lights = []
        self.led = SimpleNamespace(show=self.lights.append)
        self.failed = {}
        self.check = None

    def start(self, threaded=False):
        parts = SimpleNamespace(button=self.button, led=self.led, failed=self.failed)
        self.check = checkin.CheckIn(
            self.folder, self.prompts, parts, self.speaker, self.uploader, self.speech
        )
        if not threaded:
            self.check._thread = SimpleNamespace(
                start=lambda: None, ident=None, is_alive=lambda: True, join=None
            )
        self.check.start()
        return self

    def step(self, t):
        return self.check.step(T + t)

    def fall(self, event_id, t=0.0):
        self.check.fall(event(event_id), T + t)
        self.step(t)

    def press(self, t):
        self.button.when_pressed()
        self.step(t)

    def hear(self, word, t):
        self.speech.callback(word)
        self.step(t)

    def confirm(self, event_id, t, state="escalated", **report):
        report = {"escalated_at": "2027-01-01T12:00:17Z", "ok_at": None, **report}
        self.uploader.on_state(event_id, report, state)
        self.step(t)

    def escalate(self, event_id, t=0.0):
        """A fall nobody answers: question ends at once, 15 s later it is alerted."""
        self.fall(event_id, t)
        self.step(t + checkin.ANSWER_S)

    def outcome(self, event_id):
        path = self.folder / f"{event_id}.outcome.json"
        return json.loads(path.read_text()) if path.exists() else None

    def sent(self, event_id):
        return self.uploader.sent.get(event_id, {})

    def said(self):
        return [m for m in self.speaker.played if not m.startswith("question")]


@pytest.fixture
def rig(tmp_path):
    made = Rig(tmp_path)
    yield made
    if made.check:
        made.check.close()


def assert_alerted(rig, event_id, answer):
    outcome = rig.outcome(event_id)
    assert (outcome["answer"], outcome["ok_at"]) == (answer, None)
    assert outcome["escalated_at"] and rig.sent(event_id)["escalated_at"] == outcome["escalated_at"]
    assert event_id in rig.uploader.followed


def assert_ok(rig, event_id, answer):
    outcome = rig.outcome(event_id)
    assert outcome["answer"] == answer and outcome["ok_at"]
    assert rig.sent(event_id)["ok_at"] == outcome["ok_at"]


# ---------- the question and the answer time ----------


def test_fifteen_seconds_are_counted_from_the_end_of_the_question(rig):
    rig.start().speaker.hold.add("question")
    rig.fall("a")
    assert rig.speaker.played == ["question"]
    assert rig.sent("a") == {k: v for k, v in event("a").items() if k != "id"}
    rig.step(6.0)  # still speaking
    rig.speaker.busy = False
    rig.step(7.0)
    assert rig.step(21.9) == pytest.approx(0.1)  # the thread wakes at the deadline
    assert rig.outcome("a") is None
    rig.step(22.0)
    assert_alerted(rig, "a", "none")
    times = rig.outcome("a")["times"]
    assert times == {"question_start": 0.0, "question_end": 7.0, "decided": 22.0}


@pytest.mark.parametrize("sound", ["hanging", "failing", "missing", "no speaker"])
def test_a_bad_sound_does_not_stop_the_check_in(rig, sound):
    if sound == "hanging":
        rig.speaker.hold.add("question")
    elif sound == "missing":
        (rig.prompts / "question.wav").unlink()
    elif sound != "no speaker":
        rig.speaker.broken.add("question")
    else:
        rig.speaker.broken.update(checkin.MESSAGES)
    rig.start()
    rig.fall("a")
    end = 0.0
    if sound == "hanging":
        rig.step(checkin.QUESTION_MAX_S - 0.1)
        assert rig.speaker.busy
        end = checkin.QUESTION_MAX_S
        rig.step(end)
        assert not rig.speaker.busy  # killed
    rig.step(end + 14.9)
    assert rig.outcome("a") is None
    rig.step(end + 15)
    assert_alerted(rig, "a", "none")
    assert rig.lights[-1] == "alarm"


@pytest.mark.parametrize("t", [1.0, 5.0, 12.0, 19.999])
def test_button_during_question_or_answer_time_cancels(rig, t):
    rig.start().speaker.hold.add("question")
    rig.fall("a")
    if t >= 5:
        rig.speaker.busy = False
        rig.step(5.0)
    rig.press(t)
    assert_ok(rig, "a", "button")
    assert rig.said() == ["cancelled"] and rig.lights[-1] == "ok"
    rig.step(100)
    assert "escalated_at" not in rig.sent("a") and rig.uploader.followed == []


def test_button_just_after_the_deadline_withdraws_the_alert(rig):
    rig.start().escalate("a")
    rig.press(15.01)
    assert_ok(rig, "a", "none")  # the answer of the check-in stays
    assert rig.outcome("a")["escalated_at"]
    assert rig.said() == ["told_ok"] and rig.lights[-1] == "ok"


def test_repeated_presses_change_nothing(rig):
    rig.start()
    rig.press(0)  # without any fall
    rig.fall("a", 1)
    rig.press(2)
    first = rig.outcome("a")
    for t in (2.01, 2.02, 30):
        rig.press(t)
    assert rig.outcome("a") == first and rig.said() == ["cancelled"]
    assert len([c for c in rig.uploader.calls if "ok_at" in c[1]]) == 1


@pytest.mark.parametrize("speech", [None, False], ids=["no speech", "speech not ready"])
def test_without_button_and_speech_the_alert_is_immediate(rig, speech):
    rig.button = None
    if speech is False:
        rig.speech = FakeSpeech()
        rig.speech.is_ready = False
    rig.start().fall("a")
    assert_alerted(rig, "a", "no_input")
    assert rig.speaker.played == [] and rig.lights[-1] == "alarm"


# ---------- more than one fall ----------


def test_a_second_fall_joins_and_does_not_move_the_deadline(rig):
    rig.start().fall("a")
    rig.fall("b", 10)
    assert rig.speaker.played == ["question"]
    rig.step(14.9)
    assert rig.outcome("a") is None and rig.outcome("b") is None
    rig.step(15)
    assert_alerted(rig, "a", "none")
    assert_alerted(rig, "b", "none")


def test_a_fall_during_the_messages_after_an_alert_is_asked_again(rig):
    rig.start().escalate("a")
    rig.speaker.hold.add("told")
    rig.confirm("a", 16)
    assert rig.speaker.playing()
    rig.fall("b", 17)
    assert rig.said() == ["told"] and rig.speaker.played[-1] == "question"
    rig.press(18)
    assert_ok(rig, "b", "button")
    assert_ok(rig, "a", "none")  # the button applies to the alerted fall too
    assert rig.said() == ["told", "told_ok"]


# ---------- speech ----------


def listening(rig):
    rig.speech = FakeSpeech()
    rig.start().speaker.hold.add("question_voice")
    rig.fall("a")
    rig.step(2.0)
    assert rig.speech.listens == 0
    rig.speaker.busy = False
    rig.step(3.0)  # the question has ended
    rig.step(3.0 + checkin.ECHO_S - 0.01)
    assert rig.speech.listens == 0
    rig.step(3.0 + checkin.ECHO_S)
    assert rig.speech.listens == 1 and rig.speaker.played == ["question_voice"]
    return rig


@pytest.mark.parametrize(
    "word, t, answer, message",
    [
        ("ok", 5.0, "voice", ["cancelled"]),
        ("help", 5.0, "help", []),
        ("unclear", 5.0, None, []),
    ],
)
def test_spoken_answers(rig, word, t, answer, message):
    listening(rig)
    rig.hear(word, t)
    if answer == "voice":
        assert_ok(rig, "a", "voice")
    elif answer == "help":
        assert_alerted(rig, "a", "help")
    else:
        assert rig.outcome("a") is None
        rig.step(18)
        assert_alerted(rig, "a", "none")
    assert rig.said() == message and rig.speech.stops == 1


def test_a_late_voice_is_ignored(rig):
    listening(rig)
    rig.step(18)
    rig.hear("ok", 18.5)
    assert_alerted(rig, "a", "none")


def test_voice_ok_never_touches_an_older_fall(rig):
    listening(rig)
    rig.step(18)  # a is alerted
    rig.fall("b", 20)
    rig.speaker.busy = False
    rig.step(21)
    rig.step(21 + checkin.ECHO_S)
    rig.hear("ok", 25)
    assert_ok(rig, "b", "voice")
    assert_alerted(rig, "a", "none")
    assert rig.lights[-1] == "alarm"


@pytest.mark.parametrize("how", ["button", "close"])
def test_speech_is_stopped_however_the_check_in_ends(rig, how):
    listening(rig)
    rig.press(5) if how == "button" else rig.check.close()
    assert rig.speech.stops == 1
    rig.step(30)
    assert rig.speech.listens == 1


def test_a_button_before_listening_started_means_no_listening(rig):
    rig.speech = FakeSpeech()
    rig.start().fall("a")
    rig.step(0.01)
    rig.press(0.1)
    rig.step(1)
    assert rig.speech.listens == 0 and rig.speech.stops == 1


# ---------- what the person is told ----------


@pytest.mark.parametrize("state", ["handled", "closed"])
def test_taken_over_at_the_first_answer_says_only_handled(rig, state):
    rig.start().escalate("a")
    assert rig.said() == []  # nothing before the server has answered
    rig.confirm("a", 16, state)
    rig.confirm("a", 17, state)
    rig.step(40)
    assert rig.said() == ["handled"] and rig.lights[-1] == "ok"


def test_told_once_after_the_server_confirmed_then_handled_once(rig):
    rig.start().escalate("a")
    rig.confirm("a", 15.5, "detected", escalated_at=None)  # the answer to the first report
    assert rig.said() == []
    for t in (16, 17):
        rig.confirm("a", t)
    assert rig.said() == ["told"] and rig.lights[-1] == "alarm"
    for t in (20, 25):
        rig.confirm("a", t, "handled")
    rig.step(40)
    assert rig.said() == ["told", "handled"] and rig.lights[-1] == "ok"
    times = rig.outcome("a")["times"]
    assert (times["server_confirmed"], times["handled"]) == (16.0, 20.0)


def test_not_reached_after_ten_seconds_and_told_later(rig):
    rig.start().escalate("a")
    rig.step(15 + checkin.CONFIRM_S - 0.1)
    assert rig.said() == []
    for t in (25, 26, 300):
        rig.step(t)
    assert rig.said() == ["not_reached"]
    rig.confirm("a", 400)
    assert rig.said() == ["not_reached", "told"]


def test_nothing_is_spoken_over_the_answer_time(rig):
    rig.start().escalate("a")
    rig.speaker.hold.add("question")
    rig.fall("b", 20)
    rig.confirm("a", 21)  # "told" is due while the question and then the answer time run
    rig.speaker.busy = False
    for t in (22, 30, 36.9):
        rig.step(t)
    assert rig.said() == []
    rig.step(37)  # and afterwards it would sound like news about b
    assert rig.said() == []
    rig.confirm("b", 38)
    assert rig.said() == ["told"]


def test_ok_drops_messages_that_are_no_longer_true(rig):
    rig.start().escalate("a")
    rig.fall("b", 20)
    rig.confirm("a", 21)
    rig.press(22)  # "told" was still waiting
    rig.step(50)
    assert rig.said() == ["told_ok"]
    assert_ok(rig, "b", "button")


def test_not_reached_is_not_spoken_once_the_server_has_answered(rig):
    rig.start().escalate("a")
    rig.fall("b", 20)
    rig.step(26)  # "not reached" for a is due, but the answer time of b runs
    rig.confirm("a", 27)
    rig.step(35)
    rig.step(36)
    assert "not_reached" not in rig.said()


# ---------- the LED ----------


@pytest.mark.parametrize("problem", ["none", "part", "prompt", "no server", "sound"])
def test_led_states(rig, problem):
    if problem == "part":
        rig.failed = {"pan_tilt": "OSError"}
    elif problem == "prompt":
        (rig.prompts / "told.wav").unlink()
    elif problem == "no server":
        rig.uploader = None
    elif problem == "sound":
        rig.speaker.broken.add("question")
    rig.start()
    idle = "fault" if problem in ("part", "prompt", "no server") else "ok"
    assert rig.lights == [idle]
    rig.fall("a")
    assert rig.lights[-1] == "alarm"
    rig.press(1)
    assert rig.lights[-1] == ("ok" if problem == "none" else "fault")


def test_a_broken_led_does_not_stop_the_check_in(rig, caplog):
    def show(state):
        raise OSError("pin gone")

    rig.led.show = show
    rig.start().escalate("a")
    assert_alerted(rig, "a", "none")
    assert "the LED does not work" in caplog.text


# ---------- disk and server ----------


def test_a_full_disk_delays_no_alert(rig, monkeypatch, caplog):
    def fail(fd):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(events.os, "fsync", fail)
    rig.start().fall("a")
    rig.fall("b", 1)
    rig.step(15)
    for event_id in ("a", "b"):
        assert rig.sent(event_id)["escalated_at"]
    assert list(rig.folder.iterdir()) == [] and "could not be stored" in caplog.text
    rig.confirm("a", 16)
    rig.press(17)
    assert rig.sent("a")["ok_at"]


def test_without_an_uploader_the_outcome_is_stored_and_logged(rig, caplog):
    rig.uploader = None
    rig.start().fall("a")
    rig.step(15)
    rig.step(100)
    assert rig.outcome("a")["answer"] == "none" and rig.said() == []
    assert "nobody can be alerted" in caplog.text


# ---------- restart ----------


def stored(rig, event_id, outcome=None, raw=None):
    body = {"schema": 1, "type": "fall", **event(event_id)}
    (rig.folder / f"{event_id}.json").write_text(json.dumps(body))
    if outcome is not None:
        raw = json.dumps({"escalated_at": None, "ok_at": None, **outcome})
    if raw is not None:
        (rig.folder / f"{event_id}.outcome.json").write_text(raw)


def ago(**delta):
    return (datetime.now(UTC) - timedelta(**delta)).isoformat().replace("+00:00", "Z")


@pytest.mark.parametrize("raw", [None, "{half", "[]", "\xff", '{"escalated_at": null, "ok_at": null}'])
def test_restart_alerts_open_falls_also_with_a_damaged_outcome(rig, raw):
    stored(rig, "a", raw=raw)
    (rig.folder / "junk.json").write_text("{half")
    rig.start()
    assert_alerted(rig, "a", "restart")
    assert "junk" not in rig.uploader.sent
    assert rig.outcome("a")["times"] == {} and rig.lights[-1] == "alarm"
    rig.step(100)
    assert rig.said() == []  # nobody is told "not reached" about an old fall
    rig.confirm("a", 101)
    assert rig.said() == []
    rig.confirm("a", 102, "handled")
    assert rig.said() == ["handled"] and rig.lights[-1] == "ok"


@pytest.mark.parametrize(
    "outcome, answerable",
    [
        ({"ok_at": ago(hours=1)}, False),  # dismissed
        ({"escalated_at": ago(hours=23)}, True),
        ({"escalated_at": ago(hours=25)}, False),
        ({"escalated_at": ago(hours=-48)}, True),  # the clock was ahead when it was written
    ],
    ids=["dismissed", "23 h", "25 h", "future"],
)
def test_restart_with_a_decided_fall(rig, outcome, answerable):
    stored(rig, "a", outcome)
    rig.start()
    assert rig.uploader.calls == [] and rig.lights == ["ok"]
    rig.press(1)
    assert ("ok_at" in rig.sent("a")) == answerable
    assert rig.said() == (["told_ok"] if answerable else [])


@pytest.mark.parametrize("after, answered", [(24 * 3600 - 1, True), (24 * 3600, False)])
def test_the_button_forgets_a_fall_after_24_hours(rig, after, answered):
    rig.start().escalate("a")
    rig.confirm("a", 16)
    rig.press(checkin.ANSWER_S + after)
    assert ("ok_at" in rig.sent("a")) is answered
    assert rig.lights[-1] == "ok"  # the alarm light does not stay on for ever


@pytest.mark.parametrize("value", ['"garbage"', '"2027-01-01T12:00:00"', "5"], ids=["text", "naive", "int"])
def test_a_wrong_time_in_an_outcome_file_does_not_stop_the_start(rig, value):
    stored(rig, "a", raw=f'{{"escalated_at": {value}, "ok_at": null}}')
    stored(rig, "b")
    rig.start()
    assert_alerted(rig, "b", "restart")


# ---------- closing and the thread ----------


@pytest.mark.parametrize("state", ["idle", "question", "listening", "answer"])
def test_close_decides_nothing(rig, state):
    rig.speech = FakeSpeech()
    rig.start().speaker.hold.add("question_voice")
    if state != "idle":
        rig.fall("a")
    if state in ("listening", "answer"):
        rig.speaker.busy = False
        rig.step(1)
    if state == "answer":
        rig.step(2)
    before = len(rig.uploader.calls)
    rig.check.close()
    assert len(rig.uploader.calls) == before and rig.outcome("a") is None
    assert not rig.speaker.busy and rig.speech.stops == 1


def wait_for(condition, seconds=3):
    end = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < end, "did not happen in time"
        time.sleep(0.01)


def test_the_thread_alerts_on_time_and_closes_quickly(rig, monkeypatch):
    monkeypatch.setattr(checkin, "ANSWER_S", 0.2)
    rig.start(threaded=True)
    start = time.monotonic()
    rig.check.fall(event("a"), start)
    wait_for(lambda: rig.outcome("a"))
    assert 0.2 <= time.monotonic() - start < 1.0
    assert rig.check.alive()
    rig.check.close()
    assert not rig.check.alive()


@pytest.mark.parametrize("hangs", ["speaker", "disk"])
def test_handing_over_a_fall_never_waits(rig, monkeypatch, hangs):
    release, inside = threading.Event(), threading.Event()

    def hang(*args):
        inside.set()
        release.wait(5)
        return True

    if hangs == "speaker":
        rig.speaker.play = hang
    else:
        rig.button = None  # escalates at once, which writes the outcome
        monkeypatch.setattr(checkin, "write_outcome", hang)
    rig.start(threaded=True)
    rig.check.fall(event("a"), time.monotonic())
    assert inside.wait(2)
    begin = time.monotonic()
    rig.check.fall(event("b"), begin)
    assert rig.check.alive() and time.monotonic() - begin < 0.1
    if hangs == "disk":
        assert rig.sent("a")["escalated_at"]  # sent before the disk was touched
    release.set()


def test_a_hanging_disk_delays_no_alert_of_a_joined_fall(rig, monkeypatch):
    release = threading.Event()
    monkeypatch.setattr(checkin, "write_outcome", lambda *a: release.wait(5))
    monkeypatch.setattr(checkin, "ANSWER_S", 0.2)
    rig.start(threaded=True)
    for event_id in ("a", "b"):
        rig.check.fall(event(event_id), time.monotonic())
    try:
        wait_for(lambda: "escalated_at" in rig.sent("a"))
        wait_for(lambda: "escalated_at" in rig.sent("b"), 0.5)
    finally:
        release.set()


@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")
def test_a_crashed_thread_is_not_alive(rig, caplog):
    def crash(path):
        raise RuntimeError("bug")

    rig.speaker.play = crash
    rig.start(threaded=True)
    with caplog.at_level(logging.CRITICAL):
        rig.check.fall(event("a"), time.monotonic())
        wait_for(lambda: not rig.check.alive())


# ---------- reminder and findings of the review ----------


def test_one_reminder_a_minute_after_the_confirmation(rig):
    rig.start().escalate("a")
    rig.confirm("a", 16)
    for t in (30, 75.9, 76, 77, 200, 1000):
        rig.step(t)
        assert rig.said() == (["told"] if t < 76 else ["told", "reminder"])


@pytest.mark.parametrize("end", ["handled", "button", "new fall", "never confirmed"])
def test_no_reminder_that_would_be_wrong(rig, end):
    rig.start().escalate("a")
    if end != "never confirmed":
        rig.confirm("a", 16)
    if end == "handled":
        rig.confirm("a", 20, "handled")
    elif end == "button":
        rig.press(20)
    elif end == "new fall":
        rig.fall("b", 70)  # its answer time runs when the reminder is due
    for t in (76, 80):
        rig.step(t)
    assert "reminder" not in rig.said()


@pytest.mark.parametrize(
    "state, said", [("dismissed", ["cancelled"]), ("escalated", ["cancelled", "told_ok"])]
)
def test_ok_in_time_but_the_server_had_alerted_after_a_lost_connection(rig, state, said):
    rig.start().fall("a")
    rig.press(5)
    rig.confirm("a", 90, state, escalated_at=None, ok_at="2027-01-01T12:00:07Z")
    rig.confirm("a", 95, state, escalated_at=None, ok_at="2027-01-01T12:00:07Z")
    assert rig.said() == said


def test_a_late_speech_result_does_not_dismiss_the_next_fall(rig):
    rig.speech = FakeSpeech()
    rig.start().fall("a")
    rig.step(1)
    late = rig.speech.callback
    rig.step(20)  # a is alerted
    rig.fall("b", 30)
    rig.step(31)
    late("ok")
    rig.step(32)
    assert "ok_at" not in rig.sent("b")
    rig.hear("ok", 33)
    assert "ok_at" in rig.sent("b")


def test_without_a_server_nobody_is_said_to_be_told(rig):
    rig.uploader = None
    rig.start().escalate("a")
    rig.press(30)
    rig.step(40)
    assert rig.said() == ["cancelled"]


def test_a_sound_that_fails_turns_the_light_red(rig):
    rig.start().fall("a")
    rig.speaker.failed = True
    rig.press(5)
    assert rig.lights[-1] == "fault"


def test_a_fall_in_the_last_moment_is_still_reported(rig):
    rig.start(threaded=True)
    rig.check._stop.set()  # the program is stopping when the fall arrives
    rig.check.fall(event("a"), time.monotonic())
    rig.check.close()
    assert "detected_at" in rig.sent("a") and "escalated_at" not in rig.sent("a")
    assert rig.speaker.played == [] and rig.outcome("a") is None
