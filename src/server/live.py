"""Open connections: call setup between caregivers and devices, and news for the app.

Every transport of M7 uses the same call setup. Rules: adr/cloud/relay-and-turn-hosting.md.
Messages are JSON objects with a "type":
  offer    caregiver to device   call, device, transport (webrtc, ws or file), sdp (webrtc only)
  answer   device to caregiver   call, sdp (webrtc only)
  hangup   both ways             call, reason
  changed  server to caregiver   device, incident (or null); the app then loads it again
  error    server to sender      code, call
"""

import asyncio
import base64
import hashlib
import hmac
import json
import logging
from dataclasses import dataclass
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError, model_validator
from starlette.concurrency import run_in_threadpool

from auth import find_device, find_user

log = logging.getLogger(__name__)
router = APIRouter()

MAX_MESSAGE = 64 * 1024  # chosen
SEND_LIMIT_S = 5  # chosen: a client that does not read is disconnected
TURN_LIFE_S = 3600  # chosen
RING_S = 45  # chosen: an offer without an answer ends after this time
MAX_CONNECTIONS = 5  # chosen: per caregiver; the oldest one is closed
REVOKED, REPLACED = 4401, 4409  # close codes


class Message(BaseModel):
    model_config = ConfigDict(extra="forbid")
    call: UUID


class Offer(Message):
    type: Literal["offer"]
    device: UUID
    transport: Literal["webrtc", "ws", "file"]
    sdp: str | None = None

    @model_validator(mode="after")
    def sdp_only_for_webrtc(self):
        if (self.transport == "webrtc") != bool(self.sdp):
            raise ValueError("sdp is needed for webrtc only")
        return self


class Answer(Message):
    type: Literal["answer"]
    sdp: str | None = None


class Hangup(Message):
    type: Literal["hangup"]
    reason: str = Field("ended", max_length=64)


INCOMING = TypeAdapter(Annotated[Offer | Answer | Hangup, Field(discriminator="type")])


@dataclass(eq=False)
class Connection:
    socket: WebSocket
    id: UUID  # of the caregiver or the device
    name: str
    session: str | None  # None for a device
    key: str | None = None  # None for a caregiver
    checked: bool = False


@dataclass(eq=False)
class Call:
    id: UUID
    device_id: UUID
    caller: Connection
    device: Connection
    answered: bool = False


