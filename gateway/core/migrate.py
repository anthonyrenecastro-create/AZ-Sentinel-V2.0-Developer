"""Minimal ordered migration runner for AZ Sentinel's PostgreSQL schema.

Applies pending *.sql files from a migrations directory in lexicographic
order, recording each in the schema_migrations table. Idempotent: applied
versions are skipped.

Usage:
    python -m gateway.core.migrate postgresql://user:pass@host:5432/db
"""

from __future__ import annotations

import sys
from pathlib import Path


def apply_migrations(conn, migrations_dir: str = "migrations") -> list[str]:
    """Apply pending migrations on an open psycopg connection. Returns
    the list of newly applied versions."""
    cur = conn.cursor()
    cur.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations ("
        "version TEXT PRIMARY KEY, applied_at TIMESTAMPTZ NOT NULL DEFAULT now())"
    )
    conn.commit()
    cur.execute("SELECT version FROM schema_migrations")
    applied = {r[0] for r in cur.fetchall()}
    cur.close()

    applied_now: list[str] = []
    mig_dir = Path(migrations_dir)
    if not mig_dir.is_dir():
        raise FileNotFoundError(f"migrations directory not found: {migrations_dir}")

    for sql_file in sorted(mig_dir.glob("*.sql")):
        version = sql_file.stem
        if version in applied:
            continue
        sql = sql_file.read_text()
        cur = conn.cursor()
        cur.execute(sql)
        cur.execute(
            "INSERT INTO schema_migrations (version) VALUES (%s)", (version,)
        )
        cur.close()
        conn.commit()
        applied_now.append(version)
    return applied_now


def main() -> int:
    if len(sys.argv) < 2:
        print("usage: python -m gateway.core.migrate <postgresql DSN>")
        return 2
    dsn = sys.argv[1]
    try:
        import psycopg  # type: ignore
    except ImportError:
        print("psycopg 3 is required: pip install 'psycopg[binary]'")
        return 2
    conn = psycopg.connect(dsn)
    applied = apply_migrations(conn)
    conn.close()
    print("Applied migrations:", applied if applied else "(none pending)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
