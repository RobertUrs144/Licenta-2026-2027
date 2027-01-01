"""Incident states, the periodic job, clips."""

import asyncio
import errno
import os
import stat
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from conftest import ESCALATED, MP4, OK, fall
from fastapi.testclient import TestClient

import incidents
from incidents import housekeeping


class Incident:
    def __init__(self, client, home, incident_id=None):
        self.client, self.home, self.id = client, home, str(incident_id or uuid4())
        self.url = f"/v1/incidents/{self.id}"
        self.edge = f"/v1/device/incidents/{self.id}"

    def report(self, **times):
        return self.client.put(self.edge, json=fall(**times), headers=self.home.device)

    def upload(self, data=MP4):
        return self.client.put(f"{self.edge}/clip", content=data, headers=self.home.device)

    def act(self, action, who=None):
        return self.client.post(f"{self.url}/{action}", headers=who or self.home.ana)

    def shown(self):
        return self.client.get(self.url, headers=self.home.ana).json()

    def clip(self):
        return self.client.get(f"{self.url}/clip", headers=self.home.ana)


@pytest.fixture
def incident(client, home):
    return Incident(client, home)


@pytest.fixture
def alerts(client, monkeypatch):
    """What the hub was asked to tell: ("alert" or "changed", device, incident)."""
    seen, hub = [], client.app.state.hub

    def alert(device, incident):
        seen.append(("alert", str(device), incident and str(incident)))
        hub._mark_alerted(device, incident)  # as after a successful alert

    monkeypatch.setattr(hub, "alert", alert)
    monkeypatch.setattr(hub, "changed", lambda d, i=None: seen.append(("changed", str(d), i and str(i))))
    return seen


def files(client):
    return sorted(p.name for p in client.app.state.clips.iterdir())


# ---------- states ----------

# messages in the order they arrive -> state, number of alerts
SEQUENCES = [
    ([{}], "detected", 0),
    ([{}, {}], "detected", 0),
    ([ESCALATED], "escalated", 1),
    ([{}, ESCALATED, ESCALATED, {}], "escalated", 1),
    ([ESCALATED, {}], "escalated", 1),
    ([OK], "dismissed", 0),
    ([{}, OK, OK, {}], "dismissed", 0),
    ([OK, {}], "dismissed", 0),
    ([ESCALATED, {**ESCALATED, **OK}], "escalated", 1),
    ([{**ESCALATED, **OK}, ESCALATED, {}], "escalated", 1),
]


@pytest.mark.parametrize("messages,state,count", SEQUENCES, ids=str)
def test_repeated_and_reordered_messages(incident, alerts, messages, state, count):
    for times in messages:
        assert incident.report(**times).status_code == 200
    shown = incident.shown()
    assert shown["state"] == state
    assert [a[0] for a in alerts].count("alert") == count
    for key in ("escalated_at", "ok_at"):
        assert bool(shown[key]) == any(key in times for times in messages)


def test_known_times_never_change(incident):
    incident.report(**ESCALATED)
    first = incident.shown()
    later = "2028-01-01T00:00:00Z"
    incident.report(fall_at=later, detected_at=later, escalated_at=later)
    assert incident.shown() == first
    incident.report(**ESCALATED, **OK)
    incident.report(**ESCALATED, ok_at="2028-01-01T00:00:00Z")
    assert datetime.fromisoformat(incident.shown()["ok_at"]) == datetime.fromisoformat(OK["ok_at"])


@pytest.mark.parametrize(
    "start,action,status,end",
    [
        ("detected", "handle", 409, "detected"),
        ("detected", "close", 409, "detected"),
        ("dismissed", "handle", 409, "dismissed"),
        ("dismissed", "close", 409, "dismissed"),
        ("escalated", "handle", 200, "handled"),
        ("escalated", "close", 409, "escalated"),
        ("handled", "handle", 200, "handled"),  # the same person presses again
        ("handled", "close", 200, "closed"),
        ("closed", "handle", 409, "closed"),
        ("closed", "close", 200, "closed"),
    ],
)
def test_state_changes(incident, clock, start, action, status, end):
    incident.report(**{"dismissed": OK, "detected": {}}.get(start, ESCALATED))
    for done, step in (("handled", "handle"), ("closed", "close")):
        if start in (done, "closed"):
            assert incident.act(step).status_code == 200
    before = incident.shown()
    clock.forward(minutes=1)
    assert incident.act(action).status_code == status
    after = incident.shown()
    assert after["state"] == end
    if start == end:  # nothing is rewritten by a refused or repeated press
        assert after == before


def test_a_second_caregiver_is_refused_after_the_first(incident, home):
    incident.report(**ESCALATED)
    assert incident.act("handle", home.ben).json()["handled_by"] == "Ben"
    assert incident.act("handle", home.ana).status_code == 409
    assert incident.act("close", home.ana).json()["closed_by"] == "Ana"
    assert incident.act("close", home.ben).status_code == 409


