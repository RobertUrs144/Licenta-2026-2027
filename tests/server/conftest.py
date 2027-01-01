"""A real PostgreSQL in a temporary folder, reachable only through a local socket.

venv-server/bin/pytest -c tests/server/pytest.ini tests/server
"""

import shutil
import signal
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.rows import dict_row

import accounts
import app as server
import auth

START = datetime(2027, 1, 1, 12, tzinfo=UTC)


def _tool(name: str) -> str:
    found = sorted(Path("/usr/lib/postgresql").glob(f"*/bin/{name}"))
    return str(found[-1]) if found else shutil.which(name) or pytest.exit(f"PostgreSQL is missing: {name}")


@pytest.fixture(scope="session")
def postgres(tmp_path_factory):
    folder = tmp_path_factory.mktemp("pg")
    data = folder / "data"
    subprocess.run(
        [_tool("initdb"), "-D", data, "-A", "trust", "-U", "test", "--no-sync", "-E", "UTF8", "--locale=C"],
        check=True,
        capture_output=True,
    )
    options = (
        f"-c listen_addresses='' -c unix_socket_directories={folder} -c fsync=off -c shared_buffers=16MB"
    )
    control = [_tool("pg_ctl"), "-D", data, "-w"]
    subprocess.run([*control, "-l", folder / "log", "-o", options, "start"], check=True, capture_output=True)
    yield f"host={folder} user=test dbname=postgres"
    subprocess.run([*control, "-m", "immediate", "stop"], check=True, capture_output=True)


class Clock:
    def __init__(self):
        self.time = START

    def __call__(self):
        return self.time

    def forward(self, **kwargs):
        self.time += timedelta(**kwargs)


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture(autouse=True)
def cheap_passwords(monkeypatch):
    """The real setting is slow on purpose."""
    monkeypatch.setattr(auth, "_hasher", auth.PasswordHasher(time_cost=1, memory_cost=8, parallelism=1))


@pytest.fixture
def app(postgres, tmp_path, clock):
    with psycopg.connect(postgres, autocommit=True) as conn:
        conn.execute("DROP SCHEMA public CASCADE")
        conn.execute("CREATE SCHEMA public")
    settings = server.Settings(postgres, tmp_path / "clips", "turn-test", ("turn:example.org:3478",))
    return server.create_app(settings, clock)


@pytest.fixture
def client(app):
    with TestClient(app) as client:
        yield client


@pytest.fixture
def db(client, postgres):
    with psycopg.connect(postgres, autocommit=True, row_factory=dict_row) as conn:
        yield conn


class World:
    """Shortcuts for the usual set-up."""

    def __init__(self, client, db, clock):
        self.client, self.db, self.clock = client, db, clock

    def user(self, username: str) -> dict:
        """Creates an account and returns its request headers."""
        self.client.app.state.limiter = auth.Limiter()
        body = {"username": username, "password": "correct horse"}
        made = self.client.post("/v1/accounts", json={**body, "name": username.title()})
        assert made.status_code == 201, made.text
        token = self.client.post("/v1/sessions", json=body).json()["token"]
        return {"Authorization": f"Bearer {token}"}

    def device(self, name="Home") -> tuple[str, dict, str]:
        """Returns the id, the request headers and the owner code of a new device."""
        key, device_id = auth.new_token("d"), accounts.uuid4()
        self.db.execute(
            "INSERT INTO devices (id, name, key_hash, created_at) VALUES (%s, %s, %s, %s)",
            (device_id, name, auth.digest(key), self.clock()),
        )
        code = accounts.add_code(self.db, device_id, True, self.clock())["code"]
        return str(device_id), {"Authorization": f"Bearer {key}"}, code

    def pair(self, headers: dict, code: str) -> dict:
        answer = self.client.post("/v1/pairings", json={"code": code}, headers=headers)
        assert answer.status_code == 201, answer.text
        return answer.json()

    def invite(self, owner: dict, device_id: str) -> str:
        return self.client.post(f"/v1/devices/{device_id}/pairing-codes", headers=owner).json()["code"]


@pytest.fixture
def world(client, db, clock):
    return World(client, db, clock)


MP4 = b"\x00\x00\x00\x18ftypisom" + b"x" * 1000
ESCALATED = {"escalated_at": "2027-01-01T12:00:17Z"}
OK = {"ok_at": "2027-01-01T12:00:10Z"}


def fall(**times):
    return {"schema": 1, "type": "fall", "fall_at": "2027-01-01T12:00:00Z",
            "detected_at": "2027-01-01T12:00:02Z",
            "escalated_at": None, "ok_at": None, **times}  # fmt: skip


@pytest.fixture(autouse=True)
def no_hanging():
    """A message that never comes must fail the test, not block the run."""

    def stop(*_):
        raise TimeoutError("the test took more than 10 s")

    old = signal.signal(signal.SIGALRM, stop)
    signal.alarm(10)
    yield
    signal.alarm(0)
    signal.signal(signal.SIGALRM, old)


@pytest.fixture
def home(world):
    """A device with an owner (ana) and a second caregiver (ben)."""
    device_id, device, code = world.device()
    ana, ben = world.user("ana"), world.user("ben")
    world.pair(ana, code)
    world.pair(ben, world.invite(ana, device_id))
    return SimpleNamespace(id=device_id, device=device, ana=ana, ben=ben)
