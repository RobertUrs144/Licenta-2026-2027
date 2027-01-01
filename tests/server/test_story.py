"""One fall from the device to the closed incident, over the real interface and a real database."""

from uuid import uuid4

from conftest import MP4, fall

from incidents import housekeeping


def test_a_fall_from_the_device_to_the_closed_incident(world, client, clock):
    device_id, device, code = world.device()
    ana, ben, eve = world.user("ana"), world.user("ben"), world.user("eve")
    assert world.pair(ana, code)["is_owner"] is True
    assert world.pair(ben, world.invite(ana, device_id))["is_owner"] is False

    url = f"/v1/device/incidents/{uuid4()}"
    assert client.put(url, json=fall(), headers=device).json() == {"state": "detected"}
    assert client.put(f"{url}/clip", content=MP4, headers=device).status_code == 409  # not escalated yet
    escalated = fall(escalated_at="2027-01-01T12:00:17Z")
    with client.websocket_connect("/v1/signal", headers=ben) as news:
        assert client.put(url, json=escalated, headers=device).json() == {"state": "escalated"}
        assert news.receive_json()["device"] == device_id
    assert client.put(f"{url}/clip", content=MP4, headers=device).status_code == 204

    incident = url.replace("/device", "")
    assert client.get(incident, headers=eve).status_code == 404
    assert client.get(f"{incident}/clip", headers=ben).content == MP4
    assert client.post(f"{incident}/handle", headers=ben).json()["handled_by"] == "Ben"
    assert client.post(f"{incident}/handle", headers=ana).status_code == 409
    assert client.post(f"{incident}/close", headers=ana).json()["state"] == "closed"
    assert [i["state"] for i in client.get("/v1/incidents", headers=ana).json()] == ["closed"]

    clock.forward(days=7)
    housekeeping(client.app.state)
    assert client.get(f"{incident}/clip", headers=ben).status_code == 410
    assert list(client.app.state.clips.iterdir()) == []


def test_im_ok_keeps_the_video_at_home(world, client):
    _, device, code = world.device()
    world.pair(world.user("ana"), code)
    url = f"/v1/device/incidents/{uuid4()}"
    assert client.put(url, json=fall(ok_at="2027-01-01T12:00:10Z"), headers=device).json() == {
        "state": "dismissed"
    }
    assert client.put(f"{url}/clip", content=MP4, headers=device).status_code == 409
    assert list(client.app.state.clips.iterdir()) == []


def test_a_silent_device_is_escalated_after_a_minute(world, client, clock):
    _, device, code = world.device()
    ana = world.user("ana")
    world.pair(ana, code)
    client.put(f"/v1/device/incidents/{uuid4()}", json=fall(), headers=device)
    for seconds, state in ((59, "detected"), (1, "escalated")):
        clock.forward(seconds=seconds)
        housekeeping(client.app.state)
        assert client.get("/v1/incidents", headers=ana).json()[0]["state"] == state


def test_call_setup(world, client):
    device_id, device, code = world.device()
    ana = world.user("ana")
    world.pair(ana, code)
    call = str(uuid4())
    offer = {"type": "offer", "call": call, "device": device_id, "transport": "webrtc", "sdp": "v=0"}
    with client.websocket_connect("/v1/signal", headers=ana) as app:
        app.send_json(offer)
        assert app.receive_json()["code"] == "device_offline"
        with client.websocket_connect("/v1/signal", headers=device) as home:
            app.send_json(offer)
            got = home.receive_json()
            assert (got["from"], got["sdp"], got["call"]) == ("Ana", "v=0", call)
            home.send_json({"type": "answer", "call": call, "sdp": "v=1"})
            assert app.receive_json() == {"type": "answer", "call": call, "sdp": "v=1"}
            app.send_json(offer)
            assert app.receive_json()["code"] == "busy"
        assert app.receive_json() == {"type": "hangup", "call": call, "reason": "disconnected"}