class Hub:
    """All connections and calls. Changed only in the event loop; other threads use the public methods."""

    def __init__(self, pool, now):
        self._pool, self._now = pool, now
        self._loop: asyncio.AbstractEventLoop | None = None
        self._tasks: set[asyncio.Task] = set()
        self._devices: dict[UUID, Connection] = {}
        self._users: list[Connection] = []  # oldest first
        self._calls: dict[UUID, Call] = {}  # by device: one call per device

    def start(self) -> None:
        self._loop = asyncio.get_running_loop()

    # ---------- called from the HTTP endpoints, from any thread ----------

    def alert(self, device_id: UUID, incident_id: UUID | None) -> None:
        """A fall was escalated, or without an incident: the device is offline.

        Only after it was sent is it marked as done; until then housekeeping() repeats it.
        """
        self._run(self._alert(device_id, incident_id))

    def changed(self, device_id: UUID, incident_id: UUID | None = None) -> None:
        self._run(self._changed(device_id, incident_id))

    def drop_session(self, session: str) -> None:
        self._run(self._drop(lambda c: c.session == session))

    def drop_user(self, user_id: UUID) -> None:
        self._run(self._drop(lambda c: c.id == user_id))

    def drop_link(self, user_id: UUID, device_id: UUID) -> None:
        self._run(self._end_call_of(user_id, device_id))

    def check_access(self) -> None:
        """Closes connections whose login has expired or was withdrawn with admin.py."""
        self._run(self._check_access())

    def _run(self, work) -> None:
        async def logged():
            try:
                await work
            except Exception:
                log.exception("a message could not be sent")

        def start():
            task = self._loop.create_task(logged())
            self._tasks.add(task)  # the loop itself keeps only a weak reference
            task.add_done_callback(self._tasks.discard)

        try:
            self._loop.call_soon_threadsafe(start)
        except RuntimeError:  # the server is shutting down
            work.close()

    # ---------- in the event loop ----------

    async def stop(self) -> None:
        """Gives messages that are on their way a moment before the database closes."""
        if self._tasks:
            await asyncio.wait(set(self._tasks), timeout=SEND_LIMIT_S)

    async def _alert(self, device_id: UUID, incident_id: UUID | None) -> None:
        log.info("alert: %s", "fall" if incident_id else "device offline")
        await self._changed(device_id, incident_id)
        await run_in_threadpool(self._mark_alerted, device_id, incident_id)

    def _mark_alerted(self, device_id: UUID, incident_id: UUID | None) -> None:
        with self._pool.connection() as conn:
            if incident_id:
                conn.execute("UPDATE incidents SET alerted_at = %s WHERE id = %s", (self._now(), incident_id))
            else:
                conn.execute(
                    "UPDATE devices SET offline_notified_at = %s WHERE id = %s", (self._now(), device_id)
                )

    async def _check_access(self) -> None:
        sessions, keys = await run_in_threadpool(self._valid_logins)
        # A connection that joined after the query is not in these sets, but was checked itself.
        for connection in [*self._users, *self._devices.values()]:
            if connection.checked and (connection.session not in sessions and connection.key not in keys):
                await self.leave(connection)
                await self._close(connection, REVOKED)
            connection.checked = True

    def _valid_logins(self) -> tuple[set[str], set[str]]:
        with self._pool.connection() as conn:
            sessions = conn.execute("SELECT token_hash FROM sessions WHERE expires_at > %s", (self._now(),))
            sessions = {row["token_hash"] for row in sessions}
            keys = {row["key_hash"] for row in conn.execute("SELECT key_hash FROM devices")}
        return sessions, keys

    async def _changed(self, device_id: UUID, incident_id: UUID | None) -> None:
        linked = await run_in_threadpool(self._linked_users, device_id)
        message = {"type": "changed", "device": device_id, "incident": incident_id}
        await asyncio.gather(*(self.send(c, message) for c in list(self._users) if c.id in linked))

    def _linked_users(self, device_id: UUID) -> set[UUID]:
        with self._pool.connection() as conn:
            rows = conn.execute("SELECT user_id FROM links WHERE device_id = %s", (device_id,)).fetchall()
        return {row["user_id"] for row in rows}

    async def _drop(self, matches) -> None:
        for connection in [c for c in self._users if matches(c)]:
            await self.leave(connection)
            await self._close(connection, REVOKED)

    async def _end_call_of(self, user_id: UUID, device_id: UUID) -> None:
        call = self._calls.get(device_id)
        if call and call.caller.id == user_id:
            await self._end(call, "access_withdrawn", call.caller, call.device)

    async def join(self, connection: Connection) -> None:
        if connection.session:
            self._users.append(connection)
            mine = [c for c in self._users if c.id == connection.id]
            old = mine[0] if len(mine) > MAX_CONNECTIONS else None
        else:
            # A device that lost its network may connect again before the old connection ends.
            old = self._devices.get(connection.id)
            self._devices[connection.id] = connection
        if old:
            await self.leave(old)
            await self._close(old, REPLACED)

    async def leave(self, connection: Connection) -> None:
        if connection in self._users:
            self._users.remove(connection)
        if self._devices.get(connection.id) is connection:
            del self._devices[connection.id]
        for call in [c for c in self._calls.values() if connection in (c.caller, c.device)]:
            other = call.device if connection is call.caller else call.caller
            await self._end(call, "disconnected", other)

    async def send(self, connection: Connection, message: dict) -> None:
        try:
            await asyncio.wait_for(
                connection.socket.send_text(json.dumps(message, default=str)), SEND_LIMIT_S
            )
        except (TimeoutError, RuntimeError, WebSocketDisconnect):
            await self._close(connection, 1011)  # its own loop then ends and calls leave()

    @staticmethod
    async def _close(connection: Connection, code: int) -> None:
        try:
            await asyncio.wait_for(connection.socket.close(code), SEND_LIMIT_S)
        except (TimeoutError, RuntimeError, WebSocketDisconnect):
            pass

    async def _end(self, call: Call, reason: str, *tell: Connection) -> None:
        if self._calls.get(call.device_id) is call:
            del self._calls[call.device_id]
            for connection in tell:
                await self.send(connection, {"type": "hangup", "call": call.id, "reason": reason})

    async def receive(self, sender: Connection, text: str) -> None:
        try:
            message = INCOMING.validate_json(text)
        except ValidationError:
            await self.send(sender, {"type": "error", "code": "bad_message", "call": None})
            return
        if isinstance(message, Offer):
            code = await self._offer(sender, message)
        else:
            code = await self._reply(sender, message)
        if code:
            await self.send(sender, {"type": "error", "code": code, "call": message.call})

    async def _offer(self, caller: Connection, offer: Offer) -> str | None:
        if not caller.session:
            return "bad_message"
        if caller.id not in await run_in_threadpool(self._linked_users, offer.device):
            return "not_linked"
        # No await between the checks and the entry, so two callers cannot both get the device.
        device = self._devices.get(offer.device)
        if not device:
            return "device_offline"
        if offer.device in self._calls:
            return "busy"
        if caller not in self._users:  # logged out during the check
            return "not_linked"
        call = self._calls[offer.device] = Call(offer.call, offer.device, caller, device)
        # Once more: a removal before the entry found no call to end, one after it ends this call.
        linked = caller.id in await run_in_threadpool(self._linked_users, offer.device)
        if self._calls.get(offer.device) is not call:
            return None  # ended in the meantime, and the caller has been told
        if not linked:
            del self._calls[offer.device]
            return "not_linked"
        self._loop.call_later(RING_S, lambda: self._run(self._stop_ringing(call)))
        await self.send(device, {**offer.model_dump(exclude={"device"}), "from": caller.name})
        return None

    async def _stop_ringing(self, call: Call) -> None:
        if not call.answered:
            await self._end(call, "no_answer", call.caller, call.device)

    async def _reply(self, sender: Connection, message: Answer | Hangup) -> str | None:
        call = next(
            (c for c in self._calls.values() if c.id == message.call and sender in (c.caller, c.device)), None
        )
        if not call:
            return "no_such_call"
        other = call.device if sender is call.caller else call.caller
        if isinstance(message, Hangup):
            await self._end(call, message.reason, other)
        elif sender is call.device:
            call.answered = True
            await self.send(other, message.model_dump())
        else:
            return "bad_message"
        return None