@pytest.mark.parametrize("action", ["handle", "close"])
def test_two_caregivers_at_the_same_moment(client, home, action):
    for _ in range(5):
        incident = Incident(client, home)
        incident.report(**ESCALATED)
        if action == "close":
            incident.act("handle")
        barrier = threading.Barrier(2)

        def press(who, incident=incident, barrier=barrier):
            barrier.wait(5)
            return incident.act(action, who).status_code

        with ThreadPoolExecutor(2) as pool:
            assert sorted(pool.map(press, (home.ana, home.ben))) == [200, 409]


def test_a_late_im_ok_is_shown_and_does_not_close(incident, alerts):
    incident.report(**ESCALATED)
    incident.report(**ESCALATED, **OK)
    assert (incident.shown()["state"], bool(incident.shown()["ok_at"])) == ("escalated", True)
    assert [a[0] for a in alerts] == ["alert", "changed"]
    assert incident.act("handle").status_code == 200


def test_another_device_cannot_write_an_incident(world, client, incident):
    incident.report()
    _, other, _ = world.device("Other")
    assert client.put(incident.edge, json=fall(**ESCALATED), headers=other).status_code == 404
    assert incident.shown()["state"] == "detected"


@pytest.mark.parametrize(
    "change",
    [
        {"schema": 2},
        {"type": "fire"},
        {"fall_at": "2027-01-01T12:00:00"},  # no time zone
        {"fall_at": None},
        {"detected_at": "yesterday"},
        {"state": "closed"},
    ],
    ids=str,
)
def test_bad_reports_are_refused(incident, client, home, change):
    assert client.put(incident.edge, json={**fall(), **change}, headers=home.device).status_code == 422
    assert client.get(incident.url, headers=home.ana).status_code == 404


# ---------- the periodic job ----------


def test_a_silent_fall_is_escalated_exactly_at_60_s_and_alerts_once(incident, clock, alerts, client):
    incident.report()
    clock.forward(seconds=59, microseconds=999_999)
    housekeeping(client.app.state)
    assert (incident.shown()["state"], alerts) == ("detected", [])
    clock.forward(microseconds=1)
    housekeeping(client.app.state)
    housekeeping(client.app.state)
    assert incident.shown()["state"] == "escalated"
    assert alerts == [("alert", incident.home.id, incident.id)]
    incident.report(**OK)  # the device comes back with its "I'm OK"
    assert (incident.shown()["state"], incident.shown()["escalated_at"]) == ("escalated", None)
    assert incident.upload().status_code == 409


def test_offline_after_5_minutes_is_told_once_and_again_after_a_contact(client, clock, home, alerts):
    state = client.app.state

    def beat():
        assert client.post("/v1/device/heartbeat", headers=home.device).status_code == 204

    def online():
        return client.get("/v1/devices", headers=home.ana).json()[0]["online"]

    def run(**forward):
        clock.forward(**forward)
        alerts.clear()
        housekeeping(state)
        return [a for a in alerts if a[0] == "alert"]

    assert online() is False
    clock.forward(minutes=10)
    beat()
    assert run(minutes=4, seconds=59) == []
    assert online() is True
    assert run(seconds=1) == [("alert", home.id, None)]
    assert online() is False
    assert run(minutes=10) == []
    alerts.clear()
    beat()
    assert alerts == [("changed", home.id, None)]  # the app loads it again: online
    assert run(minutes=5) == [("alert", home.id, None)]


def test_after_a_server_start_devices_get_time_to_report(client, clock, home, alerts, db):
    client.post("/v1/device/heartbeat", headers=home.device)
    clock.forward(hours=1)
    client.app.state.started_at = clock()  # the server was down for an hour
    alerts.clear()
    clock.forward(minutes=4, seconds=59)
    housekeeping(client.app.state)
    assert alerts == []
    clock.forward(seconds=1)
    housekeeping(client.app.state)
    assert alerts == [("alert", home.id, None)]


def test_the_job_keeps_running_after_a_failure(app, monkeypatch):
    import app as server

    calls = threading.Event()
    seen = []

    def broken(state):
        seen.append(1)
        if len(seen) >= 3:
            calls.set()
        raise OSError("disk")

    monkeypatch.setattr(server, "JOB_INTERVAL_S", 0.01)
    monkeypatch.setattr(incidents, "housekeeping", broken)
    with TestClient(app):
        assert calls.wait(3)


# ---------- the list ----------


