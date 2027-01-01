"""Accounts, sessions, pairing, limits, and what is kept of secrets."""

import logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from uuid import uuid4

import psycopg
import pytest
from conftest import ESCALATED, MP4, fall
from psycopg.rows import dict_row

import accounts
import auth
from incidents import housekeeping

PASSWORD = "correct horse"


def sign_up(client, username="ana", name="Ana", password=PASSWORD, **more):
    body = {"username": username, "name": name, "password": password, **more}
    return client.post("/v1/accounts", json=body)


def log_in(client, username="ana", password=PASSWORD):
    return client.post("/v1/sessions", json={"username": username, "password": password})


def bearer(answer):
    return {"Authorization": f"Bearer {answer.json()['token']}"}


def count(db, table):
    return db.execute(f"SELECT count(*) AS n FROM {table}").fetchone()["n"]


@pytest.fixture
def limiter(client):
    """A limiter with a clock that only the test moves."""
    now = [1000.0]
    client.app.state.limiter = auth.Limiter(lambda: now[0])
    return now


@pytest.mark.parametrize(
    "change,status",
    [
        ({}, 201),
        ({"username": "a.b_c-1"}, 201),
        ({"username": "x" * 32}, 201),
        ({"password": "p" * 200}, 201),
        ({"username": "ab"}, 422),
        ({"username": "x" * 33}, 422),
        ({"username": "ana smith"}, 422),
        ({"username": "ana@x.org"}, 422),
        ({"name": "   "}, 422),
        ({"name": "n" * 65}, 422),
        ({"password": "p" * 9}, 422),
        ({"password": "p" * 201}, 422),
        ({"is_admin": True}, 422),
        ({"name": "An\x00a"}, 422),
    ],
    ids=str,
)
def test_sign_up_rules(client, change, status):
    assert sign_up(client, **change).status_code == status


def test_usernames_are_trimmed_unique_and_ignore_case(client):
    assert sign_up(client, " Ana ").json()["username"] == "ana"
    assert (sign_up(client, "ANA").status_code, sign_up(client, "ANA").json()["detail"]) == (
        409,
        "username_taken",
    )
    assert log_in(client, " aNa ").status_code == 201


def test_unknown_user_and_wrong_password_get_the_same_answer(client):
    sign_up(client)
    wrong, unknown = log_in(client, password="wrong"), log_in(client, "nobody", "wrong")
    assert (
        (wrong.status_code, wrong.content)
        == (unknown.status_code, unknown.content)
        == (
            401,
            b'{"detail":"wrong_username_or_password"}',
        )
    )


def test_a_login_with_a_nul_byte_is_refused_not_a_server_error(client):
    assert log_in(client, "an\x00a").status_code in (401, 422)


def test_a_new_account_sees_nothing(client):
    sign_up(client)
    headers = bearer(log_in(client))
    assert client.get("/v1/devices", headers=headers).json() == []
    assert client.get("/v1/incidents", headers=headers).json() == []


def test_password_change_ends_the_other_sessions(world, client):
    mine = world.user("ana")
    other = bearer(log_in(client))
    wrong = {"old": "nope", "new": "another horse!"}
    assert client.put("/v1/me/password", json=wrong, headers=mine).status_code == 403
    assert client.get("/v1/me", headers=other).status_code == 200
    right = {"old": PASSWORD, "new": "another horse!"}
    assert client.put("/v1/me/password", json=right, headers=mine).status_code == 204
    assert [client.get("/v1/me", headers=h).status_code for h in (mine, other)] == [200, 401]
    assert [log_in(client, password=p).status_code for p in (PASSWORD, "another horse!")] == [401, 201]


def test_logout_ends_one_session_and_a_second_press_is_harmless(world, client):
    first = world.user("ana")
    second = bearer(log_in(client))
    assert client.delete("/v1/sessions/current", headers=first).status_code == 204
    assert client.delete("/v1/sessions/current", headers=first).status_code == 401
    assert client.get("/v1/me", headers=second).status_code == 200


