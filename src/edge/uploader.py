"""Sends falls, clips and signs of life to the server. Rules: adr/cloud/*.md.

The event folder is the queue, so nothing is lost by a power cut or without a connection:
  <id>.json          the fall, written by events.py and never changed
  <id>.outcome.json  escalated_at and ok_at, written by checkin.py
  <id>.mp4           the clip
  <id>.sent.json     written here: what the server has confirmed
The falls of this run are also kept in memory, so that a full disk stops no alert.
Two threads, so that a slow clip delays neither the next fall nor the signs of life.
Imports nothing from the detector, so that it can be tested against the real server.
"""

import json
import logging
import os
import random
import threading
import time
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlsplit

import requests

log = logging.getLogger(__name__)

# Chosen limits
HEARTBEAT_S = 60
FRAME_AGE_S = 10  # without a processed frame for this long there is no sign of life
RETRY_MAX_S = 60
LOGIN_RETRY_S = 300  # the server does not accept the key: somebody has to repair it
CLIP_WAIT_S = 5  # how often to look for a clip that is still being written
CLIP_MISSING_S = 120  # after this long it is not expected any more
FOLLOW_S, FOLLOW_MAX_S = 5, 3600  # how often, and how long, to ask whether a caregiver took over
STOP_LIMIT_S = 2
TIMEOUT, CLIP_TIMEOUT = (5, 10), (5, 60)  # seconds to connect and to wait for an answer

SCHEMA = 1
TIMES = ("fall_at", "detected_at", "escalated_at", "ok_at")


class NoServer(Exception):
    """Nothing can be sent at the moment, so the whole pass ends."""

    def __init__(self, why: str, wait_s: float | None = None):
        super().__init__(why)
        self.wait_s = wait_s


class Failed(Exception):
    """This one message failed. It is tried again later, and the others go on."""


def read_key(path: Path) -> str:
    """The device key lies outside the repository, readable only by this user."""
    if path.stat().st_mode & 0o077:
        raise ValueError(f"other users can read {path}; run: chmod 600 {path}")
    key = path.read_text(encoding="utf-8").strip()
    if not key.startswith("d_"):
        raise ValueError(f"{path} does not contain a device key")
    return key


_damaged: set[Path] = set()


