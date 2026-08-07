"""Connection pool and migration runner.

ponytail: numbered .sql files applied in order, recorded in a table. A fresh database
migrates reproducibly, which is all the plan asks for. Swap in Alembic if the schema
ever needs branching or auto-generated downgrades.
"""

from __future__ import annotations

import os
import pathlib

from psycopg_pool import ConnectionPool
from psycopg.rows import dict_row

MIGRATIONS_DIR = pathlib.Path(__file__).parent / "migrations"

DEFAULT_DSN = "postgresql://paas:paas-dev-only@127.0.0.1:5434/paas"

_pool: ConnectionPool | None = None


def dsn() -> str:
    return os.environ.get("PAAS_DATABASE_URL", DEFAULT_DSN)


def pool() -> ConnectionPool:
    global _pool
    if _pool is None:
        _pool = ConnectionPool(dsn(), min_size=1, max_size=10, kwargs={"row_factory": dict_row}, open=True)
        _pool.wait(timeout=10)
    return _pool


def close_pool() -> None:
    global _pool
    if _pool is not None:
        _pool.close()
        _pool = None


def migrate(target_dsn: str | None = None) -> list[str]:
    """Apply every unapplied migration in filename order. Returns the ones applied."""
    import psycopg

    applied: list[str] = []
    with psycopg.connect(target_dsn or dsn()) as conn:
        conn.execute(
            "create table if not exists schema_migrations ("
            "  filename text primary key, applied_at timestamptz not null default now())"
        )
        conn.commit()
        done = {r[0] for r in conn.execute("select filename from schema_migrations")}

        for path in sorted(MIGRATIONS_DIR.glob("*.sql")):
            if path.name in done:
                continue
            # Each migration is one transaction: it applies fully or not at all.
            with conn.transaction():
                conn.execute(path.read_text())
                conn.execute(
                    "insert into schema_migrations (filename) values (%s)", (path.name,)
                )
            applied.append(path.name)
    return applied


if __name__ == "__main__":
    for name in migrate():
        print(f"applied {name}")
    print("schema up to date")