def test_deleting_an_account(world, client, db, home):
    incident = uuid4()
    client.put(f"/v1/device/incidents/{incident}", json=fall(**ESCALATED), headers=home.device)
    url = f"/v1/incidents/{incident}"
    assert client.post(f"{url}/handle", headers=home.ana).status_code == 200
    body = {"password": "wrong"}
    assert client.post("/v1/me/deletion", json=body, headers=home.ana).status_code == 403
    assert client.post("/v1/me/deletion", json={"password": PASSWORD}, headers=home.ana).status_code == 204
    assert client.get("/v1/me", headers=home.ana).status_code == 401
    assert log_in(client).status_code == 401
    # The history stays for the other caregiver, who is now the owner.
    left = client.get(url, headers=home.ben).json()
    assert (left["state"], left["handled_by"]) == ("handled", None)
    assert client.get("/v1/devices", headers=home.ben).json()[0]["is_owner"] is True
    assert count(db, "users") == 1


def test_the_longest_linked_caregiver_becomes_the_owner(world, client, clock, home):
    clock.forward(minutes=1)
    cat = world.user("cat")
    world.pair(cat, world.invite(home.ana, home.id))
    ana_id = client.get("/v1/me", headers=home.ana).json()["id"]
    url = f"/v1/devices/{home.id}/caregivers"
    assert client.delete(f"{url}/{ana_id}", headers=home.ana).status_code == 204
    assert [(c["name"], c["is_owner"]) for c in client.get(url, headers=cat).json()] == [
        ("Ben", True),
        ("Cat", False),
    ]
    assert client.delete(f"{url}/{ana_id}", headers=home.ben).status_code == 404  # pressed again


@pytest.mark.parametrize("how", ["leave", "delete the account"])
def test_the_last_caregiver_leaving_deletes_the_history(world, client, db, how):
    device_id, device, code = world.device()
    ana = world.user("ana")
    world.pair(ana, code)
    url = f"/v1/device/incidents/{uuid4()}"
    client.put(url, json=fall(**ESCALATED), headers=device)
    assert client.put(f"{url}/clip", content=MP4, headers=device).status_code == 204
    world.invite(ana, device_id)
    if how == "leave":
        me = client.get("/v1/me", headers=ana).json()["id"]
        assert client.delete(f"/v1/devices/{device_id}/caregivers/{me}", headers=ana).status_code == 204
    else:
        client.post("/v1/me/deletion", json={"password": PASSWORD}, headers=ana)
    assert (count(db, "incidents"), count(db, "pairing_codes"), count(db, "devices")) == (0, 0, 1)
    # The clip follows once it is older than an hour (see test_incidents.py for the job).
    for path in client.app.state.clips.iterdir():
        os.utime(path, (time.time() - 3700,) * 2)
    housekeeping(client.app.state)
    assert list(client.app.state.clips.iterdir()) == []


@pytest.mark.parametrize("owner_code,life", [(False, timedelta(minutes=15)), (True, timedelta(hours=24))])
@pytest.mark.parametrize("left,status", [(timedelta(seconds=1), 201), (timedelta(0), 404)])
def test_code_lifetimes(world, client, clock, owner_code, life, left, status):
    device_id, _, code = world.device()
    if not owner_code:
        ana = world.user("ana")
        world.pair(ana, code)
        code = world.invite(ana, device_id)
    ben = world.user("ben")
    clock.forward(seconds=(life - left).total_seconds())
    assert client.post("/v1/pairings", json={"code": code}, headers=ben).status_code == status


def test_a_code_works_once_and_all_bad_codes_look_the_same(world, client, clock):
    device_id, _, code = world.device()
    ana, ben, cat = (world.user(n) for n in ("ana", "ben", "cat"))
    typed = f" {code[:5].lower()}-{code[5:].lower()} "
    assert client.post("/v1/pairings", json={"code": typed}, headers=ana).status_code == 201
    stale = world.invite(ana, device_id)
    clock.forward(minutes=16)
    answers = [
        client.post("/v1/pairings", json={"code": c}, headers=h)
        for c, h in ((code, ben), (stale, ben), ("AAAAAAAAAA", cat), ("", cat))
    ]
    assert {(a.status_code, a.content) for a in answers} == {(404, b'{"detail":"invalid_code"}')}


def test_two_owner_codes_make_one_owner(world, client, db):
    device_id, _, first = world.device()
    second = accounts.add_code(db, device_id, True, world.clock())["code"]
    assert world.pair(world.user("ana"), first)["is_owner"] is True
    assert world.pair(world.user("ben"), second)["is_owner"] is False


def both_at_once(*actions):
    barrier = threading.Barrier(len(actions))

    def run(action):
        barrier.wait(5)
        return action()

    with ThreadPoolExecutor(len(actions)) as pool:
        return list(pool.map(run, actions))


