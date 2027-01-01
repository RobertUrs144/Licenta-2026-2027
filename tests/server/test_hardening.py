"""One test for every finding of the security review."""

import asyncio
import threading
import time
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from conftest import ESCALATED, MP4, fall
from fastapi import HTTPException
from starlette.websockets import WebSocketDisconnect

import accounts
import admin
import app as server
import auth
import incidents
import live


def wait_for(condition, seconds=3):
    end = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < end, "did not happen in time"
        time.sleep(0.01)


# ---------- limits ----------


@pytest.mark.parametrize("path", ["/v1/sessions", "/v1/accounts", "/v1/pairings"])
def test_large_bodies_are_refused(client, path):
    body = b'{"username": "' + b"x" * server.MAX_BODY_BYTES + b'"}'
    assert client.post(path, content=body).status_code in (401, 413)
    chunks = (b"x" * 10_000 for _ in range(20))  # without a Content-Length
    assert client.post(path, content=chunks).status_code in (401, 413)


def test_the_limiter_keeps_no_keys_for_refused_attempts():
    limiter = auth.Limiter(lambda: 0.0)
    for i in range(50):
        try:
            limiter.attempt({("address",): 3, ("user", i): 5}, 60)
        except HTTPException as e:
            assert e.status_code == 429
    assert len(limiter._attempts) == 4


def test_the_limiter_forgets_the_oldest_keys(monkeypatch):
    monkeypatch.setattr(auth, "MAX_KEYS", 3)
    limiter = auth.Limiter(lambda: 0.0)
    for name in "abcad":
        limiter.attempt({(name,): 9}, 60)
    assert list(limiter._attempts) == [("c",), ("a",), ("d",)]


