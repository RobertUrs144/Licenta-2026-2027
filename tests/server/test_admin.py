"""The commands on the server, migrations, health check, settings."""

import os
import re
from uuid import uuid4

import psycopg
import pytest
from conftest import ESCALATED, fall
from psycopg.rows import dict_row
from psycopg_pool import PoolTimeout

import admin
import app as server
import auth
from db import MIGRATIONS, migrate


@pytest.fixture
def run(db, postgres, monkeypatch, capsys):
    monkeypatch.setenv("SERVER_DSN", postgres)
    monkeypatch.delenv("CREDENTIALS_DIRECTORY", raising=False)

    def run(*argv):
        code = admin.main(list(argv))
        out = capsys.readouterr()
        return code, out.out + out.err

    return run


def found(pattern, text):
    return re.search(pattern, text).group(1)


def add_device(run, name="Living room"):
    code, out = run("add-device", name)
    assert code == 0, out
    key = found(r"device key: (\S+)", out)
    return found(r"device id:\s+(\S+)", out), {"Authorization": f"Bearer {key}"}, found(r"code: (\w+)", out)


def beat(client, headers):
    return client.post("/v1/device/heartbeat", headers=headers).status_code


def test_add_list_rotate_and_delete_a_device(world, client, db, run):
    device_id, device, code = add_device(run)
    assert beat(client, device) == 204
    # The admin tool uses the real time, the server under test the time of the test clock.
    db.execute("UPDATE pairing_codes SET expires_at = %s::timestamptz + interval '1 day'", (world.clock(),))
    ana = world.user("ana")
    assert world.pair(ana, code)["is_owner"] is True
    assert "Living room" in run("list-devices")[1]

    status, out = run("rotate-key", device_id)
    new = {"Authorization": f"Bearer {found(r'new device key: (\S+)', out)}"}
    assert (status, beat(client, device), beat(client, new)) == (0, 401, 204)

    client.put(f"/v1/device/incidents/{uuid4()}", json=fall(**ESCALATED), headers=new)
    assert run("delete-device", device_id) == (0, "deleted\n")
    assert beat(client, new) == 401
    assert client.get("/v1/devices", headers=ana).json() == []
    assert client.get("/v1/incidents", headers=ana).json() == []
    assert run("list-devices") == (0, "")


def test_owner_code_only_without_an_owner(world, client, db, run):
    device_id, _, code = world.device()
    status, out = run("owner-code", device_id)
    assert status == 0 and re.search(r"owner code: \w{10} ", out)
    world.pair(world.user("ana"), code)
    status, out = run("owner-code", device_id)
    assert (status, out) == (1, "failed: the device has an owner, who can create codes in the app\n")


def test_reset_password(world, client, run):
    ana = world.user("ana")
    status, out = run("reset-password", "ANA")
    assert status == 0
    password = found(r"new password: (\S+)", out)
    assert client.get("/v1/me", headers=ana).status_code == 401

    def log_in(word):
        return client.post("/v1/sessions", json={"username": "ana", "password": word}).status_code

    assert (log_in("correct horse"), log_in(password)) == (401, 201)


@pytest.mark.parametrize(
    "argv,message",
    [
        (["rotate-key", str(uuid4())], "no such device"),
        (["owner-code", str(uuid4())], "no such device"),
        (["delete-device", str(uuid4())], "no such device"),
        (["delete-device", "kitchen"], "failed:"),
        (["reset-password", "nobody"], "no such user"),
    ],
    ids=lambda v: " ".join(v)[:30] if isinstance(v, list) else v,
)
def test_failures_of_the_commands(run, db, argv, message):
    status, out = run(*argv)
    assert status == 1 and message in out
    assert db.execute("SELECT count(*) AS n FROM pairing_codes").fetchone()["n"] == 0


@pytest.mark.parametrize("argv", [[], ["add-device"], ["drop-everything"]])
def test_wrong_usage(run, argv):
    with pytest.raises(SystemExit):
        run(*argv)


def test_without_a_database(run, monkeypatch, tmp_path):
    monkeypatch.setenv("SERVER_DSN", f"host={tmp_path} dbname=postgres user=test")
    status, out = run("list-devices")
    assert status == 1 and out.startswith("failed:")


# ---------- migrations ----------


def test_migrations_are_applied_once_and_a_failed_one_leaves_nothing(client, postgres, tmp_path):
    for path in MIGRATIONS.glob("*.sql"):
        (tmp_path / path.name).write_text(path.read_text())
    (tmp_path / "900_extra.sql").write_text("CREATE TABLE extra (n int); INSERT INTO extra VALUES (1);")

    def apply():
        with psycopg.connect(postgres, row_factory=dict_row) as conn:
            return migrate(conn, tmp_path)

    assert apply() == ["900_extra.sql"]
    assert apply() == []
    (tmp_path / "901_bad.sql").write_text("CREATE TABLE half (n int); SELECT nonsense;")
    with pytest.raises(psycopg.Error):
        apply()
    with psycopg.connect(postgres) as conn:
        assert conn.execute("SELECT count(*) FROM extra").fetchone() == (1,)
        assert conn.execute("SELECT to_regclass('half')").fetchone() == (None,)


def test_a_restart_keeps_the_data(app, client, db, world):
    from fastapi.testclient import TestClient

    ana = world.user("ana")
    settings = app.state.settings
    with TestClient(server.create_app(settings, world.clock)) as again:
        assert again.get("/v1/me", headers=ana).status_code == 200
    assert db.execute("SELECT count(*) AS n FROM schema_version").fetchone()["n"] == 1


# ---------- health, settings ----------


@pytest.mark.parametrize("error", [PoolTimeout("no connection"), psycopg.OperationalError("gone")])
def test_health_with_and_without_database(client, monkeypatch, error):
    assert client.get("/healthz").json() == {"status": "ok"}

    def broken(**_):
        raise error

    with monkeypatch.context() as patch:
        patch.setattr(client.app.state.pool, "connection", broken)
        answer = client.get("/healthz")
        assert (answer.status_code, answer.json()) == (503, {"detail": "database"})
    assert client.get("/healthz").status_code == 200


def test_health_after_the_database_connections_were_cut(client, db):
    db.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE pid <> pg_backend_pid()")
    # The first request may still meet a dead connection.
    assert 200 in [client.get("/healthz").status_code for _ in range(3)]


def test_secrets_come_from_files_and_are_not_printed(monkeypatch, tmp_path):
    (tmp_path / "turn_secret").write_text("from-a-file\n")
    os.chmod(tmp_path / "turn_secret", 0o400)
    monkeypatch.setenv("CREDENTIALS_DIRECTORY", str(tmp_path))
    monkeypatch.setenv("SERVER_TURN_URLS", "turn:a turns:b")
    settings = server.settings_from_environment()
    assert (settings.turn_secret, settings.turn_urls) == ("from-a-file", ("turn:a", "turns:b"))
    assert "from-a-file" not in repr(settings)
    monkeypatch.delenv("CREDENTIALS_DIRECTORY")
    assert server.settings_from_environment().turn_secret is None


def test_the_real_password_setting_is_argon2id(monkeypatch):
    monkeypatch.undo()
    assert auth.hash_password("correct horse").startswith("$argon2id$v=19$m=19456,t=2,p=1$")
