"""Accounts, sessions, devices and pairing."""

from datetime import timedelta
from ipaddress import ip_address, ip_network
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, Request
from psycopg import Connection
from psycopg.errors import UniqueViolation
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from auth import (
    SESSION_LIFE,
    User,
    digest,
    hash_password,
    new_code,
    new_token,
    password_matches,
    require_link,
)

router = APIRouter()

CODE_LIFE = timedelta(minutes=15)
OWNER_CODE_LIFE = timedelta(hours=24)
OFFLINE_AFTER = timedelta(minutes=5)  # user decision
QUARTER_HOUR = 15 * 60

Username = Annotated[
    str, StringConstraints(strip_whitespace=True, to_lower=True, pattern=r"^[a-zA-Z0-9._-]{3,32}$")
]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
# The upper limit keeps the hashing of very long inputs cheap.
NewPassword = Annotated[str, StringConstraints(min_length=10, max_length=200)]
Password = Annotated[str, StringConstraints(max_length=200)]


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class NewAccount(Body):
    username: Username
    name: Name
    password: NewPassword


class Login(Body):
    username: Annotated[str, StringConstraints(strip_whitespace=True, to_lower=True, max_length=64)]
    password: Password


class PasswordChange(Body):
    old: Password
    new: NewPassword


class Confirmation(Body):
    password: Password


class PushToken(Body):
    push_token: Annotated[str, StringConstraints(min_length=1, max_length=4096)] | None


class Pairing(Body):
    code: str = Field(max_length=32)


def _address(request: Request) -> str:
    """One IPv6 customer has at least a /64 network, so the limits count that as one address."""
    host = request.client.host if request.client else "unknown"
    try:
        address = ip_address(host)
    except ValueError:
        return host
    return str(ip_network((address, 64), strict=False)) if address.version == 6 else host


@router.post("/accounts", status_code=201)
def create_account(body: NewAccount, request: Request) -> dict:
    state = request.app.state
    state.limiter.attempt({("sign-up", _address(request)): 5}, 3600)
    user_id, password_hash = uuid4(), hash_password(body.password)
    try:
        with state.pool.connection() as conn:
            conn.execute(
                "INSERT INTO users VALUES (%s, %s, %s, %s, %s)",
                (user_id, body.username, body.name, password_hash, state.now()),
            )
    except UniqueViolation:
        raise HTTPException(409, "username_taken") from None
    return {"id": user_id, "username": body.username, "name": body.name}


@router.post("/sessions", status_code=201)
def log_in(body: Login, request: Request) -> dict:
    state, address = request.app.state, _address(request)
    limits = {("login", address): 20, ("login", address, body.username): 5}
    state.limiter.attempt(limits, QUARTER_HOUR)
    with state.pool.connection() as conn:
        user = conn.execute(
            "SELECT id, password_hash FROM users WHERE username = %s", (body.username,)
        ).fetchone()
    if not password_matches(body.password, user and user["password_hash"]):
        raise HTTPException(401, "wrong_username_or_password")
    state.limiter.forgive(limits)
    token, now = new_token("u"), state.now()
    with state.pool.connection() as conn:
        # Only if the password is still the one that was checked.
        created = conn.execute(
            "INSERT INTO sessions SELECT %s, id, %s, %s FROM users"
            " WHERE id = %s AND password_hash = %s FOR SHARE",
            (digest(token), now, now + SESSION_LIFE, user["id"], user["password_hash"]),
        )
        if not created.rowcount:
            raise HTTPException(401, "wrong_username_or_password")
    return {"token": token, "expires_at": now + SESSION_LIFE}


@router.delete("/sessions/current", status_code=204)
def log_out(user: User, request: Request) -> None:
    state = request.app.state
    with state.pool.connection() as conn:
        conn.execute("DELETE FROM sessions WHERE token_hash = %s", (user["token_hash"],))
    state.hub.drop_session(user["token_hash"])


@router.get("/me")
def me(user: User) -> dict:
    return {key: user[key] for key in ("id", "username", "name")}


def _confirm(state, user: dict, password: str) -> str:
    """Checks the password of a logged-in caregiver and returns its stored hash."""
    limits = {("confirm", user["id"]): 5}
    state.limiter.attempt(limits, QUARTER_HOUR)
    with state.pool.connection() as conn:
        row = conn.execute("SELECT password_hash FROM users WHERE id = %s", (user["id"],)).fetchone()
    if not password_matches(password, row and row["password_hash"]):
        raise HTTPException(403, "wrong_password")
    state.limiter.forgive(limits)
    return row["password_hash"]


@router.put("/me/password", status_code=204)
def change_password(body: PasswordChange, user: User, request: Request) -> None:
    state = request.app.state
    stored, new = _confirm(state, user, body.old), hash_password(body.new)
    with state.pool.connection() as conn:
        changed = conn.execute(
            "UPDATE users SET password_hash = %s WHERE id = %s AND password_hash = %s",
            (new, user["id"], stored),
        )
        if not changed.rowcount:  # changed by another request in the meantime
            raise HTTPException(403, "wrong_password")
        ended = conn.execute(
            "DELETE FROM sessions WHERE user_id = %s AND token_hash <> %s RETURNING token_hash",
            (user["id"], user["token_hash"]),
        ).fetchall()
    for session in ended:
        state.hub.drop_session(session["token_hash"])


@router.put("/me/push-token", status_code=204)
def set_push_token(body: PushToken, user: User, request: Request) -> None:
    with request.app.state.pool.connection() as conn:
        if body.push_token:
            # A phone that changes its account must not get the alerts of the old one.
            conn.execute("UPDATE sessions SET push_token = NULL WHERE push_token = %s", (body.push_token,))
        conn.execute(
            "UPDATE sessions SET push_token = %s WHERE token_hash = %s", (body.push_token, user["token_hash"])
        )


