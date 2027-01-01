"""Who may do what: every route of the server against every kind of caller."""

from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from conftest import ESCALATED, MP4, START, fall
from fastapi.routing import APIRoute, APIWebSocketRoute
from starlette.websockets import WebSocketDisconnect

import auth

PASSWORD = "correct horse"
CALLERS = (
    "none", "malformed", "unknown", "expired", "unlinked",
    "linked", "owner", "removed", "device", "other_device",
)  # fmt: skip

NO = (401, 401, 401, 401)  # no token, malformed, unknown, expired
D = "/v1/devices/{device_id}"
INC = "/v1/incidents/{incident_id}"
DI = "/v1/device/incidents/{incident_id}"
REMOVE = D + "/caregivers/{user_id}"


def users(unlinked, linked, owner):
    """A route for caregivers. A removed one counts as unlinked; a device key is no login."""
    return (*NO, unlinked, linked, owner, unlinked, 401, 401)


def devices(own, other):
    return (*NO, 401, 401, 401, 401, own, other)


def public(status):
    return (status,) * len(CALLERS)


OPEN, SHUT = "open", 4401

# (method, route, variant, incident state) -> status per caller, in the order of CALLERS
TABLE = {
    ("GET", "/healthz", "", None): public(200),
    ("POST", "/v1/accounts", "", None): public(201),
    ("POST", "/v1/sessions", "", None): public(201),
    ("DELETE", "/v1/sessions/current", "", None): users(204, 204, 204),
    ("GET", "/v1/me", "", None): users(200, 200, 200),
    ("PUT", "/v1/me/password", "", None): users(204, 204, 204),
    ("PUT", "/v1/me/push-token", "", None): users(204, 204, 204),
    ("POST", "/v1/me/deletion", "", None): users(204, 204, 204),
    ("GET", "/v1/devices", "", None): users(200, 200, 200),
    ("POST", D + "/pairing-codes", "", None): users(404, 403, 201),
    ("POST", "/v1/pairings", "", None): users(201, 201, 201),
    ("GET", D + "/caregivers", "", None): users(404, 200, 200),
    ("DELETE", REMOVE, "the linked one", None): users(404, 204, 204),
    ("DELETE", REMOVE, "the owner", None): users(404, 403, 204),
    ("POST", "/v1/device/heartbeat", "", None): devices(204, 204),
    ("PUT", DI, "", "escalated"): devices(200, 404),
    ("PUT", DI + "/clip", "", "escalated"): devices(204, 404),
    ("GET", "/v1/incidents", "", "escalated"): users(200, 200, 200),
    ("GET", "/v1/incidents", "?device", "escalated"): users(404, 200, 200),
    ("GET", INC, "", "escalated"): users(404, 200, 200),
    ("POST", INC + "/handle", "", "escalated"): users(404, 200, 200),
    ("POST", INC + "/close", "", "handled"): users(404, 200, 200),
    ("GET", INC + "/clip", "", "clip"): users(404, 200, 200),
    ("WS", "/v1/signal", "", None): (SHUT,) * 4 + (OPEN,) * 6,
    ("GET", "/v1/turn-credentials", "", None): (*NO, 403, 200, 200, 403, 200, 200),
}


def all_routes(routes, prefix=""):
    for route in routes:
        if isinstance(route, APIRoute):
            for method in route.methods - {"HEAD"}:
                yield method, prefix + route.path
        elif isinstance(route, APIWebSocketRoute):
            yield "WS", prefix + route.path
        elif hasattr(route, "original_router"):
            yield from all_routes(route.original_router.routes, prefix + route.include_context.prefix)
        else:
            pytest.fail(f"a kind of route this test does not know: {route!r}")


def test_every_route_of_the_app_is_in_the_table(app):
    assert set(all_routes(app.routes)) == {(method, path) for method, path, *_ in TABLE}


def build(world, state):
    """The same household for every cell, written straight into the database."""
    db, now = world.db, world.clock()
    db.execute("TRUNCATE users, devices, sessions, links, pairing_codes, incidents CASCADE")
    world.client.app.state.limiter = auth.Limiter()
    ids, headers, password = {}, {}, auth.hash_password(PASSWORD)
    for name in ("expired", "unlinked", "linked", "owner", "removed"):
        ids[name], token = uuid4(), auth.new_token("u")
        db.execute("INSERT INTO users VALUES (%s, %s, %s, %s, %s)", (ids[name], name, name, password, now))
        expires = now if name == "expired" else now + timedelta(days=90)
        db.execute(
            "INSERT INTO sessions VALUES (%s, %s, %s, %s)", (auth.digest(token), ids[name], now, expires)
        )
        headers[name] = {"Authorization": f"Bearer {token}"}
    device_id, headers["device"], _ = world.device()
    _, headers["other_device"], _ = world.device("Other")
    for name, owner in (("owner", True), ("linked", False), ("expired", False)):
        db.execute("INSERT INTO links VALUES (%s, %s, %s, %s)", (device_id, ids[name], owner, now))
    headers["none"] = {}
    headers["malformed"] = {"Authorization": "Basic dXNlcjpwdw=="}
    headers["unknown"] = {"Authorization": f"Bearer {auth.new_token('u')}"}
    incident_id = uuid4()
    if state:
        db.execute(
            "INSERT INTO incidents (id, device_id, fall_at, detected_at, escalated_at, received_at, state)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (incident_id, device_id, START, START, START, now,
             "handled" if state == "handled" else "escalated"),
        )  # fmt: skip
    if state == "clip":
        db.execute("UPDATE incidents SET clip_uploaded_at = %s WHERE id = %s", (now, incident_id))
        (world.client.app.state.clips / f"{incident_id}.mp4").write_bytes(MP4)
    return headers, ids, UUID(device_id), incident_id


