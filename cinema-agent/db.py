from __future__ import annotations
from __future__ import annotations
"""PostgreSQL connection helper. Every connection is read-only by construction."""
import os
from contextlib import contextmanager

import psycopg2


class DatabaseUnavailable(Exception):
    """The PostgreSQL server could not be reached (not a problem with a query)."""


def _dsn() -> str:
    url = os.environ.get("DATABASE_URL")
    if not url:
        raise DatabaseUnavailable(
            "DATABASE_URL is not set. Copy .env.example to .env and fill it in."
        )
    return url


@contextmanager
def connect():
    """Open a read-only connection with a 5 second statement timeout, and always close it."""
    try:
        conn = psycopg2.connect(
            _dsn(),
            connect_timeout=5,
            options="-c default_transaction_read_only=on -c statement_timeout=5000",
        )
    except psycopg2.OperationalError as exc:
        first_line = str(exc).strip().splitlines()[0] if str(exc).strip() else "connection failed"
        raise DatabaseUnavailable(f"Cannot connect to PostgreSQL: {first_line}") from exc
    try:
        conn.set_session(readonly=True)
        yield conn
    finally:
        conn.close()
