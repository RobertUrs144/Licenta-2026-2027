"""Call setup over the WebSocket, withdrawn access, bad clients, TURN login."""

import asyncio
import base64
import hashlib
import hmac
import time
from contextlib import contextmanager
from uuid import UUID, uuid4

import pytest
from conftest import ESCALATED, START, fall
from starlette.websockets import WebSocketDisconnect

import live


@contextmanager
def socket(client, headers):
    with client.websocket_connect("/v1/signal", headers=headers) as ws:
        ready(ws)
        yield ws


def ready(ws):
    """The error for this comes after everything sent before, and shows that nothing else is waiting."""
    ws.send_text("?")
    assert ws.receive_json() == {"type": "error", "code": "bad_message", "call": None}


def closed_with(ws):
    with pytest.raises(WebSocketDisconnect) as closed:
        ws.receive_json()
    return closed.value.code


def offer(device_id, call=None, transport="webrtc"):
    message = {"type": "offer", "call": call or str(uuid4()), "device": device_id, "transport": transport}
    return {**message, "sdp": "v=0"} if transport == "webrtc" else message


def start_call(caregiver, device, device_id, transport="webrtc"):
    message = offer(device_id, transport=transport)
    caregiver.send_json(message)
    assert device.receive_json()["call"] == message["call"]
    return message["call"]


def hangup(call, reason="ended"):
    return {"type": "hangup", "call": call, "reason": reason}


@pytest.mark.parametrize("transport", ["webrtc", "ws", "file"])
@pytest.mark.parametrize("ends", ["caregiver", "device"])
def test_offer_answer_hangup(client, home, transport, ends):
    with socket(client, home.device) as device, socket(client, home.ana) as ana:
        message = offer(home.id, transport=transport)
        ana.send_json(message)
        got = device.receive_json()
        expected = {k: v for k, v in message.items() if k != "device"}
        assert got == {"sdp": None, **expected, "from": "Ana"}
        answer = {"type": "answer", "call": message["call"]}
        answer["sdp"] = "v=1" if transport == "webrtc" else None
        device.send_json(answer)
        assert ana.receive_json() == answer
        first, second = (ana, device) if ends == "caregiver" else (device, ana)
        first.send_json({"type": "hangup", "call": message["call"]})
        assert second.receive_json() == hangup(message["call"])
        first.send_json({"type": "hangup", "call": message["call"]})  # pressed twice
        assert first.receive_json()["code"] == "no_such_call"
        start_call(ana, device, home.id, transport)  # the device is free again


def test_one_call_per_device_and_strangers_cannot_join(world, client, home):
    eve = world.user("eve")
    with socket(client, home.device) as device, socket(client, home.ana) as ana:
        call = start_call(ana, device, home.id)
        with socket(client, home.ben) as ben, socket(client, eve) as stranger:
            ben.send_json(offer(home.id))
            assert ben.receive_json()["code"] == "busy"
            ana.send_json(offer(home.id))  # the button pressed again
            assert ana.receive_json()["code"] == "busy"
            for who in (ben, stranger):
                who.send_json(hangup(call))
                assert who.receive_json()["code"] == "no_such_call"
            for target in (home.id, str(uuid4())):  # not linked looks like not existing
                stranger.send_json(offer(target))
                assert stranger.receive_json()["code"] == "not_linked"
        ready(device)
        ready(ana)


def test_device_offline(client, home):
    with socket(client, home.ana) as ana:
        with socket(client, home.device):
            pass
        ana.send_json(offer(home.id))
        assert ana.receive_json()["code"] == "device_offline"


@pytest.mark.parametrize("lost", ["caregiver", "device"])
def test_a_lost_connection_ends_the_call_for_the_other_side(client, home, lost):
    first = socket(client, home.ana if lost == "caregiver" else home.device)
    second = socket(client, home.device if lost == "caregiver" else home.ana)
    with second as stays:
        with first as goes:
            ana, device = (goes, stays) if lost == "caregiver" else (stays, goes)
            call = start_call(ana, device, home.id)
        assert stays.receive_json() == hangup(call, "disconnected")


