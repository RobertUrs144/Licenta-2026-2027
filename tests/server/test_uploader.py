"""The real uploader of the edge against the real server on localhost."""

import importlib.util
import json
import os
import socket
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
import uvicorn
from conftest import MP4, World, fall

import auth

spec = importlib.util.spec_from_file_location(
    "uploader", Path(__file__).parents[2] / "src" / "edge" / "uploader.py"
)
up = importlib.util.module_from_spec(spec)
spec.loader.exec_module(up)

ESCALATED, OK = {"escalated_at": "2027-01-01T12:00:17Z"}, {"ok_at": "2027-01-01T12:00:10Z"}


def wait_for(condition, seconds=5):
    end = time.monotonic() + seconds
    while not (value := condition()):
        assert time.monotonic() < end, "did not happen in time"
        time.sleep(0.02)
    return value


class Line:
    """Runs the app on a port that stays the same, so that the server can go down and come back."""

    def __init__(self, app):
        self.app = app
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}"

    def up(self):
        config = uvicorn.Config(self.app, port=self.port, log_config=None, log_level="error", lifespan="off")
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(target=self.server.run)
        self.thread.start()
        wait_for(lambda: self.server.started)

    def down(self):
        self.server.should_exit = True
        self.thread.join(5)


@pytest.fixture
def line(client):
    line = Line(client.app)  # the client fixture has started the database pool and the hub
    line.up()
    yield line
    line.down()


@pytest.fixture
def home(client, db, clock):
    world = World(client, db, clock)
    device_id, headers, code = world.device()
    ana = world.user("ana")
    world.pair(ana, code)
    return ana, headers["Authorization"].removeprefix("Bearer "), device_id


@pytest.fixture
def start(line, home, tmp_path, monkeypatch):
    monkeypatch.setattr(up, "RETRY_MAX_S", 0.1)
    monkeypatch.setattr(up, "CLIP_WAIT_S", 0.05)
    made = []

    def start(key=None):
        made.append(up.Uploader(tmp_path, line.url, key or home[1]))
        made[-1].start()
        return made[-1]

    yield start
    for uploader in made:
        uploader.close()


def put(folder, event_id=None, outcome=None, clip=False, **times):
    event_id = event_id or str(uuid4())
    event = {k: v for k, v in fall(**times).items() if k not in ("escalated_at", "ok_at")}
    (folder / f"{event_id}.json").write_text(json.dumps({**event, "id": event_id}))
    if outcome:
        (folder / f"{event_id}.outcome.json").write_text(json.dumps(outcome))
    if clip:
        (folder / f"{event_id}.mp4").write_bytes(MP4)
    return event_id


@pytest.fixture
def shown(client, home):
    def shown(event_id):
        answer = client.get(f"/v1/incidents/{event_id}", headers=home[0])
        return answer.json() if answer.status_code == 200 else {"state": None, "has_clip": None}

    return shown


def test_fall_then_escalation_then_clip(tmp_path, start, shown, client, home):
    uploader = start()
    event = put(tmp_path)
    uploader.wake()
    wait_for(lambda: shown(event)["state"] == "detected")
    (tmp_path / f"{event}.mp4").write_bytes(MP4)
    uploader.wake()
    time.sleep(0.2)
    assert shown(event)["has_clip"] is False  # not before the escalation
    (tmp_path / f"{event}.outcome.json").write_text(json.dumps(ESCALATED))
    uploader.wake()
    wait_for(lambda: shown(event)["has_clip"])
    assert client.get(f"/v1/incidents/{event}/clip", headers=home[0]).content == MP4


def test_im_ok_sends_no_clip(tmp_path, start, shown):
    event = put(tmp_path, outcome=OK, clip=True)
    start()
    wait_for(lambda: shown(event)["state"] == "dismissed")
    time.sleep(0.2)
    assert shown(event)["has_clip"] is False
    assert "clip" not in json.loads((tmp_path / f"{event}.sent.json").read_text())


def test_a_clip_that_is_still_being_written_follows(tmp_path, start, shown):
    event = put(tmp_path, outcome=ESCALATED)
    start()
    wait_for(lambda: shown(event)["state"] == "escalated")
    (tmp_path / f"{event}.mp4").write_bytes(MP4)  # without wake()
    wait_for(lambda: shown(event)["has_clip"])