def test_list_order_before_limit_and_device(world, client, home):
    for minute in (2, 1, 3):
        assert Incident(client, home).report(detected_at=f"2027-01-01T12:0{minute}:00Z").status_code == 200
    other_id, other, code = world.device("Other")
    world.pair(home.ana, code)
    elsewhere = Incident(client, home)
    client.put(elsewhere.edge, json=fall(detected_at="2027-01-01T11:00:00Z"), headers=other)

    def listed(who=home.ana, **params):
        answer = client.get("/v1/incidents", params=params, headers=who)
        assert answer.status_code == 200, answer.text
        when = (datetime.fromisoformat(i["detected_at"]).astimezone(UTC) for i in answer.json())
        return [f"{w:%H:%M}" for w in when]

    assert listed() == ["12:03", "12:02", "12:01", "11:00"]
    assert listed(limit=2) == ["12:03", "12:02"]
    assert listed(limit=2, before="2027-01-01T12:02:00Z") == ["12:01", "11:00"]
    assert listed(device=other_id) == ["11:00"]
    assert listed(home.ben) == ["12:03", "12:02", "12:01"]


@pytest.mark.parametrize(
    "params", [{"limit": 0}, {"limit": 201}, {"before": "2027-01-01"}, {"device": "x"}], ids=str
)
def test_bad_list_parameters(client, home, params):
    assert client.get("/v1/incidents", params=params, headers=home.ana).status_code == 422


# ---------- clips ----------


@pytest.mark.parametrize(
    "times,status", [({}, 409), (OK, 409), ({**ESCALATED, **OK}, 409), (ESCALATED, 204)], ids=str
)
def test_when_a_clip_may_leave_the_home(client, incident, times, status):
    incident.report(**times)
    assert incident.upload().status_code == status
    assert files(client) == ([f"{incident.id}.mp4"] if status == 204 else [])
    assert incident.shown()["has_clip"] is (status == 204)


def test_upload_is_repeatable_and_private(client, incident):
    incident.report(**ESCALATED)
    assert incident.clip().status_code == 404
    assert incident.upload().status_code == 204
    assert incident.upload(MP4 + b"different").status_code == 204
    answer = incident.clip()
    assert (answer.content, answer.headers["content-type"], answer.headers["cache-control"]) == (
        MP4,
        "video/mp4",
        "no-store",
    )
    folder = client.app.state.clips
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700
    assert stat.S_IMODE((folder / f"{incident.id}.mp4").stat().st_mode) == 0o600


def test_size_limit(client, incident, monkeypatch):
    monkeypatch.setattr(incidents, "MAX_CLIP_BYTES", len(MP4))
    incident.report(**ESCALATED)
    assert incident.upload(MP4 + b"x").status_code == 413
    assert files(client) == []
    assert incident.upload(MP4).status_code == 204


@pytest.mark.parametrize("data", [b"", b"ftyp", b"x" * 100], ids=["empty", "short", "not mp4"])
def test_not_an_mp4(client, incident, data):
    incident.report(**ESCALATED)
    assert incident.upload(data).status_code == 400
    assert files(client) == []


def raw_upload(client, incident, headers, messages):
    """An upload as the network may deliver it, which the test client cannot produce."""
    queue, sent = list(messages), []
    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "PUT", "scheme": "http",
        "path": f"{incident.edge}/clip", "raw_path": f"{incident.edge}/clip".encode(), "query_string": b"",
        "root_path": "", "client": ("test", 1), "server": ("test", 80),
        "headers": [(k.lower().encode(), v.encode()) for k, v in {**incident.home.device, **headers}.items()],
    }  # fmt: skip

    async def receive():
        return queue.pop(0) if queue else {"type": "http.disconnect"}

    async def send(message):
        sent.append(message)

    async def run():
        try:
            await client.app(scope, receive, send)
        except Exception:  # a lost connection ends the request with an exception
            pass

    client.portal.call(run)
    return next((m["status"] for m in sent if m["type"] == "http.response.start"), None)


def body(data, more=False):
    return {"type": "http.request", "body": data, "more_body": more}


@pytest.mark.parametrize(
    "headers,messages,status",
    [
        ({}, [body(MP4)], 411),
        ({"Content-Length": "-1"}, [body(MP4)], 411),
        ({"Content-Length": "abc"}, [body(MP4)], 411),
        ({"Content-Length": str(len(MP4) + 1)}, [body(MP4)], 400),  # shorter than announced
        ({"Content-Length": "100"}, [body(MP4)], 400),  # longer than announced
        ({"Content-Length": str(10**9)}, [body(MP4)], 413),
    ],
    ids=["missing", "negative", "text", "shorter", "longer", "huge"],
)
def test_wrong_length(client, incident, headers, messages, status):
    incident.report(**ESCALATED)
    assert raw_upload(client, incident, headers, messages) == status
    assert files(client) == []
    assert incident.upload().status_code == 204