def test_parallel_guesses_do_not_pass_together(client, world, monkeypatch):
    world.user("ana")
    client.app.state.limiter = auth.Limiter()
    checked, barrier = [], threading.Barrier(10)
    monkeypatch.setattr(accounts, "password_matches", lambda *args: checked.append(1) or time.sleep(0.1))

    def guess():
        barrier.wait()
        client.post("/v1/sessions", json={"username": "ana", "password": "wrong guess"})

    threads = [threading.Thread(target=guess) for _ in range(10)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(checked) == 5


def test_correct_logins_are_not_counted(client, world):
    world.user("ana")
    client.app.state.limiter = auth.Limiter()
    for _ in range(25):
        body = {"username": "ana", "password": "correct horse"}
        assert client.post("/v1/sessions", json=body).status_code == 201
    assert client.app.state.limiter._attempts == {}


def test_too_many_password_checks_at_once_are_refused(monkeypatch):
    monkeypatch.setattr(auth, "_hash_places", threading.BoundedSemaphore(1))
    with auth._hash_slot(), pytest.raises(HTTPException) as refused:
        auth.hash_password("x")
    assert refused.value.status_code == 503
    assert auth.password_matches("x", auth.hash_password("x"))  # the place is free again


@pytest.mark.parametrize(
    "host, key",
    [
        ("192.0.2.7", "192.0.2.7"),
        ("2001:db8:1:2:3::9", "2001:db8:1:2::/64"),
        ("testclient", "testclient"),
    ],
)
def test_address_used_for_the_limits(host, key):
    assert accounts._address(SimpleNamespace(client=SimpleNamespace(host=host))) == key


def test_full_disk_refuses_clips_but_not_falls(client, home, monkeypatch):
    url = f"/v1/device/incidents/{uuid4()}"
    monkeypatch.setattr(incidents.shutil, "disk_usage", lambda path: SimpleNamespace(free=1))
    assert client.put(url, json=fall(**ESCALATED), headers=home.device).status_code == 200
    assert client.put(f"{url}/clip", content=MP4, headers=home.device).status_code == 507


def test_clip_in_tiny_pieces_is_accepted(client, home):
    url = f"/v1/device/incidents/{uuid4()}"
    client.put(url, json=fall(**ESCALATED), headers=home.device)
    headers = {**home.device, "Content-Length": str(len(MP4))}
    pieces = (MP4[i : i + 3] for i in range(0, len(MP4), 3))
    assert client.put(f"{url}/clip", content=pieces, headers=headers).status_code == 204


# ---------- alerts ----------


def test_an_alert_that_could_not_be_sent_is_repeated(client, home, db, monkeypatch, caplog):
    hub, incident = client.app.state.hub, str(uuid4())
    find = hub._linked_users

    def broken(device_id):
        raise psycopg.OperationalError("the database restarts")

    def alerted():
        return db.execute("SELECT alerted_at FROM incidents WHERE id = %s", (incident,)).fetchone()[
            "alerted_at"
        ]

    monkeypatch.setattr(hub, "_linked_users", broken)
    client.put(f"/v1/device/incidents/{incident}", json=fall(**ESCALATED), headers=home.device)
    wait_for(lambda: "could not be sent" in caplog.text)
    assert alerted() is None
    monkeypatch.setattr(hub, "_linked_users", find)
    with client.websocket_connect("/v1/signal", headers=home.ana) as ana:
        incidents.housekeeping(client.app.state)
        assert ana.receive_json()["incident"] == incident
    wait_for(alerted)


def test_reports_count_as_contact(client, home, clock):
    url = f"/v1/device/incidents/{uuid4()}"
    client.put(url, json=fall(), headers=home.device)
    assert client.get("/v1/devices", headers=home.ana).json()[0]["last_seen_at"] is not None


# ---------- connections ----------


@pytest.mark.parametrize("how", ["rotate-key", "delete-device", "reset-password", "expired"])
def test_logins_withdrawn_outside_the_api_close_the_connection(client, home, db, clock, how):
    headers = home.ana if how in ("reset-password", "expired") else home.device
    with client.websocket_connect("/v1/signal", headers=headers) as connection:
        incidents.housekeeping(client.app.state)  # still valid: stays open
        connection.send_text("?")
        assert connection.receive_json()["code"] == "bad_message"
        if how == "expired":
            db.execute("UPDATE sessions SET expires_at = %s", (clock(),))
        elif how == "reset-password":
            admin.reset_password(db, "ana")
        else:
            {"rotate-key": admin.rotate_key, "delete-device": admin.delete_device}[how](db, home.id)
        incidents.housekeeping(client.app.state)
        with pytest.raises(WebSocketDisconnect) as closed:
            connection.receive_json()
        assert closed.value.code == live.REVOKED


def test_an_offer_without_an_answer_ends(client, home, monkeypatch):
    monkeypatch.setattr(live, "RING_S", 0.05)
    call = str(uuid4())
    offer = {"type": "offer", "call": call, "device": home.id, "transport": "ws"}
    with (
        client.websocket_connect("/v1/signal", headers=home.device) as device,
        client.websocket_connect("/v1/signal", headers=home.ana) as ana,
    ):
        ana.send_json(offer)
        assert device.receive_json()["type"] == "offer"
        ended = {"type": "hangup", "call": call, "reason": "no_answer"}
        assert ana.receive_json() == ended == device.receive_json()
        # An answered call goes on.
        ana.send_json({**offer, "call": str(uuid4())})
        second = device.receive_json()["call"]
        device.send_json({"type": "answer", "call": second})
        assert ana.receive_json()["type"] == "answer"
        time.sleep(0.15)
        ana.send_text("?")
        assert ana.receive_json()["code"] == "bad_message"


class Socket:
    def __init__(self):
        self.closed = []

    async def send_text(self, text):
        pass

    async def close(self, code):
        self.closed.append(code)


def test_connections_per_caregiver_are_limited():
    async def run():
        hub, user = live.Hub(None, None), uuid4()
        made = [live.Connection(Socket(), user, "x", f"s{i}") for i in range(live.MAX_CONNECTIONS + 1)]
        for connection in made:
            await hub.join(connection)
        return hub, made

    hub, made = asyncio.run(run())
    assert hub._users == made[1:] and made[0].socket.closed == [live.REPLACED]


def test_the_newest_connection_of_a_device_wins():
    async def run():
        hub, device = live.Hub(None, None), uuid4()
        made = [live.Connection(Socket(), device, "x", None, "k") for _ in range(3)]
        await asyncio.gather(*(hub.join(c) for c in made))
        return hub, device, made

    hub, device, made = asyncio.run(run())
    assert hub._devices == {device: made[-1]}
    assert [c.socket.closed for c in made] == [[live.REPLACED], [live.REPLACED], []]


def test_start_settings_keep_no_addresses_and_no_compression(monkeypatch, tmp_path):
    seen = {}
    monkeypatch.setenv("SERVER_CLIPS", str(tmp_path))
    monkeypatch.setattr(server.uvicorn, "run", lambda app, **options: seen.update(options))
    server.main()
    assert seen["host"] == "127.0.0.1" and seen["access_log"] is False and seen["log_level"] == "warning"
    assert seen["ws_per_message_deflate"] is False and seen["ws_max_size"] == live.MAX_MESSAGE
    assert "workers" not in seen


# ---------- rules decided after the review ----------


def test_im_ok_after_the_upload_deletes_the_clip_at_once(client, home):
    incident = str(uuid4())
    url = f"/v1/device/incidents/{incident}"
    client.put(url, json=fall(**ESCALATED), headers=home.device)
    client.put(f"{url}/clip", content=MP4, headers=home.device)
    shown = f"/v1/incidents/{incident}"
    assert client.get(f"{shown}/clip", headers=home.ana).status_code == 200
    ok = fall(**ESCALATED, ok_at="2027-01-01T12:01:00Z")
    assert client.put(url, json=ok, headers=home.device).json() == {"state": "escalated"}
    assert list(client.app.state.clips.iterdir()) == []
    assert client.get(f"{shown}/clip", headers=home.ana).status_code == 410
    assert client.get(shown, headers=home.ana).json()["has_clip"] is False
    assert client.put(f"{url}/clip", content=MP4, headers=home.device).status_code == 410


def test_strangers_get_no_relay(client, world, home):
    eve = world.user("eve")
    answer = client.get("/v1/turn-credentials", headers=eve)
    assert answer.status_code == 403 and "credential" not in answer.text
    assert client.get("/v1/turn-credentials", headers=home.ana).status_code == 200