def test_a_device_that_connects_again_replaces_the_old_connection(client, home):
    with socket(client, home.device) as old, socket(client, home.ana) as ana:
        call = start_call(ana, old, home.id)
        with socket(client, home.device) as new:
            assert closed_with(old) == 4409
            assert ana.receive_json() == hangup(call, "disconnected")
            start_call(ana, new, home.id)


@pytest.mark.parametrize("how", ["logout", "password change", "account deletion", "removed by the owner"])
def test_withdrawn_access_ends_the_call(client, home, how):
    me = client.get("/v1/me", headers=home.ben).json()["id"]
    second = client.post("/v1/sessions", json={"username": "ben", "password": "correct horse"}).json()
    other = {"Authorization": f"Bearer {second['token']}"}
    with socket(client, home.device) as device, socket(client, home.ben) as ben, socket(client, other) as tab:
        call = start_call(ben, device, home.id)
        if how == "logout":
            answer = client.delete("/v1/sessions/current", headers=home.ben)
        elif how == "password change":  # made in the other session: the calling one ends
            body = {"old": "correct horse", "new": "another horse!"}
            answer = client.put("/v1/me/password", json=body, headers=other)
        elif how == "account deletion":
            answer = client.post("/v1/me/deletion", json={"password": "correct horse"}, headers=other)
        else:
            answer = client.delete(f"/v1/devices/{home.id}/caregivers/{me}", headers=home.ana)
        assert answer.status_code == 204
        if how == "removed by the owner":
            reason = hangup(call, "access_withdrawn")
            assert (ben.receive_json(), device.receive_json()) == (reason, reason)
            client.put(f"/v1/device/incidents/{uuid4()}", json=fall(**ESCALATED), headers=home.device)
            ready(ben)  # no more news about this device
            ben.send_json(offer(home.id))
            assert ben.receive_json()["code"] == "not_linked"
        else:
            assert closed_with(ben) == 4401
            assert device.receive_json() == hangup(call, "disconnected")
            if how == "account deletion":
                assert closed_with(tab) == 4401
            else:
                ready(tab)


def test_removed_while_the_offer_is_being_checked(client, home, monkeypatch):
    """The link check and the start of the call are two steps; the removal falls between them."""
    hub = client.app.state.hub
    me = UUID(client.get("/v1/me", headers=home.ben).json()["id"])
    check = hub._linked_users

    def removed_just_after(device_id):
        linked = check(device_id)
        monkeypatch.setattr(hub, "_linked_users", check)
        answer = client.delete(f"/v1/devices/{home.id}/caregivers/{me}", headers=home.ana)
        assert answer.status_code == 204
        time.sleep(0.05)
        return linked

    with socket(client, home.device) as device, socket(client, home.ben) as ben:
        monkeypatch.setattr(hub, "_linked_users", removed_just_after)
        ben.send_json(offer(home.id))
        assert ben.receive_json()["code"] == "not_linked"
        device.send_text("?")
        assert device.receive_json()["type"] == "error", "the removed caregiver's call reached the device"


def test_news_goes_only_to_linked_caregivers(world, client, home):
    eve = world.user("eve")
    incident = str(uuid4())
    with socket(client, home.ana) as ana, socket(client, eve) as stranger, socket(client, home.device) as dev:
        client.put(f"/v1/device/incidents/{incident}", json=fall(**ESCALATED), headers=home.device)
        assert ana.receive_json() == {"type": "changed", "device": home.id, "incident": incident}
        ready(stranger)
        ready(dev)


OWN_CALL = "the id of the running call"