def test_a_lost_network_during_the_upload_leaves_no_file(client, incident):
    incident.report(**ESCALATED)
    headers = {"Content-Length": str(len(MP4))}
    raw_upload(client, incident, headers, [body(MP4[:100], more=True), {"type": "http.disconnect"}])
    assert files(client) == []
    assert incident.shown()["has_clip"] is False
    assert incident.upload().status_code == 204


def test_a_full_disk_leaves_no_file_and_the_upload_can_be_repeated(client, incident, monkeypatch):
    incident.report(**ESCALATED)

    def full(_):
        raise OSError(errno.ENOSPC, "No space left on device")

    with monkeypatch.context() as patch:
        patch.setattr(os, "fsync", full)
        with pytest.raises(OSError):  # the test client passes server errors on; a caller gets 500
            incident.upload()
    assert files(client) == []
    assert incident.shown()["has_clip"] is False
    assert incident.upload().status_code == 204


def test_im_ok_arriving_during_the_upload(client, incident):
    incident.report(**ESCALATED)
    queue = [body(MP4[:100], more=True), body(MP4[100:])]

    # The second part is only delivered after the "I'm OK" has been accepted.
    sent, scope_headers = [], {**incident.home.device, "Content-Length": str(len(MP4))}
    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "PUT", "scheme": "http",
        "path": f"{incident.edge}/clip", "raw_path": f"{incident.edge}/clip".encode(), "query_string": b"",
        "root_path": "", "client": ("test", 1), "server": ("test", 80),
        "headers": [(k.lower().encode(), v.encode()) for k, v in scope_headers.items()],
    }  # fmt: skip
    first_read, go_on = threading.Event(), threading.Event()

    async def receive():
        if len(queue) == 1:
            first_read.set()
            await asyncio.to_thread(go_on.wait, 5)
        return queue.pop(0)

    async def send(message):
        sent.append(message)

    async def run():
        await client.app(scope, receive, send)

    upload = client.portal.start_task_soon(run)
    assert first_read.wait(5)
    assert incident.report(**ESCALATED, **OK).status_code == 200
    go_on.set()
    upload.result(5)
    assert [m["status"] for m in sent if m["type"] == "http.response.start"] == [409]
    assert files(client) == []
    assert incident.shown()["has_clip"] is False


def test_the_clip_is_kept_exactly_7_days_and_the_event_stays(client, incident, clock):
    incident.report(**ESCALATED)
    incident.upload()
    clock.forward(days=7, microseconds=-1)
    housekeeping(client.app.state)
    assert incident.clip().status_code == 200
    clock.forward(microseconds=1)
    housekeeping(client.app.state)
    housekeeping(client.app.state)
    assert files(client) == []
    assert (incident.clip().status_code, incident.upload().status_code) == (410, 410)
    # The session is 7 days old and still valid.
    assert (incident.shown()["state"], incident.shown()["has_clip"]) == ("escalated", False)


def test_only_old_orphan_files_are_deleted(client, incident):
    incident.report(**ESCALATED)
    incident.upload()
    folder = client.app.state.clips
    old, new = time.time() - incidents.LEFTOVER_S - 60, time.time() - 60
    ages = {f"{uuid4()}.mp4": old, "a.part": old, "b.part": new, f"{incident.id}.mp4": old}
    for name, when in ages.items():
        if not (folder / name).exists():
            (folder / name).write_bytes(MP4)
        os.utime(folder / name, (when, when))
    housekeeping(client.app.state)
    assert files(client) == sorted([f"{incident.id}.mp4", "b.part"])


def test_a_file_that_cannot_be_deleted_is_tried_again(client, incident, clock, monkeypatch, caplog):
    incident.report(**ESCALATED)
    incident.upload()
    clock.forward(days=7)
    with monkeypatch.context() as patch:

        def denied(*a, **k):
            raise PermissionError("read-only")

        patch.setattr(type(client.app.state.clips), "unlink", denied)
        housekeeping(client.app.state)
    assert "could not be deleted" in caplog.text
    assert files(client) == [f"{incident.id}.mp4"]
    assert incident.clip().status_code == 410  # refused although the file is still there
    housekeeping(client.app.state)
    assert files(client) == []


@pytest.mark.parametrize("path", ["..%2F..%2Fetc%2Fpasswd", "..", "x.mp4"])
def test_paths_cannot_leave_the_clip_folder(client, home, path):
    for url, who, method in (
        (f"/v1/incidents/{path}/clip", home.ana, "GET"),
        (f"/v1/device/incidents/{path}/clip", home.device, "PUT"),
    ):
        content = MP4 if method == "PUT" else None
        assert client.request(method, url, content=content, headers=who).status_code in (404, 405, 422)
    assert files(client) == []