def test_simultaneous_pairing(world, client, db):
    ana, ben = world.user("ana"), world.user("ben")
    for _ in range(5):
        device_id, _, first = world.device()
        second = accounts.add_code(db, device_id, True, world.clock())["code"]
        two = both_at_once(
            lambda code=first: client.post("/v1/pairings", json={"code": code}, headers=ana),
            lambda code=second: client.post("/v1/pairings", json={"code": code}, headers=ben),
        )
        assert sorted(a.json()["is_owner"] for a in two) == [False, True]
        shared = accounts.add_code(db, device_id, False, world.clock())["code"]
        same = both_at_once(
            *(
                lambda h=h, c=shared: client.post("/v1/pairings", json={"code": c}, headers=h)
                for h in (ana, ben)
            )
        )
        assert sorted(a.status_code for a in same) == [201, 404]


def test_the_owner_leaves_while_someone_enters_a_code(world, client, db, postgres):
    """Forces the overlap: the removal holds the device, then the pairing starts."""
    device_id, _, code = world.device()
    ana, ben = world.user("ana"), world.user("ben")
    world.pair(ana, code)
    invite = world.invite(ana, device_id)
    ana_id = client.get("/v1/me", headers=ana).json()["id"]
    with ThreadPoolExecutor(1) as pool, psycopg.connect(postgres, row_factory=dict_row) as removal:
        removal.execute("SELECT 1 FROM devices WHERE id = %s FOR UPDATE", (device_id,))
        pairing = pool.submit(client.post, "/v1/pairings", json={"code": invite}, headers=ben)
        waiting = "SELECT count(*) AS n FROM pg_stat_activity WHERE wait_event_type = 'Lock'"
        for _ in range(200):
            if db.execute(waiting).fetchone()["n"]:
                break
            time.sleep(0.01)
        else:
            pytest.fail("the pairing never waited for the device")
        failed = None
        try:
            accounts.unlink(removal, device_id, ana_id)  # what the removal does next
            removal.commit()
        except psycopg.errors.DeadlockDetected as e:
            failed = e
            removal.rollback()
        try:
            answer = pairing.result(5).status_code
        except psycopg.errors.DeadlockDetected as e:
            failed, answer = e, 500
    assert failed is None, f"deadlock; pairing answered {answer}: {failed}"


# ---------- limits ----------


def assert_limited(answer, wait=None):
    assert (answer.status_code, answer.json()["detail"]) == (429, "too_many_attempts")
    if wait:
        assert int(answer.headers["retry-after"]) == wait


def test_sign_up_limit(client, limiter):
    for n in range(5):
        assert sign_up(client, f"user{n}").status_code == 201
    limiter[0] += 600
    assert_limited(sign_up(client, "user5"), 3001)
    limiter[0] += 3000
    assert sign_up(client, "user5").status_code == 201


def test_login_limit_per_username_then_per_address(client, limiter):
    sign_up(client)
    for _ in range(5):
        assert log_in(client, password="wrong").status_code == 401
    assert_limited(log_in(client), 901)  # even with the right password
    assert_limited(log_in(client))  # pressing again does not lengthen the wait
    for n in range(15):
        assert log_in(client, f"other{n}", "wrong").status_code == 401
    assert_limited(log_in(client, "somebody", "wrong"))
    limiter[0] += 900
    assert log_in(client).status_code == 201


def test_pairing_limit(world, client, limiter):
    _, _, code = world.device()
    sign_up(client)
    ana = bearer(log_in(client))
    for _ in range(10):
        assert client.post("/v1/pairings", json={"code": "AAAAAAAAAA"}, headers=ana).status_code == 404
    assert_limited(client.post("/v1/pairings", json={"code": code}, headers=ana), 901)
    limiter[0] += 900
    assert client.post("/v1/pairings", json={"code": code}, headers=ana).status_code == 201


@pytest.mark.parametrize("path,method", [("/v1/me/password", "PUT"), ("/v1/me/deletion", "POST")])
def test_guessing_the_password_with_a_stolen_token_is_limited(client, limiter, path, method):
    sign_up(client)
    ana = bearer(log_in(client))

    def attempt(password):
        body = {"old": password, "new": "another horse!"} if method == "PUT" else {"password": password}
        return client.request(method, path, json=body, headers=ana)

    for _ in range(5):
        assert attempt("wrong").status_code == 403
    assert_limited(attempt(PASSWORD), 901)


