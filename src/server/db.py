"""PostgreSQL: connection pool and migrations. SQL is written by hand, always with parameters."""

from pathlib import Path

from psycopg import Connection
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

MIGRATIONS = Path(__file__).with_name("migrations")


def make_pool(dsn: str) -> ConnectionPool:
    """Closed until open() is called. `with pool.connection()` is one transaction."""
    return ConnectionPool(
        dsn,
        min_size=1,
        max_size=5,
        open=False,
        timeout=10,
        check=ConnectionPool.check_connection,  # finds out when PostgreSQL was restarted
        kwargs={"row_factory": dict_row, "options": "-c timezone=UTC"},
    )


def migrate(conn: Connection, folder: Path = MIGRATIONS) -> list[str]:
    """Applies the SQL files that have not been applied yet, in order of their names."""
    conn.execute("CREATE TABLE IF NOT EXISTS schema_version (name text PRIMARY KEY)")
    conn.execute("LOCK TABLE schema_version")
    done = {row["name"] for row in conn.execute("SELECT name FROM schema_version")}
    new = [path for path in sorted(folder.glob("*.sql")) if path.name not in done]
    for path in new:
        conn.execute(path.read_text(encoding="utf-8"))
        conn.execute("INSERT INTO schema_version VALUES (%s)", (path.name,))
    return [path.name for path in new]
