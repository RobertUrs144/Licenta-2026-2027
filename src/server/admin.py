"""Tasks that only I do, on the server itself.

admin.py add-device "Living room"     prints the device key and the code for the owner, once
admin.py rotate-key DEVICE_ID         a new key; the old one stops working
admin.py owner-code DEVICE_ID         a new code, for a device without an owner
admin.py reset-password USERNAME      prints a new password and ends all sessions
admin.py delete-device DEVICE_ID      with its incidents; the clips follow within about an hour
admin.py list-devices
"""

import argparse
import secrets
import sys
from datetime import UTC, datetime
from uuid import UUID, uuid4

import psycopg
from psycopg import Connection
from psycopg.rows import dict_row

from accounts import add_code
from app import settings_from_environment
from auth import digest, hash_password, new_token
from db import migrate


class Failed(Exception):
    pass


def add_device(conn: Connection, name: str) -> None:
    device_id, key, now = uuid4(), new_token("d"), datetime.now(UTC)
    conn.execute(
        "INSERT INTO devices (id, name, key_hash, created_at) VALUES (%s, %s, %s, %s)",
        (device_id, name, digest(key), now),
    )
    print(f"device id:  {device_id}\ndevice key: {key}\n(store the key on the device; it is not shown again)")
    _print_code(add_code(conn, device_id, True, now))


def _print_code(code: dict) -> None:
    print(f"owner code: {code['code']} (works once, until {code['expires_at']:%Y-%m-%d %H:%M} UTC)")


def rotate_key(conn: Connection, device_id: str) -> None:
    key = new_token("d")
    if not conn.execute(
        "UPDATE devices SET key_hash = %s WHERE id = %s", (digest(key), UUID(device_id))
    ).rowcount:
        raise Failed("no such device")
    print(f"new device key: {key}\nopen connections with the old key end within a minute")


def owner_code(conn: Connection, device_id: str) -> None:
    if not conn.execute("SELECT 1 FROM devices WHERE id = %s", (UUID(device_id),)).fetchone():
        raise Failed("no such device")
    if conn.execute("SELECT 1 FROM links WHERE device_id = %s AND is_owner", (UUID(device_id),)).fetchone():
        raise Failed("the device has an owner, who can create codes in the app")
    _print_code(add_code(conn, UUID(device_id), True, datetime.now(UTC)))


def reset_password(conn: Connection, username: str) -> None:
    password = secrets.token_urlsafe(12)
    user = conn.execute(
        "UPDATE users SET password_hash = %s WHERE username = %s RETURNING id",
        (hash_password(password), username.lower()),
    ).fetchone()
    if not user:
        raise Failed("no such user")
    conn.execute("DELETE FROM sessions WHERE user_id = %s", (user["id"],))
    print(f"new password: {password}\nopen connections end within a minute")


def delete_device(conn: Connection, device_id: str) -> None:
    if not conn.execute("DELETE FROM devices WHERE id = %s", (UUID(device_id),)).rowcount:
        raise Failed("no such device")
    print("deleted")


def list_devices(conn: Connection) -> None:
    for row in conn.execute("SELECT id, name, last_seen_at FROM devices ORDER BY name, id"):
        print(row["id"], row["name"], row["last_seen_at"] or "never seen")


COMMANDS = {
    "add-device": (add_device, "name"),
    "rotate-key": (rotate_key, "device_id"),
    "owner-code": (owner_code, "device_id"),
    "reset-password": (reset_password, "username"),
    "delete-device": (delete_device, "device_id"),
    "list-devices": (list_devices, None),
}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    for name, (_, argument) in COMMANDS.items():
        command = commands.add_parser(name)
        if argument:
            command.add_argument("value", metavar=argument.upper())
    args = parser.parse_args(argv)
    function, argument = COMMANDS[args.command]
    try:
        with psycopg.connect(settings_from_environment().dsn, row_factory=dict_row) as conn:
            migrate(conn)
            function(conn, *([args.value] if argument else []))
    except (Failed, ValueError, psycopg.OperationalError) as e:
        print(f"failed: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
