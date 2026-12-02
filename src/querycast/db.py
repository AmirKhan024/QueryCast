"""Database connection helpers."""

import psycopg

from querycast.config import Settings


def connect_reader(settings: Settings) -> psycopg.Connection:
    """Connect as the read-only role. Use this for anything touching a target database."""
    return psycopg.connect(**settings.reader_conninfo())


def connect_admin(settings: Settings) -> psycopg.Connection:
    """Connect as the admin role. Only for data generation on databases we own."""
    return psycopg.connect(**settings.admin_conninfo())


def ping(settings: Settings) -> None:
    """Raise if the database is unreachable through the read-only role."""
    with connect_reader(settings) as conn:
        conn.execute("SELECT 1").fetchone()