def status(client, method, route, variant, headers, ids, device_id, incident_id, code):
    target = ids["owner" if variant == "the owner" else "linked"]
    path = route.format(device_id=device_id, incident_id=incident_id, user_id=target)
    if method == "WS":
        try:
            with client.websocket_connect(path, headers=headers) as socket:
                socket.send_text("x")
                assert socket.receive_json()["code"] == "bad_message"
                return OPEN
        except WebSocketDisconnect as refused:
            return refused.code
    if method == "PUT" and route.endswith("/clip"):
        return client.put(path, content=MP4, headers=headers).status_code
    bodies = {
        ("POST", "/v1/accounts"): {"username": "newcomer", "name": "New", "password": PASSWORD},
        ("POST", "/v1/sessions"): {"username": "owner", "password": PASSWORD},
        ("PUT", "/v1/me/password"): {"old": PASSWORD, "new": "another horse!"},
        ("PUT", "/v1/me/push-token"): {"push_token": "phone"},
        ("POST", "/v1/me/deletion"): {"password": PASSWORD},
        ("POST", "/v1/pairings"): {"code": code},
        ("PUT", DI): fall(**ESCALATED),
    }
    params = {"device": str(device_id)} if variant == "?device" else None
    answer = client.request(method, path, json=bodies.get((method, route)), params=params, headers=headers)
    return answer.status_code


@pytest.mark.parametrize("row", TABLE, ids=lambda r: f"{r[0]} {r[1]} {r[2]}".strip())
def test_access(world, client, row):
    method, route, variant, state = row
    got = {}
    for caller in CALLERS:
        headers, ids, device_id, incident_id = build(world, state)
        if caller == "removed":  # was linked, and the session is still valid
            world.db.execute("INSERT INTO links VALUES (%s, %s, false, %s)", (device_id, ids[caller], START))
            path = f"/v1/devices/{device_id}/caregivers/{ids[caller]}"
            assert client.delete(path, headers=headers["owner"]).status_code == 204
        code = world.invite(headers["owner"], str(device_id))
        got[caller] = status(
            client, method, route, variant, headers[caller], ids, device_id, incident_id, code
        )
    assert got == dict(zip(CALLERS, TABLE[row], strict=True))


LINKED_ONLY = [
    ("GET", D + "/caregivers"),
    ("POST", D + "/pairing-codes"),
    ("DELETE", REMOVE),
    ("GET", "/v1/incidents?device={device_id}"),
    ("GET", INC),
    ("GET", INC + "/clip"),
    ("POST", INC + "/handle"),
    ("POST", INC + "/close"),
]


@pytest.mark.parametrize("method,path", LINKED_ONLY)
def test_not_linked_looks_exactly_like_not_existing(world, client, method, path):
    headers, ids, device_id, incident_id = build(world, "clip")
    answers = [
        client.request(
            method,
            path.format(device_id=device, incident_id=incident, user_id=ids["linked"]),
            headers=headers["unlinked"],
        )
        for device, incident in ((device_id, incident_id), (uuid4(), uuid4()))
    ]
    seen = [(a.status_code, a.content, dict(a.headers)) for a in answers]
    assert seen[0] == seen[1]
    assert seen[0][0] == 404


def test_another_device_cannot_tell_a_foreign_incident_from_an_unknown_one(world, client):
    headers, _, _, incident_id = build(world, "escalated")
    first, second = (
        client.put(f"/v1/device/incidents/{x}/clip", content=MP4, headers=headers["other_device"])
        for x in (incident_id, uuid4())
    )
    assert (first.status_code, first.content) == (second.status_code, second.content)
    assert first.status_code == 404


@pytest.mark.parametrize("value", ["Bearer", "Bearer ", "bearer d_", "Bearer u_", "u_abc", "Token u_abc"])
def test_malformed_headers(client, value):
    for path in ("/v1/me", "/v1/turn-credentials"):
        answer = client.get(path, headers={"Authorization": value})
        assert (answer.status_code, answer.headers["www-authenticate"]) == (401, "Bearer")
    assert client.post("/v1/device/heartbeat", headers={"Authorization": value}).status_code == 401


def test_a_token_in_the_url_is_not_accepted(world, client):
    token = world.user("ana")["Authorization"].split()[1]
    assert client.get(f"/v1/me?token={token}&access_token={token}").status_code == 401
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(f"/v1/signal?token={token}"):
            pass


def test_no_public_description_of_the_interface(client):
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert client.get(path).status_code == 404