# ---------- sessions ----------


def test_a_session_ends_after_90_days_without_use(world, client, clock):
    ana = world.user("ana")
    clock.forward(days=90, seconds=-1)
    assert client.get("/v1/me", headers=ana).status_code == 200  # this use renews it
    clock.forward(days=90, seconds=-1)
    assert client.get("/v1/me", headers=ana).status_code == 200
    clock.forward(days=90)
    assert client.get("/v1/me", headers=ana).status_code == 401


def test_renewal_writes_at_most_once_a_day_and_old_sessions_are_removed(world, client, db, clock):
    ana = world.user("ana")

    def expiry():
        return db.execute("SELECT expires_at FROM sessions").fetchone()["expires_at"]

    first = expiry()
    clock.forward(hours=23)
    client.get("/v1/me", headers=ana)
    assert expiry() == first
    clock.forward(hours=2)
    client.get("/v1/me", headers=ana)
    assert expiry() == clock() + timedelta(days=90)
    clock.forward(days=90)
    housekeeping(client.app.state)
    assert count(db, "sessions") == 0


def test_a_push_token_moves_between_accounts(world, client, db):
    ana, ben = world.user("ana"), world.user("ben")

    def tokens():
        rows = db.execute("SELECT username, push_token FROM sessions JOIN users ON users.id = user_id")
        return {r["username"]: r["push_token"] for r in rows}

    for headers in (ana, ana, ben):
        body = {"push_token": "phone"}
        assert client.put("/v1/me/push-token", json=body, headers=headers).status_code == 204
    assert tokens() == {"ana": None, "ben": "phone"}
    client.put("/v1/me/push-token", json={"push_token": None}, headers=ben)
    assert tokens() == {"ana": None, "ben": None}
    client.put("/v1/me/push-token", json={"push_token": "phone"}, headers=ana)
    client.delete("/v1/sessions/current", headers=ana)  # a logout also stops the notifications
    assert tokens() == {"ben": None}


# ---------- secrets ----------


def test_only_hashes_in_the_database_and_nothing_secret_in_the_log(world, client, db, caplog):
    caplog.set_level(logging.DEBUG)
    device_id, device, code = world.device()
    ana = world.user("ana")
    world.pair(ana, code)
    invite = world.invite(ana, device_id)
    client.put(f"/v1/device/incidents/{uuid4()}", json=fall(**ESCALATED), headers=device)
    turn = client.get("/v1/turn-credentials", headers=ana).json()
    client.put("/v1/me/password", json={"old": PASSWORD, "new": "another horse!"}, headers=ana)
    log_in(client, password="a wrong guess")
    housekeeping(client.app.state)

    secrets = [PASSWORD, "another horse!", "a wrong guess", code, invite, "turn-test", turn["credential"]]
    secrets += [h["Authorization"].split()[1] for h in (ana, device)]
    tables = ("users", "sessions", "devices", "links", "pairing_codes", "incidents")
    stored = " ".join(str(row) for t in tables for row in db.execute(f"SELECT * FROM {t}"))
    log = " ".join(record.getMessage() for record in caplog.records)
    assert [s for s in secrets if s in stored] == []
    assert [s for s in secrets if s in log] == []
    assert db.execute("SELECT password_hash FROM users").fetchone()["password_hash"].startswith("$argon2id$")


@pytest.mark.parametrize(
    "method,path,body,secret",
    [
        ("POST", "/v1/accounts", {"username": "ana", "name": "Ana", "password": "Zq7!short"}, "Zq7!short"),
        ("POST", "/v1/sessions", {"username": "ana", "password": "Zq7!" * 60}, "Zq7!"),
        ("POST", "/v1/sessions", {"username": "ana", "pasword": "Zq7!secret-typo"}, "Zq7!secret-typo"),
        ("PUT", "/v1/me/password", {"old": "Zq7!old-password", "new": "Zq7!new"}, "Zq7!"),
        ("POST", "/v1/pairings", {"code": "Zq7!" * 20}, "Zq7!"),
    ],
    ids=["short password", "long password", "misspelt field", "password change", "long code"],
)
def test_a_refused_body_does_not_send_the_secret_back(world, client, method, path, body, secret):
    answer = client.request(method, path, json=body, headers=world.user("eve"))
    assert answer.status_code == 422
    assert secret not in answer.text