def _load(path: Path) -> dict:
    """An absent or damaged file counts as empty."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        if path not in _damaged:  # once per file, not once per pass
            _damaged.add(path)
            log.error("%s cannot be read: %s", path.name, e)
        return {}
    return data if isinstance(data, dict) else {}


class _Clip:
    """A file that stops in the middle of the upload when it may no longer leave the home."""

    def __init__(self, path: Path, allowed: Callable[[], bool]):
        self._file, self._allowed = open(path, "rb"), allowed

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self._file.close()

    def __len__(self) -> int:
        return os.fstat(self._file.fileno()).st_size

    def __iter__(self):  # requests sends only objects with this method as a stream
        while block := self.read(65536):
            yield block

    def read(self, size: int = -1) -> bytes:
        if not self._allowed():
            raise Failed("the person is fine, so the upload is stopped")
        return self._file.read(size)


def _pause(failures: int) -> float:
    """1, 2, 4 ... seconds, with a random part so that devices do not all return at once."""
    return min(RETRY_MAX_S, 2 ** min(failures - 1, 10)) * random.uniform(0.5, 1)


def stored_falls(folder: Path) -> list[tuple[str, dict]]:
    """The falls in the event folder with their outcome, in the form the server expects."""
    found = []
    for path in folder.glob("*.json"):
        if "." in path.stem:  # .outcome or .sent
            continue
        event = _load(path)
        if event.get("type") != "fall":
            continue
        outcome = _load(path.with_name(f"{path.stem}.outcome.json"))
        report = {"schema": event.get("schema"), "type": "fall"}
        report |= {name: event.get(name) or outcome.get(name) for name in TIMES}
        found.append((path.stem, report))
    return found


class Uploader:
    def __init__(self, folder: Path, url: str, key: str):
        address = urlsplit(url)
        if address.scheme != "https" and address.hostname not in ("127.0.0.1", "localhost"):
            raise ValueError("the server address must start with https://")
        self._folder, self._url, self._key = folder, url.rstrip("/"), key
        self._last_frame = float("-inf")
        self._next_heartbeat = 0.0
        # (kind, event id): (failures so far, time of the next attempt, the report that failed)
        self._later: dict[tuple[str, str], tuple[int, float, dict]] = {}
        self._missing: dict[str, float] = {}  # event id: since when its clip is awaited
        self._files = threading.Lock()  # for writing <id>.sent.json
        self._lock = threading.Lock()  # for the next three; never held while the disk is used
        self._memory: dict[str, dict] = {}  # event id: times that are newer than the files
        self._notes: dict[str, dict] = {}  # event id: content of <id>.sent.json
        self._followed: dict[str, tuple[float, float]] = {}  # event id: next question, end
        # Called with (event id, report, state) after every answer of the server, in our thread.
        self.on_state: Callable[[str, dict, str], None] = lambda *_: None
        self._stop = threading.Event()
        self._wake = {"reports": threading.Event(), "clips": threading.Event()}
        self._threads = [
            threading.Thread(
                target=self._loop, args=("reports", self._send_reports), name="reports", daemon=True
            ),
            threading.Thread(
                target=self._loop, args=("clips", self._send_clips), name="clips-upload", daemon=True
            ),
        ]

    # ---------- called from other threads: they only set values ----------

    def frame_processed(self) -> None:
        self._last_frame = time.monotonic()

    def wake(self) -> None:
        """Something new lies in the folder."""
        for event in self._wake.values():
            event.set()

    def update(self, event_id: str, **times: str) -> None:
        """Sends these times at once, whether or not they could be stored."""
        with self._lock:
            self._memory.setdefault(event_id, {}).update(times)
        self.wake()

    def follow(self, event_id: str) -> None:
        """Asks the server again and again, until a caregiver has taken over the fall."""
        now = time.monotonic()
        with self._lock:
            self._followed[event_id] = (now + FOLLOW_S, now + FOLLOW_MAX_S)

    def start(self) -> None:
        for thread in self._threads:
            thread.start()

    def close(self) -> None:
        """What is not sent yet stays in the folder."""
        self._stop.set()
        self.wake()
        end = time.monotonic() + STOP_LIMIT_S
        for thread in self._threads:
            if thread.ident:
                thread.join(max(0, end - time.monotonic()))

    # ---------- threads ----------

    def _loop(self, name: str, work) -> None:
        try:
            # Lower priority than the detector. On Linux this applies to this thread only.
            os.setpriority(os.PRIO_PROCESS, threading.get_native_id(), 10)
        except OSError as e:
            log.warning("%s run at normal priority: %s", name, e)
        failures = 0
        with requests.Session() as session:
            session.headers["Authorization"] = f"Bearer {self._key}"
            session.trust_env = False  # no proxy, and no other login from a .netrc file
            while not self._stop.is_set():
                self._wake[name].clear()
                if self._stop.is_set():  # close() may have come between the two lines above
                    break
                try:
                    wait = work(session)
                    if failures:
                        log.info("%s: the server answers again", name)
                    failures = 0
                except NoServer as e:
                    failures += 1
                    wait = e.wait_s or _pause(failures)
                    if failures == 1:  # once per outage, not once per attempt
                        log.warning("%s: %s; trying again until it works", name, e)
                except Exception:
                    failures += 1
                    wait = RETRY_MAX_S
                    log.exception("%s: unexpected error", name)
                self._wake[name].wait(wait)

    def _request(self, session, method: str, path: str, timeout=TIMEOUT, **content) -> requests.Response:
        try:
            # Redirects are not followed: the key goes only to the configured address.
            answer = session.request(
                method, f"{self._url}/v1{path}", timeout=timeout, allow_redirects=False, **content
            )
        except requests.RequestException as e:
            raise NoServer(f"no connection ({type(e).__name__})") from None
        code = answer.status_code
        if code == 401:
            raise NoServer("the server does not accept the device key", LOGIN_RETRY_S)
        if code in (429, 502, 503, 504):
            raise NoServer(f"the server is not ready ({code})")
        return answer

    def _events(self) -> list[tuple[str, dict]]:
        """All falls, the newest first: it is the most urgent. Memory wins over the files."""
        found = dict(stored_falls(self._folder))
        with self._lock:
            for event_id, times in self._memory.items():
                empty = {"schema": SCHEMA, "type": "fall", **dict.fromkeys(TIMES)}
                found[event_id] = {**found.get(event_id, empty), **times}
        return sorted(found.items(), key=lambda item: str(item[1]["detected_at"]), reverse=True)

    def _sent(self, event_id: str) -> dict:
        stored = _load(self._folder / f"{event_id}.sent.json")
        with self._lock:
            return {**stored, **self._notes.get(event_id, {})}

    def _note(self, event_id: str, **values) -> None:
        path = self._folder / f"{event_id}.sent.json"
        with self._files:
            with self._lock:
                self._notes.setdefault(event_id, {}).update(values)
                notes = dict(self._notes[event_id])
            part = path.with_suffix(".new")
            try:
                part.write_text(json.dumps({**_load(path), **notes}), encoding="utf-8")
                os.replace(part, path)
            except OSError as e:  # after a restart it is sent again, which does no harm
                log.error("%s could not be written: %s", path.name, e)

    def _each(self, kind: str, send, events: list) -> float:
        """Calls send() for every event that is due. Returns the seconds until the next retry."""
        for event_id, report in events:
            if self._stop.is_set():
                break
            key = (kind, event_id)
            failures, due, failed = self._later.get(key, (0, 0.0, report))
            if time.monotonic() < due and failed == report:  # a changed report never waits
                continue
            try:
                send(event_id, report)
                self._later.pop(key, None)
            except (Failed, OSError) as e:  # OSError: the disk is full, or a file has just gone
                self._later[key] = (failures + 1, time.monotonic() + _pause(failures + 1), report)
                if not failures:
                    log.error("%s of fall %s: %s; trying again later", kind, event_id, e)
        waiting = [due for (k, _), (_, due, _) in self._later.items() if k == kind]
        return max(0.05, min(waiting) - time.monotonic()) if waiting else HEARTBEAT_S

    def _due_questions(self) -> set[str]:
        """Followed falls whose state is asked now. Moves every due time on, whatever then happens."""
        now = time.monotonic()
        with self._lock:
            self._followed = {i: (due, end) for i, (due, end) in self._followed.items() if now < end}
            due_now = {i for i, (due, _) in self._followed.items() if now >= due}
            for event_id in due_now:
                self._followed[event_id] = (now + FOLLOW_S, self._followed[event_id][1])
        return due_now

    def _unfollow(self, event_id: str) -> None:
        with self._lock:
            self._followed.pop(event_id, None)

    def _send_reports(self, session) -> float:
        ask_again = self._due_questions()

        def send(event_id: str, report: dict) -> None:
            sent = self._sent(event_id)
            if report == sent.get("refused"):
                return
            if report == sent.get("report") and event_id not in ask_again:
                return
            answer = self._request(session, "PUT", f"/device/incidents/{event_id}", json=report)
            if answer.status_code == 200:
                # The state is read first: a page of some other server is no confirmation.
                try:
                    state = answer.json()["state"]
                except (ValueError, KeyError, TypeError):
                    raise Failed("the answer is not from our server") from None
                if report != sent.get("report") or state != sent.get("state"):
                    self._note(event_id, report=report, state=state)
                if report != sent.get("report"):
                    log.info("fall %s reported: %s", event_id, state)
                    self._wake["clips"].set()
                if state in ("handled", "closed") or report["ok_at"]:
                    self._unfollow(event_id)
                self.on_state(event_id, report, state)
            elif answer.status_code == 422:
                # Repeating it would not help. A new outcome makes a new report, which is tried.
                self._note(event_id, refused=report)
                self._unfollow(event_id)
                log.error("the server cannot use fall %s: %s", event_id, answer.text[:200])
            else:  # also for a wrong address: nothing is given up because of a wrong setting
                raise Failed(f"unexpected answer {answer.status_code}")

        retry = self._each("report", send, self._events())
        with self._lock:
            # A fall that waits after an error is not asked about before its next attempt.
            due = [t for i, (t, _) in self._followed.items() if ("report", i) not in self._later]
        if due:
            retry = min(retry, max(0.05, min(due) - time.monotonic()))
        now = time.monotonic()
        if now - self._last_frame >= FRAME_AGE_S:
            return min(retry, FRAME_AGE_S)  # soon again, because the camera may come back
        if now >= self._next_heartbeat:
            code = self._request(session, "POST", "/device/heartbeat").status_code
            if code != 204:
                raise NoServer(f"unexpected answer {code} to a sign of life; is the address right?")
            self._next_heartbeat = now + HEARTBEAT_S
        return min(retry, max(0.1, self._next_heartbeat - time.monotonic()))

    def _is_fine(self, event_id: str) -> bool:
        """ "I'm OK" was pressed, perhaps only milliseconds ago."""
        with self._lock:
            return bool(self._memory.get(event_id, {}).get("ok_at"))

    def _may_leave(self, event_id: str, report: dict, sent: dict) -> bool:
        """Only after an escalation that the server knows, and never after "I'm OK"."""
        outcome = _load(self._folder / f"{event_id}.outcome.json")  # read now: it may be seconds old
        if (
            report["ok_at"]
            or outcome.get("ok_at")
            or self._is_fine(event_id)
            or sent.get("state") == "dismissed"
        ):
            return False
        return bool(report["escalated_at"] and sent.get("report") == report and not sent.get("clip"))

    def _send_clips(self, session) -> float:
        awaited = False

        def send(event_id: str, report: dict) -> None:
            nonlocal awaited
            sent = self._sent(event_id)
            if not self._may_leave(event_id, report, sent):
                return
            clip = self._folder / f"{event_id}.mp4"
            if not clip.exists():
                since = self._missing.setdefault(event_id, time.monotonic())
                if time.monotonic() - since > CLIP_MISSING_S:
                    self._note(event_id, clip="missing")
                    log.error("fall %s has no clip", event_id)
                awaited = True
                return
            with _Clip(clip, lambda: not self._is_fine(event_id)) as file:
                answer = self._request(
                    session,
                    "PUT",
                    f"/device/incidents/{event_id}/clip",
                    CLIP_TIMEOUT,
                    data=file,
                    headers={"Content-Type": "video/mp4"},
                )
            code = answer.status_code
            if code == 204:
                self._note(event_id, clip="sent")
                log.info("clip %s sent", event_id)
            elif code in (404, 409) and not sent.get("resent"):
                # The server may have lost the fall, for example after restoring a backup.
                self._note(event_id, report=None, resent=True)
                self._wake["reports"].set()
                raise Failed(f"not accepted yet ({code}), so the fall is reported again")
            elif code in (404, 409, 410, 413):
                self._note(event_id, clip=f"refused: {code}")
                log.warning("the server does not want clip %s: %d", event_id, code)
            else:
                raise Failed(f"unexpected answer {code}")

        retry = self._each("clip", send, self._events())
        return min(retry, CLIP_WAIT_S) if awaited else retry
