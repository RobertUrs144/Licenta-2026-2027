"""The server: accounts, incidents, clips and call setup in one process.

Started by systemd with `python app.py`. Exactly one worker, because connections, calls and
attempt limits live in the memory of this process.
"""

import asyncio
import logging
import os
from collections.abc import Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import psycopg
import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from psycopg_pool import PoolTimeout
from starlette.concurrency import run_in_threadpool

import accounts
import incidents
import live
from auth import Limiter
from db import make_pool, migrate

log = logging.getLogger("server")

JOB_INTERVAL_S = 30
MAX_BODY_BYTES = 64 * 1024  # chosen; the clip upload has its own limit


@dataclass(frozen=True)
class Settings:
    dsn: str
    clips: Path
    turn_secret: str | None = field(default=None, repr=False)
    turn_urls: tuple[str, ...] = ()


def _utc_now() -> datetime:
    return datetime.now(UTC)


async def _job(state) -> None:
    while True:
        await asyncio.sleep(JOB_INTERVAL_S)
        try:
            await run_in_threadpool(incidents.housekeeping, state)
        except Exception:
            log.exception("the periodic job failed and is tried again")


def create_app(settings: Settings, now: Callable[[], datetime] = _utc_now) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        state = app.state
        settings.clips.mkdir(parents=True, exist_ok=True, mode=0o700)
        await run_in_threadpool(state.pool.open, True)
        with state.pool.connection() as conn:
            migrate(conn)
        state.started_at = now()
        state.hub.start()
        job = asyncio.create_task(_job(state))
        try:
            yield
        finally:
            job.cancel()
            await asyncio.gather(job, return_exceptions=True)
            await state.hub.stop()
            await run_in_threadpool(state.pool.close)

    # No public description of the interface.
    app = FastAPI(
        lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None, max_body_size=MAX_BODY_BYTES
    )
    app.state.settings, app.state.clips, app.state.now = settings, settings.clips, now
    app.state.pool = make_pool(settings.dsn)
    app.state.limiter = Limiter()
    app.state.hub = live.Hub(app.state.pool, now)
    for module in (accounts, incidents, live):
        app.include_router(module.router, prefix="/v1")

    @app.exception_handler(RequestValidationError)
    def bad_input(request: Request, error: RequestValidationError) -> JSONResponse:
        """Says which field is wrong, but never repeats the input: it may be a password."""
        fields = [{"field": ".".join(map(str, e["loc"])), "problem": e["type"]} for e in error.errors()]
        return JSONResponse({"detail": "bad_input", "fields": fields}, 422)

    @app.exception_handler(psycopg.DataError)
    def not_storable(request: Request, error: psycopg.DataError) -> JSONResponse:
        """Text that PostgreSQL cannot store, such as a zero byte."""
        return JSONResponse({"detail": "bad_input"}, 422)

    @app.exception_handler(PoolTimeout)
    @app.exception_handler(psycopg.OperationalError)
    def database_down(request: Request, error: Exception) -> JSONResponse:
        log.error("database: %s", type(error).__name__)
        return JSONResponse({"detail": "database"}, 503, {"Retry-After": "5"})

    @app.get("/healthz")
    def healthy(request: Request) -> dict:
        try:
            with request.app.state.pool.connection(timeout=2) as conn:
                conn.execute("SELECT 1")
        except (psycopg.Error, PoolTimeout):
            raise HTTPException(503, "database") from None
        return {"status": "ok"}

    return app


def settings_from_environment() -> Settings:
    """Secrets come as files that only root can read, passed on by systemd."""
    secret = (
        Path(os.environ["CREDENTIALS_DIRECTORY"], "turn_secret")
        if "CREDENTIALS_DIRECTORY" in os.environ
        else None
    )
    return Settings(
        dsn=os.environ.get("SERVER_DSN", "dbname=fall"),
        clips=Path(os.environ.get("SERVER_CLIPS", "/var/lib/fall-server/clips")),
        turn_secret=secret.read_text().strip() if secret and secret.exists() else None,
        turn_urls=tuple(os.environ.get("SERVER_TURN_URLS", "").split()),
    )


def main() -> None:
    logging.basicConfig(level="INFO", format="%(levelname)s %(name)s: %(message)s")
    uvicorn.run(
        create_app(settings_from_environment()),
        host="127.0.0.1",  # only Caddy on the same machine connects
        port=8000,
        log_config=None,
        log_level="warning",  # below that, uvicorn logs the address of every WebSocket client
        access_log=False,
        ws_max_size=live.MAX_MESSAGE,
        ws_per_message_deflate=False,  # the relay of M7 forwards messages without compression
        limit_concurrency=300,  # chosen
    )


if __name__ == "__main__":
    main()