def _who(app, header: str | None) -> Connection:
    with app.state.pool.connection() as conn:
        if (header or "").partition(" ")[2].startswith("d_"):
            device = find_device(conn, header)
            return Connection(None, device["id"], device["name"], None, device["key_hash"])
        user = find_user(conn, header, app.state.now())
        return Connection(None, user["id"], user["name"], user["token_hash"])


@router.websocket("/signal")
async def signal(socket: WebSocket) -> None:
    hub, header = socket.app.state.hub, socket.headers.get("authorization")
    try:
        connection = await run_in_threadpool(_who, socket.app, header)
    except HTTPException:
        await socket.close(REVOKED)  # before accept(): the client sees HTTP 403
        return
    connection.socket = socket
    await socket.accept()
    await hub.join(connection)
    try:
        # Checked again, because access may have been withdrawn before join().
        await run_in_threadpool(_who, socket.app, header)
        while True:
            text = await socket.receive_text()
            if len(text) > MAX_MESSAGE:
                await socket.close(1009)
                break
            await hub.receive(connection, text)
    except HTTPException:
        await hub._close(connection, REVOKED)
    except (WebSocketDisconnect, RuntimeError, KeyError):  # KeyError: a binary message
        pass
    finally:
        await hub.leave(connection)
        await hub._close(connection, 1000)


@router.get("/turn-credentials")
def turn_credentials(request: Request) -> dict:
    """Temporary login for coturn (its "use-auth-secret" method), for caregivers and devices."""
    state = request.app.state
    caller = _who(request.app, request.headers.get("authorization"))
    if caller.session:
        with state.pool.connection() as conn:
            if not conn.execute("SELECT 1 FROM links WHERE user_id = %s", (caller.id,)).fetchone():
                raise HTTPException(403, "no_device")  # or strangers could use the relay for themselves
    if not state.settings.turn_secret:
        raise HTTPException(503, "turn_not_configured")
    username = f"{int(state.now().timestamp()) + TURN_LIFE_S}:{caller.id}"
    password = hmac.new(state.settings.turn_secret.encode(), username.encode(), hashlib.sha1).digest()
    return {
        "urls": list(state.settings.turn_urls),
        "username": username,
        "credential": base64.b64encode(password).decode(),
        "ttl": TURN_LIFE_S,
    }