def test_falls_during_an_outage_are_sent_later(tmp_path, line, start, shown, caplog):
    line.down()
    uploader = start()
    events = [put(tmp_path, outcome=ESCALATED, clip=True) for _ in range(3)]
    uploader.wake()
    time.sleep(0.4)
    assert caplog.text.count("no connection") == 1, "one line per outage"
    line.up()
    wait_for(lambda: all(shown(e)["has_clip"] for e in events))


def test_unsent_falls_survive_a_restart_and_sent_ones_are_not_repeated(
    tmp_path, line, start, shown, monkeypatch
):
    event = put(tmp_path, outcome=ESCALATED, clip=True)
    start()
    wait_for(lambda: shown(event)["has_clip"])
    wait_for(lambda: json.loads((tmp_path / f"{event}.sent.json").read_text()).get("clip") == "sent")
    asked = []
    real = up.Uploader._request
    monkeypatch.setattr(
        up.Uploader,
        "_request",
        lambda self, s, m, p, *a, **k: asked.append(p) or real(self, s, m, p, *a, **k),
    )
    second = put(tmp_path)
    start()
    wait_for(lambda: shown(second)["state"])
    time.sleep(0.1)
    assert asked == [f"/device/incidents/{second}"]


def test_signs_of_life_only_while_frames_are_processed(tmp_path, start, client, home, monkeypatch):
    monkeypatch.setattr(up, "FRAME_AGE_S", 0.2)

    def last_seen():
        return client.get("/v1/devices", headers=home[0]).json()[0]["last_seen_at"]

    uploader = start()
    time.sleep(0.4)
    assert last_seen() is None
    uploader.frame_processed()
    wait_for(last_seen)


def test_a_slow_clip_does_not_delay_the_next_fall(tmp_path, start, shown, monkeypatch):
    real, release = up.Uploader._request, threading.Event()

    def slow(self, session, method, path, *args, **kwargs):
        if path.endswith("/clip"):
            release.wait(5)
        return real(self, session, method, path, *args, **kwargs)

    monkeypatch.setattr(up.Uploader, "_request", slow)
    first = put(tmp_path, outcome=ESCALATED, clip=True)
    uploader = start()
    wait_for(lambda: shown(first)["state"])
    time.sleep(0.1)
    second = put(tmp_path)
    uploader.wake()
    wait_for(lambda: shown(second)["state"], 1)
    release.set()
    wait_for(lambda: shown(first)["has_clip"])


def test_a_wrong_key_is_logged_and_waits(tmp_path, start, caplog):
    put(tmp_path)
    start(key=auth.new_token("d"))
    wait_for(lambda: "does not accept the device key" in caplog.text)
    time.sleep(0.3)
    assert caplog.text.count("does not accept") == 1
    assert list(tmp_path.glob("*.sent.json")) == []


def test_a_refused_fall_is_not_repeated_until_it_changes(tmp_path, start, shown, caplog):
    event = put(tmp_path, fall_at="not a time")
    uploader = start()
    wait_for(lambda: "cannot use fall" in caplog.text)
    good = put(tmp_path)
    uploader.wake()
    wait_for(lambda: shown(good)["state"])
    assert caplog.text.count("cannot use fall") == 1
    assert json.loads((tmp_path / f"{event}.sent.json").read_text())["refused"]["fall_at"] == "not a time"


def test_server_that_lost_the_incident_gets_it_again(tmp_path, start, shown, db):
    event = put(tmp_path, outcome=ESCALATED)
    uploader = start()
    wait_for(lambda: shown(event)["state"])
    db.execute("DELETE FROM incidents")
    (tmp_path / f"{event}.mp4").write_bytes(MP4)
    uploader.wake()
    wait_for(lambda: shown(event)["has_clip"])


def test_damaged_files_do_not_stop_the_others(tmp_path, start, shown):
    (tmp_path / f"{uuid4()}.json").write_text("{half")
    (tmp_path / f"{uuid4()}.json").write_text("[]")
    good = put(tmp_path)
    (tmp_path / f"{good}.sent.json").write_text("")
    start()
    wait_for(lambda: shown(good)["state"])


def test_close_is_quick_while_the_server_is_down(tmp_path, line, start):
    line.down()
    uploader = start()
    time.sleep(0.1)
    begin = time.monotonic()
    uploader.close()
    assert time.monotonic() - begin < 1
    line.up()