@pytest.mark.parametrize(
    "sender,message,code",
    [
        ("ana", "not json", "bad_message"),
        ("ana", "[]", "bad_message"),
        ("ana", "[" * 60_000, "bad_message"),
        ("ana", {"type": "shout"}, "bad_message"),
        ("ana", {**offer(str(uuid4())), "from": "Police"}, "bad_message"),
        ("ana", {**offer(str(uuid4())), "sdp": None}, "bad_message"),
        ("ana", {**offer(str(uuid4()), transport="ws"), "sdp": "v=0"}, "bad_message"),
        ("ana", {**offer(str(uuid4())), "transport": "pigeon"}, "bad_message"),
        ("ana", {"type": "hangup", "call": OWN_CALL, "reason": "x" * 65}, "bad_message"),
        ("ana", {"type": "answer", "call": OWN_CALL}, "bad_message"),
        ("device", offer(str(uuid4())), "bad_message"),
        ("device", {"type": "answer", "call": str(uuid4())}, "no_such_call"),
    ],
    ids=lambda v: str(v)[:40],
)
def test_bad_messages_are_answered_and_change_nothing(client, home, sender, message, code):
    with socket(client, home.device) as device, socket(client, home.ana) as ana:
        call = start_call(ana, device, home.id)
        who = device if sender == "device" else ana
        if isinstance(message, str):
            who.send_text(message)
        else:
            who.send_json({**message, "call": call} if message.get("call") == OWN_CALL else message)
        got = who.receive_json()
        assert (got["type"], got["code"]) == ("error", code)
        ana.send_json(hangup(call))  # the call is still there
        assert device.receive_json() == hangup(call)


@pytest.mark.parametrize("kind,code", [("oversized", 1009), ("binary", 1000)])
def test_connections_closed_for_bad_data(client, home, kind, code):
    with socket(client, home.device) as device, socket(client, home.ana) as ana:
        call = start_call(ana, device, home.id)
        if kind == "binary":
            ana.send_bytes(b"\x00\x01")
        else:
            ana.send_text("x" * (live.MAX_MESSAGE + 1))
        assert closed_with(ana) == code
        assert device.receive_json() == hangup(call, "disconnected")


class Stuck:
    """A socket whose reader has stopped."""

    def __init__(self):
        self.closed = []

    async def send_text(self, text):
        await asyncio.sleep(60)

    async def close(self, code):
        self.closed.append(code)
        await asyncio.sleep(60)  # nor does it answer the close


def test_a_client_that_does_not_read_is_disconnected(monkeypatch):
    monkeypatch.setattr(live, "SEND_LIMIT_S", 0.05)
    stuck = Stuck()
    connection = live.Connection(stuck, uuid4(), "x", None)
    asyncio.run(asyncio.wait_for(live.Hub(None, None).send(connection, {"type": "changed"}), 1))
    assert stuck.closed == [1011]


def test_a_refused_login_is_not_accepted(client):
    for headers in ({}, {"Authorization": "Bearer u_wrong"}, {"Authorization": "Bearer d_wrong"}):
        with pytest.raises(WebSocketDisconnect) as refused:
            with client.websocket_connect("/v1/signal", headers=headers):
                pass
        assert refused.value.code == 4401


@pytest.mark.parametrize("who", ["ana", "device"])
def test_turn_credentials(client, home, who):
    headers = getattr(home, who)
    got = client.get("/v1/turn-credentials", headers=headers).json()
    expiry, caller = got["username"].split(":")
    assert int(expiry) == int(START.timestamp()) + 3600 == int(START.timestamp()) + got["ttl"]
    if who == "ana":
        assert caller == client.get("/v1/me", headers=headers).json()["id"]
    else:
        assert caller == home.id
    # What coturn computes with "use-auth-secret".
    expected = hmac.new(b"turn-test", got["username"].encode(), hashlib.sha1).digest()
    assert got["credential"] == base64.b64encode(expected).decode()
    assert got["urls"] == ["turn:example.org:3478"]


def test_turn_without_a_secret(client, home):
    from dataclasses import replace

    client.app.state.settings = replace(client.app.state.settings, turn_secret=None)
    assert client.get("/v1/turn-credentials", headers=home.ana).status_code == 503
