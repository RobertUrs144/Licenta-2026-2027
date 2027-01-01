"""Falls reported by the devices, what caregivers do with them, and their clips.

Rules: adr/cloud/backend-and-database.md and adr/cloud/clip-storage-and-retention.md.
"""

import asyncio
import logging
import os
import shutil
import tempfile
import time
from datetime import timedelta
from pathlib import Path
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse
from psycopg import Connection
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from accounts import OFFLINE_AFTER
from auth import Device, User, require_link

log = logging.getLogger(__name__)
router = APIRouter()

SILENT_AFTER = timedelta(seconds=60)  # user decision: a fall without an outcome is escalated
KEEP_CLIPS = timedelta(days=7)  # user decision
MAX_CLIP_BYTES = 20_000_000  # chosen; the real size is to be measured
UPLOAD_LIMIT_S = 300  # chosen
MIN_FREE_BYTES = 1_000_000_000  # chosen: the database needs space on the same disk
LEFTOVER_S = 600  # chosen: longer than an upload; then files without an incident are deleted

COLUMNS = (
    "incidents.id, incidents.device_id, fall_at, detected_at, escalated_at, ok_at, received_at, state,"
    " handled_at, closed_at, handler.name AS handled_by, closer.name AS closed_by,"
    " clip_uploaded_at IS NOT NULL AND clip_deleted_at IS NULL AS has_clip"
    " FROM incidents LEFT JOIN users handler ON handler.id = handled_by"
    " LEFT JOIN users closer ON closer.id = closed_by"
)


class Report(BaseModel):
    """The whole incident as the device knows it. Times come from the clock of the device."""

    model_config = ConfigDict(extra="forbid")
    version: Literal[1] = Field(alias="schema")
    type: Literal["fall"]
    fall_at: AwareDatetime
    detected_at: AwareDatetime
    escalated_at: AwareDatetime | None
    ok_at: AwareDatetime | None


@router.post("/device/heartbeat", status_code=204)
def heartbeat(device: Device, request: Request) -> None:
    state = request.app.state
    with state.pool.connection() as conn:
        back = _seen(conn, device["id"], state.now())
    if back:
        state.hub.changed(device["id"])


def _seen(conn: Connection, device_id: UUID, now) -> bool:
    """Notes a contact. Returns True if the device had been reported as offline."""
    old = conn.execute(
        "SELECT offline_notified_at FROM devices WHERE id = %s FOR UPDATE", (device_id,)
    ).fetchone()
    conn.execute(
        "UPDATE devices SET last_seen_at = %s, offline_notified_at = NULL WHERE id = %s", (now, device_id)
    )
    return bool(old and old["offline_notified_at"])


@router.put("/device/incidents/{incident_id}")
def report(incident_id: UUID, body: Report, device: Device, request: Request) -> dict:
    """Creates or completes an incident. Times that are already known never change."""
    state = request.app.state
    with state.pool.connection() as conn:
        _seen(conn, device["id"], state.now())
        conn.execute(
            "INSERT INTO incidents (id, device_id, fall_at, detected_at, received_at, state)"
            " VALUES (%s, %s, %s, %s, %s, 'detected') ON CONFLICT (id) DO NOTHING",
            (incident_id, device["id"], body.fall_at, body.detected_at, state.now()),
        )
        old = conn.execute("SELECT * FROM incidents WHERE id = %s FOR UPDATE", (incident_id,)).fetchone()
        if not old or old["device_id"] != device["id"]:
            raise HTTPException(404, "not_found")
        new_state = old["state"]
        if new_state == "detected" and (body.escalated_at or body.ok_at):
            new_state = "escalated" if body.escalated_at else "dismissed"
        new = conn.execute(
            "UPDATE incidents SET state = %s,"
            " escalated_at = coalesce(escalated_at, %s), ok_at = coalesce(ok_at, %s)"
            " WHERE id = %s RETURNING *",
            (new_state, body.escalated_at, body.ok_at, incident_id),
        ).fetchone()
        withdrawn = new["ok_at"] and new["clip_uploaded_at"] and not new["clip_deleted_at"]
        if withdrawn:  # "I'm OK" came after the upload: no video is kept
            conn.execute(
                "UPDATE incidents SET clip_deleted_at = %s WHERE id = %s", (state.now(), incident_id)
            )
    if withdrawn:
        try:
            clip_path(state.clips, incident_id).unlink(missing_ok=True)
        except OSError:
            log.exception("a clip could not be deleted; the periodic job tries again")
    if new["state"] == "escalated" and old["state"] == "detected":
        state.hub.alert(device["id"], incident_id)
    elif new["state"] != "detected" and new != old:
        state.hub.changed(device["id"], incident_id)
    return {"state": new["state"]}