@pytest.mark.parametrize("url", ["http://example.org", "ftp://localhost.example.org", "example.org"])
def test_the_key_is_never_sent_without_encryption(tmp_path, url):
    with pytest.raises(ValueError, match="https"):
        up.Uploader(tmp_path, url, "d_x")


@pytest.mark.parametrize("mode, text, message", [(0o644, "d_x", "chmod 600"), (0o600, "u_x", "no")])
def test_bad_key_files(tmp_path, mode, text, message):
    path = tmp_path / "key"
    path.write_text(text)
    os.chmod(path, mode)
    with pytest.raises(ValueError, match=message):
        up.read_key(path)
    path.write_text("d_good\n")
    os.chmod(path, 0o600)
    assert up.read_key(path) == "d_good"


# ---------- findings of the review ----------


@pytest.fixture
def answers(monkeypatch):
    """Replaces the answer of the real server: {(method, end of the path): status code}."""
    fake, asked, real = {}, [], up.Uploader._request

    def request(self, session, method, path, *args, **kwargs):
        asked.append((method, path))
        for (m, end), code in fake.items():
            if m == method and path.endswith(end):
                return SimpleNamespace(status_code=code, text="")
        return real(self, session, method, path, *args, **kwargs)

    monkeypatch.setattr(up.Uploader, "_request", request)
    return SimpleNamespace(fake=fake, asked=asked)


@pytest.mark.parametrize("code", [500, 404, 405])
def test_one_failing_fall_blocks_nothing(tmp_path, start, shown, client, home, answers, code):
    bad = put(tmp_path, detected_at="2027-01-02T12:00:00Z")  # the newest, so it is tried first
    good = put(tmp_path)
    answers.fake["PUT", bad] = code
    uploader = start()
    uploader.frame_processed()
    wait_for(lambda: shown(good)["state"])
    uploader.frame_processed()
    wait_for(lambda: client.get("/v1/devices", headers=home[0]).json()[0]["online"])
    answers.fake.clear()  # nothing was given up
    wait_for(lambda: shown(bad)["state"])


@pytest.mark.parametrize("code", [404, 409, 500])
def test_a_clip_that_is_never_accepted_makes_no_loop(tmp_path, start, shown, answers, monkeypatch, code):
    monkeypatch.setattr(up, "RETRY_MAX_S", 60)
    bad = put(tmp_path, outcome=ESCALATED, clip=True, detected_at="2027-01-02T12:00:00Z")
    good = put(tmp_path, outcome=ESCALATED, clip=True)
    answers.fake["PUT", f"{bad}/clip"] = code
    start()
    wait_for(lambda: shown(good)["has_clip"])
    time.sleep(1.5)
    assert answers.asked.count(("PUT", f"/device/incidents/{bad}/clip")) <= 3
    if code != 500:
        assert json.loads((tmp_path / f"{bad}.sent.json").read_text())["clip"] == f"refused: {code}"


def test_im_ok_during_another_upload_keeps_the_clip_at_home(tmp_path, start, shown, answers, monkeypatch):
    request, started, go_on = up.Uploader._request, threading.Event(), threading.Event()
    first = put(tmp_path, outcome=ESCALATED, clip=True, detected_at="2027-01-02T12:00:00Z")
    second = put(tmp_path, outcome=ESCALATED, clip=True)

    def slow(self, session, method, path, *args, **kwargs):
        if path.endswith(f"{first}/clip"):
            started.set()
            go_on.wait(5)
        return request(self, session, method, path, *args, **kwargs)

    monkeypatch.setattr(up.Uploader, "_request", slow)
    start()
    assert started.wait(5)
    wait_for(lambda: shown(second)["state"])
    answers.fake["PUT", second] = 500  # the server does not hear of the "I'm OK"
    (tmp_path / f"{second}.outcome.json").write_text(json.dumps({**ESCALATED, **OK}))
    go_on.set()
    wait_for(lambda: shown(first)["has_clip"])
    time.sleep(0.2)
    assert ("PUT", f"/device/incidents/{second}/clip") not in answers.asked