@router.post("/me/deletion", status_code=204)
def delete_account(body: Confirmation, user: User, request: Request) -> None:
    """A POST, because many clients cannot send the password in the body of a DELETE."""
    state = request.app.state
    _confirm(state, user, body.password)
    with state.pool.connection() as conn:
        devices = conn.execute(
            "SELECT device_id FROM links WHERE user_id = %s ORDER BY device_id", (user["id"],)
        ).fetchall()
        for row in devices:
            unlink(conn, row["device_id"], user["id"])
        conn.execute("DELETE FROM users WHERE id = %s", (user["id"],))
    state.hub.drop_user(user["id"])


@router.get("/devices")
def devices(user: User, request: Request) -> list[dict]:
    state = request.app.state
    with state.pool.connection() as conn:
        rows = conn.execute(
            "SELECT id, name, is_owner, last_seen_at FROM devices JOIN links ON device_id = id"
            " WHERE user_id = %s ORDER BY name, id",
            (user["id"],),
        ).fetchall()
    limit = state.now() - OFFLINE_AFTER
    return [{**row, "online": bool(row["last_seen_at"] and row["last_seen_at"] > limit)} for row in rows]


def add_code(conn: Connection, device_id: UUID, makes_owner: bool, now) -> dict:
    """Also used by admin.py for the first code of a device."""
    code, expires_at = new_code(), now + (OWNER_CODE_LIFE if makes_owner else CODE_LIFE)
    conn.execute(
        "INSERT INTO pairing_codes VALUES (%s, %s, %s, %s)",
        (digest(code), device_id, makes_owner, expires_at),
    )
    return {"code": code, "expires_at": expires_at}


@router.post("/devices/{device_id}/pairing-codes", status_code=201)
def create_code(device_id: UUID, user: User, request: Request) -> dict:
    state = request.app.state
    with state.pool.connection() as conn:
        require_link(conn, user["id"], device_id, owner=True)
        return add_code(conn, device_id, False, state.now())


@router.post("/pairings", status_code=201)
def pair(body: Pairing, user: User, request: Request) -> dict:
    """The same answer for a wrong, used and expired code."""
    state, limits = request.app.state, {("pairing", user["id"]): 10}
    state.limiter.attempt(limits, QUARTER_HOUR)
    code, now = digest(body.code.upper().replace(" ", "").replace("-", "")), state.now()
    with state.pool.connection() as conn:
        # The device is locked first, as in unlink(), so that the two cannot block each other.
        device = conn.execute(
            "SELECT id, name FROM devices"
            " WHERE id = (SELECT device_id FROM pairing_codes WHERE code_hash = %s)"
            " FOR UPDATE",
            (code,),
        ).fetchone()
        used = conn.execute(
            "DELETE FROM pairing_codes WHERE code_hash = %s AND expires_at > %s RETURNING makes_owner",
            (code, now),
        ).fetchone()
        if device and used:
            state.limiter.forgive(limits)
            has_owner = conn.execute(
                "SELECT 1 FROM links WHERE device_id = %s AND is_owner", (device["id"],)
            ).fetchone()
            link = conn.execute(
                "INSERT INTO links VALUES (%s, %s, %s, %s)"
                " ON CONFLICT (device_id, user_id) DO UPDATE"
                " SET is_owner = links.is_owner OR EXCLUDED.is_owner"
                " RETURNING is_owner",
                (device["id"], user["id"], used["makes_owner"] and not has_owner, now),
            ).fetchone()
            return {**device, **link}
    raise HTTPException(404, "invalid_code")


@router.get("/devices/{device_id}/caregivers")
def caregivers(device_id: UUID, user: User, request: Request) -> list[dict]:
    with request.app.state.pool.connection() as conn:
        require_link(conn, user["id"], device_id)
        return conn.execute(
            "SELECT id, name, is_owner FROM links JOIN users ON users.id = user_id"
            " WHERE device_id = %s ORDER BY links.created_at, id",
            (device_id,),
        ).fetchall()


@router.delete("/devices/{device_id}/caregivers/{user_id}", status_code=204)
def remove_caregiver(device_id: UUID, user_id: UUID, user: User, request: Request) -> None:
    state = request.app.state
    with state.pool.connection() as conn:
        require_link(conn, user["id"], device_id, owner=user_id != user["id"])
        if not unlink(conn, device_id, user_id):
            raise HTTPException(404, "not_found")
    state.hub.drop_link(user_id, device_id)


def unlink(conn: Connection, device_id: UUID, user_id: UUID) -> bool:
    """Removes a caregiver. The longest-linked one inherits; without anyone left the history goes too.

    Clip files without an incident are deleted by the periodic job in incidents.py.
    """
    conn.execute("SELECT 1 FROM devices WHERE id = %s FOR UPDATE", (device_id,))
    gone = conn.execute(
        "DELETE FROM links WHERE device_id = %s AND user_id = %s RETURNING is_owner", (device_id, user_id)
    ).fetchone()
    if not gone:
        return False
    left = conn.execute(
        "SELECT user_id FROM links WHERE device_id = %s ORDER BY created_at, user_id LIMIT 1", (device_id,)
    ).fetchone()
    if not left:
        conn.execute("DELETE FROM incidents WHERE device_id = %s", (device_id,))
        conn.execute("DELETE FROM pairing_codes WHERE device_id = %s", (device_id,))
    elif gone["is_owner"]:
        conn.execute(
            "UPDATE links SET is_owner = true WHERE device_id = %s AND user_id = %s",
            (device_id, left["user_id"]),
        )
    return True