@router.get("/incidents")
def incidents(
    user: User,
    request: Request,
    device: UUID | None = None,
    before: AwareDatetime | None = None,
    limit: int = Query(50, ge=1, le=200),
) -> list[dict]:
    """Newest first, in all states. `before` is the detected_at of the last one already shown."""
    with request.app.state.pool.connection() as conn:
        if device:
            require_link(conn, user["id"], device)
        return conn.execute(
            f"SELECT {COLUMNS} JOIN links ON links.device_id = incidents.device_id AND links.user_id = %s"
            " WHERE (%s::uuid IS NULL OR incidents.device_id = %s)"
            " AND (%s::timestamptz IS NULL OR detected_at < %s)"
            " ORDER BY detected_at DESC, incidents.id LIMIT %s",
            (user["id"], device, device, before, before, limit),
        ).fetchall()


def _linked_incident(conn: Connection, incident_id: UUID, user: dict) -> dict:
    row = conn.execute("SELECT * FROM incidents WHERE id = %s", (incident_id,)).fetchone()
    if not row:
        raise HTTPException(404, "not_found")
    require_link(conn, user["id"], row["device_id"])
    return row


def _shown(conn: Connection, incident_id: UUID) -> dict:
    return conn.execute(f"SELECT {COLUMNS} WHERE incidents.id = %s", (incident_id,)).fetchone()


@router.get("/incidents/{incident_id}")
def incident(incident_id: UUID, user: User, request: Request) -> dict:
    with request.app.state.pool.connection() as conn:
        _linked_incident(conn, incident_id, user)
        return _shown(conn, incident_id)


@router.post("/incidents/{incident_id}/handle")
def handle(incident_id: UUID, user: User, request: Request) -> dict:
    return _advance(request, incident_id, user, "escalated", "handled")


@router.post("/incidents/{incident_id}/close")
def close(incident_id: UUID, user: User, request: Request) -> dict:
    return _advance(request, incident_id, user, "handled", "closed")


def _advance(request: Request, incident_id: UUID, user: dict, old: str, new: str) -> dict:
    """One conditional update, so that only the first of two caregivers succeeds."""
    state = request.app.state
    with state.pool.connection() as conn:
        row = _linked_incident(conn, incident_id, user)
        changed = conn.execute(
            f"UPDATE incidents SET state = %s, {new}_by = %s, {new}_at = %s WHERE id = %s AND state = %s",
            (new, user["id"], state.now(), incident_id, old),
        ).rowcount
        if not changed:
            row = _linked_incident(conn, incident_id, user)
            if row["state"] != new or row[f"{new}_by"] != user["id"]:  # repeating your own action is fine
                raise HTTPException(409, "wrong_state")
        result = _shown(conn, incident_id)
    if changed:
        state.hub.changed(row["device_id"], incident_id)
    return result


# ---------- clips ----------


def clip_path(folder: Path, incident_id: UUID) -> Path:
    return folder / f"{incident_id}.mp4"


def _check_upload(conn: Connection, incident_id: UUID, device_id: UUID, lock: bool = False) -> bool:
    """Returns True if the clip is wanted, False if it is already here. Raises if it is refused."""
    row = conn.execute(
        "SELECT * FROM incidents WHERE id = %s" + (" FOR UPDATE" if lock else ""), (incident_id,)
    ).fetchone()
    if not row or row["device_id"] != device_id:
        raise HTTPException(404, "not_found")
    if row["clip_deleted_at"]:
        raise HTTPException(410, "clip_deleted")
    if row["ok_at"] or row["state"] not in ("escalated", "handled", "closed"):
        raise HTTPException(409, "clip_not_wanted")
    return row["clip_uploaded_at"] is None