def test_a_full_disk_does_not_stop_the_others(tmp_path, start, shown, monkeypatch):
    bad = put(tmp_path, detected_at="2027-01-02T12:00:00Z")
    good, real = put(tmp_path), up.Uploader._note

    def note(self, event_id, **values):
        if event_id == bad:
            raise OSError(28, "No space left")
        real(self, event_id, **values)

    monkeypatch.setattr(up.Uploader, "_note", note)
    start()
    wait_for(lambda: shown(good)["state"])


def test_a_wrong_address_is_noticed(tmp_path, start, answers, caplog):
    answers.fake["POST", "/heartbeat"] = 404
    uploader = start()
    uploader.frame_processed()
    uploader.wake()  # the first look may have come before the frame
    wait_for(lambda: "is the address right?" in caplog.text)


def test_signs_of_life_stop_with_the_camera(tmp_path, start, answers, monkeypatch):
    monkeypatch.setattr(up, "FRAME_AGE_S", 0.2)
    monkeypatch.setattr(up, "HEARTBEAT_S", 0.05)
    uploader = start()
    uploader.frame_processed()
    uploader.wake()
    wait_for(lambda: answers.asked.count(("POST", "/device/heartbeat")) >= 2)
    time.sleep(0.4)
    count = len(answers.asked)
    time.sleep(0.3)
    assert len(answers.asked) == count


def test_a_clip_that_never_appears_is_given_up(tmp_path, start, monkeypatch, caplog):
    monkeypatch.setattr(up, "CLIP_MISSING_S", 0.1)
    event = put(tmp_path, outcome=ESCALATED)
    start()
    wait_for(lambda: "has no clip" in caplog.text)
    assert json.loads((tmp_path / f"{event}.sent.json").read_text())["clip"] == "missing"


def test_redirects_are_not_followed(tmp_path, home):
    seen = []

    class Session:
        def request(self, method, url, **options):
            seen.append(options["allow_redirects"])
            return SimpleNamespace(status_code=302)

    uploader = up.Uploader(tmp_path, "https://example.org", "d_x")
    assert uploader._request(Session(), "POST", "/x").status_code == 302 and seen == [False]


# ---------- the check-in: times in memory, and asking who took over ----------


def in_memory(**times):
    return {"fall_at": "2027-01-01T12:00:00Z", "detected_at": "2027-01-01T12:00:02Z", **times}


def test_a_fall_that_is_only_in_memory_is_alerted(tmp_path, start, shown):
    event = str(uuid4())
    uploader = start()
    uploader.update(event, **in_memory())
    wait_for(lambda: shown(event)["state"] == "detected")
    uploader.update(event, **ESCALATED)
    wait_for(lambda: shown(event)["state"] == "escalated")
    assert list(tmp_path.glob("*.outcome.json")) == []


def test_ok_only_in_memory_wins_over_a_stale_file(tmp_path, start, shown, answers):
    event = put(tmp_path, outcome=ESCALATED, clip=True)
    answers.fake["PUT", f"{event}/clip"] = 500  # the clip is still on its way when the person answers
    uploader = start()
    wait_for(lambda: shown(event)["state"] == "escalated")
    uploader.update(event, **OK)  # the outcome file still says escalated only

    def ok_reported():
        return json.loads((tmp_path / f"{event}.sent.json").read_text())["report"]["ok_at"]

    wait_for(ok_reported)
    time.sleep(0.2)
    answers.fake.clear()
    del answers.asked[:]
    uploader.wake()
    time.sleep(0.4)
    assert shown(event)["has_clip"] is False
    assert ("PUT", f"/device/incidents/{event}/clip") not in answers.asked


def test_a_changed_report_does_not_wait_for_the_retry_pause(tmp_path, start, shown, answers, monkeypatch):
    monkeypatch.setattr(up, "_pause", lambda failures: 60)
    event = put(tmp_path)
    answers.fake["PUT", event] = 500
    uploader = start()
    wait_for(lambda: answers.asked)
    time.sleep(0.2)
    assert len(answers.asked) == 1
    answers.fake.clear()
    uploader.update(event, **ESCALATED)
    wait_for(lambda: shown(event)["state"] == "escalated", 2)


