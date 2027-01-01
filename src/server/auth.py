"""Passwords, tokens, attempt limits, and who is calling.

Rules: adr/cloud/authentication-and-access-rules.md.
"""

import hashlib
import secrets
import threading
import time
from collections import deque
from contextlib import contextmanager
from datetime import timedelta
from typing import Annotated
from uuid import UUID

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import Depends, HTTPException, Request
from psycopg import Connection

SESSION_LIFE = timedelta(days=90)  # chosen; renewed by use
RENEW_AFTER = timedelta(days=1)  # so that not every request writes to the database
CODE_LETTERS = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # 32, without 0/O and 1/I
CODE_LENGTH = 10
MAX_KEYS = 10_000  # chosen: attempts that are remembered

# Chosen so that parallel logins cannot use up the memory of a small server.
_hasher = PasswordHasher(time_cost=2, memory_cost=19 * 1024, parallelism=1)
_hashing = threading.Semaphore(2)
# More than this many at once are refused, so that logins never use up the threads that fall reports need.
_hash_places = threading.BoundedSemaphore(8)
_NOBODY = _hasher.hash(secrets.token_hex())


@contextmanager
def _hash_slot():
    if not _hash_places.acquire(blocking=False):
        raise HTTPException(503, "busy", {"Retry-After": "2"})
    try:
        with _hashing:
            yield
    finally:
        _hash_places.release()


def hash_password(password: str) -> str:
    """Never call this or password_matches() while holding a database connection: both are slow."""
    with _hash_slot():
        return _hasher.hash(password)


def password_matches(password: str, stored: str | None) -> bool:
    """Takes as long for an unknown user, so that usernames cannot be guessed from the time."""
    with _hash_slot():
        try:
            return _hasher.verify(stored or _NOBODY, password) and stored is not None
        except (VerificationError, InvalidHashError):
            return False


def new_token(prefix: str) -> str:
    return f"{prefix}_{secrets.token_urlsafe(32)}"


def new_code() -> str:
    return "".join(secrets.choice(CODE_LETTERS) for _ in range(CODE_LENGTH))


def digest(secret: str) -> str:
    """For random secrets only; passwords need hash_password()."""
    return hashlib.sha256(secret.encode()).hexdigest()


class Limiter:
    """Counts attempts per key in memory. A restart of the server clears it."""

    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._lock = threading.Lock()
        self._attempts: dict[tuple, deque[float]] = {}

    def attempt(self, limits: dict[tuple, int], window_s: float) -> None:
        """Counts one attempt for every key, or raises 429 and counts nothing.

        Counted before the secret is checked, so that parallel guesses cannot pass together.
        """
        with self._lock:
            now = self._clock()
            for key, limit in limits.items():
                times = self._attempts.get(key, ())
                recent = [t for t in times if t > now - window_s]
                if len(recent) >= limit:
                    wait = round(recent[0] + window_s - now) + 1
                    raise HTTPException(429, "too_many_attempts", {"Retry-After": str(wait)})
            for key, limit in limits.items():
                # Moved to the end, so that the keys not used for longest are forgotten first.
                times = self._attempts.pop(key, deque(maxlen=limit))
                times.append(now)
                self._attempts[key] = times
            while len(self._attempts) > MAX_KEYS:
                del self._attempts[next(iter(self._attempts))]

    def forgive(self, limits: dict[tuple, int]) -> None:
        """The attempt was right, so it does not count."""
        with self._lock:
            for key in limits:
                times = self._attempts.get(key)
                if times:
                    times.pop()
                if not times:
                    self._attempts.pop(key, None)


def _bearer(header: str | None, prefix: str) -> str:
    scheme, _, token = (header or "").partition(" ")
    if scheme.lower() != "bearer" or not token.startswith(f"{prefix}_"):
        raise HTTPException(401, "not_authenticated", {"WWW-Authenticate": "Bearer"})
    return digest(token)


def find_user(conn: Connection, header: str | None, now) -> dict:
    """The caregiver of this Authorization header, with the hash of the session."""
    token_hash = _bearer(header, "u")
    user = conn.execute(
        "SELECT users.id, username, name, token_hash, expires_at"
        " FROM sessions JOIN users ON users.id = user_id"
        " WHERE token_hash = %s AND expires_at > %s",
        (token_hash, now),
    ).fetchone()
    if not user:
        raise HTTPException(401, "not_authenticated", {"WWW-Authenticate": "Bearer"})
    if user["expires_at"] < now + SESSION_LIFE - RENEW_AFTER:
        conn.execute(
            "UPDATE sessions SET expires_at = %s WHERE token_hash = %s", (now + SESSION_LIFE, token_hash)
        )
    return user


def find_device(conn: Connection, header: str | None) -> dict:
    device = conn.execute(
        "SELECT id, name, key_hash FROM devices WHERE key_hash = %s", (_bearer(header, "d"),)
    ).fetchone()
    if not device:
        raise HTTPException(401, "not_authenticated", {"WWW-Authenticate": "Bearer"})
    return device


def current_user(request: Request) -> dict:
    with request.app.state.pool.connection() as conn:
        return find_user(conn, request.headers.get("authorization"), request.app.state.now())


def current_device(request: Request) -> dict:
    with request.app.state.pool.connection() as conn:
        return find_device(conn, request.headers.get("authorization"))


User = Annotated[dict, Depends(current_user)]
Device = Annotated[dict, Depends(current_device)]


def require_link(conn: Connection, user_id: UUID, device_id: UUID, owner: bool = False) -> None:
    """404 without a link, as if the device did not exist; 403 if the owner is needed."""
    link = conn.execute(
        "SELECT is_owner FROM links WHERE device_id = %s AND user_id = %s", (device_id, user_id)
    ).fetchone()
    if not link:
        raise HTTPException(404, "not_found")
    if owner and not link["is_owner"]:
        raise HTTPException(403, "owner_only")