@router.put("/device/incidents/{incident_id}/clip", status_code=204, max_body_size=MAX_CLIP_BYTES)
async def put_clip(incident_id: UUID, device: Device, request: Request) -> None:
    state = request.app.state
    length = request.headers.get("content-length", "")
    if not length.isascii() or not length.isdigit():
        raise HTTPException(411, "length_required")
    if int(length) > MAX_CLIP_BYTES:
        raise HTTPException(413, "clip_too_large")

    def check() -> bool:
        if shutil.disk_usage(state.clips).free < MIN_FREE_BYTES:
            raise HTTPException(507, "disk_full")
        with state.pool.connection() as conn:
            return _check_upload(conn, incident_id, device["id"])

    if not await run_in_threadpool(check):
        return
    # mkstemp gives every upload its own file, which only this user can read.
    handle, name = await run_in_threadpool(tempfile.mkstemp, ".part", f"{incident_id}.", state.clips)
    part = Path(name)
    try:
        with open(handle, "wb") as file:
            start, received = b"", 0
            async with asyncio.timeout(UPLOAD_LIMIT_S):
                async for chunk in request.stream():
                    received += len(chunk)
                    if received > int(length):
                        break
                    start = (start + chunk[:12])[:12]
                    await run_in_threadpool(file.write, chunk)
            await run_in_threadpool(lambda: (file.flush(), os.fsync(file.fileno())))
        if received != int(length) or start[4:8] != b"ftyp":
            raise HTTPException(400, "not_a_complete_mp4")

        def finish() -> bool:
            with state.pool.connection() as conn:
                # Again and locked: "I'm OK" may have arrived during the upload.
                if not _check_upload(conn, incident_id, device["id"], lock=True):
                    return False
                part.rename(clip_path(state.clips, incident_id))
                conn.execute(
                    "UPDATE incidents SET clip_uploaded_at = %s WHERE id = %s", (state.now(), incident_id)
                )
                return True

        if await run_in_threadpool(finish):
            state.hub.changed(device["id"], incident_id)
    except TimeoutError:
        raise HTTPException(408, "upload_too_slow") from None
    finally:
        part.unlink(missing_ok=True)


@router.get("/incidents/{incident_id}/clip")
def get_clip(incident_id: UUID, user: User, request: Request) -> FileResponse:
    state = request.app.state
    with state.pool.connection() as conn:
        row = _linked_incident(conn, incident_id, user)
    if row["clip_deleted_at"]:
        raise HTTPException(410, "clip_deleted")
    path = clip_path(state.clips, incident_id)
    if not row["clip_uploaded_at"] or not path.exists():
        raise HTTPException(404, "no_clip")
    return FileResponse(path, media_type="video/mp4", headers={"Cache-Control": "no-store"})


# ---------- periodic job ----------


def housekeeping(state) -> None:
    """Runs every 30 s: silent falls, offline devices, old clips, expired sessions and codes.

    Also repeats every alert that could not be sent, for example because the database was down.
    """
    now = state.now()
    # After a start the devices first get time to report, or an outage would report all of them.
    may_be_offline = now - state.started_at >= OFFLINE_AFTER
    with state.pool.connection() as conn:
        conn.execute(
            "UPDATE incidents SET state = 'escalated' WHERE state = 'detected' AND received_at <= %s",
            (now - SILENT_AFTER,),
        )
        falls = conn.execute(
            "SELECT id, device_id FROM incidents WHERE state = 'escalated' AND alerted_at IS NULL"
        ).fetchall()
        offline = conn.execute(
            "SELECT id FROM devices WHERE %s AND last_seen_at <= %s AND offline_notified_at IS NULL",
            (may_be_offline, now - OFFLINE_AFTER),
        ).fetchall()
    for row in falls:
        state.hub.alert(row["device_id"], row["id"])
    for row in offline:
        state.hub.alert(row["id"], None)
    state.hub.check_access()

    with state.pool.connection() as conn:
        conn.execute(
            "UPDATE incidents SET clip_deleted_at = %s"
            " WHERE clip_uploaded_at <= %s AND clip_deleted_at IS NULL",
            (now, now - KEEP_CLIPS),
        )
        conn.execute("DELETE FROM sessions WHERE expires_at <= %s", (now,))
        conn.execute("DELETE FROM pairing_codes WHERE expires_at <= %s", (now,))
    _delete_files(state)


def _delete_files(state) -> None:
    """Deletes expired clips, clips of deleted incidents and broken uploads. Failures are tried again."""
    files = list(state.clips.iterdir())
    with state.pool.connection() as conn:
        rows = conn.execute(
            "SELECT id, clip_deleted_at FROM incidents WHERE clip_uploaded_at IS NOT NULL"
        ).fetchall()
    keep = {f"{row['id']}.mp4" for row in rows if not row["clip_deleted_at"]}
    expired = {f"{row['id']}.mp4" for row in rows if row["clip_deleted_at"]}
    for path in files:
        try:
            if path.name in expired or (
                path.name not in keep and time.time() - path.stat().st_mtime > LEFTOVER_S
            ):
                path.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            log.exception("a clip could not be deleted")