def test_takeover_is_noticed_and_the_questions_stop(
    tmp_path, start, shown, client, home, answers, monkeypatch
):
    monkeypatch.setattr(up, "FOLLOW_S", 0.1)
    event = put(tmp_path, outcome=ESCALATED)
    states = []
    uploader = start()
    uploader.on_state = lambda event_id, report, state: states.append(state)
    uploader.follow(event)
    uploader.wake()
    wait_for(lambda: states.count("escalated") >= 3)
    first = shown(event)
    assert client.post(f"/v1/incidents/{event}/handle", headers=home[0]).status_code < 300
    wait_for(lambda: "handled" in states)
    time.sleep(0.15)
    count = len(answers.asked)
    time.sleep(0.4)
    assert len(answers.asked) == count and states.count("handled") == 1
    assert shown(event)["escalated_at"] == first["escalated_at"]  # repeating changed nothing


def test_following_ends_after_the_time_limit(tmp_path, start, answers, monkeypatch):
    monkeypatch.setattr(up, "FOLLOW_S", 0.05)
    monkeypatch.setattr(up, "FOLLOW_MAX_S", 0.4)
    event = put(tmp_path, outcome=ESCALATED)
    uploader = start()
    uploader.follow(event)
    uploader.wake()
    asked = ("PUT", f"/device/incidents/{event}")
    time.sleep(0.7)
    count = answers.asked.count(asked)
    assert count >= 3
    time.sleep(0.3)
    assert answers.asked.count(asked) == count


@pytest.mark.parametrize("code", [422, 500])
def test_following_a_fall_the_server_rejects_makes_no_busy_loop(tmp_path, start, answers, monkeypatch, code):
    monkeypatch.setattr(up, "_pause", lambda failures: 60)
    monkeypatch.setattr(up, "FOLLOW_S", 0.05)
    passes, real = [], up.Uploader._send_reports
    monkeypatch.setattr(up.Uploader, "_send_reports", lambda self, s: passes.append(1) or real(self, s))
    event = put(tmp_path, outcome=ESCALATED)
    answers.fake["PUT", event] = code
    uploader = start()
    uploader.follow(event)
    uploader.wake()
    time.sleep(1.0)
    assert len(passes) <= 5, f"{len(passes)} passes over the folder in 1 s"


def test_update_does_not_wait_for_a_hanging_disk(tmp_path, start, monkeypatch):
    real, stuck, release = Path.write_text, threading.Event(), threading.Event()

    def hang(self, *args, **kwargs):
        if self.name.endswith(".sent.new"):
            stuck.set()
            release.wait(3)
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", hang)
    put(tmp_path)
    uploader = start()
    assert stuck.wait(3)
    timer = threading.Timer(0.5, release.set)
    timer.start()
    begin = time.monotonic()
    uploader.update(str(uuid4()), **in_memory(**ESCALATED))  # the check-in thread calls this
    taken = time.monotonic() - begin
    timer.join()
    assert taken < 0.2, f"update() waited {taken:.2f} s for the disk"


def test_a_page_of_another_server_is_no_confirmation(tmp_path, start, shown, monkeypatch):
    event, real, wrong = put(tmp_path, outcome=ESCALATED), up.Uploader._request, [True]

    def request(self, session, method, path, *args, **kwargs):
        if wrong[0]:
            return SimpleNamespace(status_code=200, json=lambda: json.loads("<html>"))
        return real(self, session, method, path, *args, **kwargs)

    monkeypatch.setattr(up.Uploader, "_request", request)
    start()
    time.sleep(0.3)
    assert not (tmp_path / f"{event}.sent.json").exists()
    wrong[0] = False
    wait_for(lambda: shown(event)["state"] == "escalated")


def test_im_ok_stops_a_running_upload(tmp_path, start, shown, monkeypatch):
    event, read, uploader = put(tmp_path, outcome=ESCALATED), up._Clip.read, []
    (tmp_path / f"{event}.mp4").write_bytes(MP4 + bytes(3_000_000))
    sent = []

    def spy(self, size=-1):
        if len(sent) == 2:
            uploader[0].update(event, ok_at="2027-01-01T12:01:00Z")
        block = read(self, size)
        sent.append(len(block))
        return block

    monkeypatch.setattr(up._Clip, "read", spy)
    uploader.append(start())
    wait_for(lambda: shown(event).get("ok_at"))
    time.sleep(0.3)
    assert sum(sent) < 1_000_000 and shown(event)["has_clip"] is False
