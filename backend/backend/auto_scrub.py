"""Opt-in automatic scrubbing of a user's own uploads (#498).

The setting lives on the user: off, on until a date, or on with no end date.
Ingest asks ``is_on`` once, when it creates a sample, and records the answer on
the sample; nothing here re-reads the setting for a sample that already exists.
"""

from __future__ import annotations

from datetime import date

from backend.database import execute_query, execute_write


def read(user_id: int, conn=None) -> dict:
    """The user's setting as the API shows it. One whose end date passed is off.

    The end date is the last day the setting applies, by the API host's clock:
    the same clock the route checks a new end date against.
    """
    rows = execute_query(
        "SELECT auto_scrub, auto_scrub_until FROM users WHERE id = :id",
        {"id": user_id},
        conn=conn,
    )
    until = rows[0]["auto_scrub_until"] if rows else None
    if not rows or not rows[0]["auto_scrub"] or (until and until < date.today()):
        return {"enabled": False, "until": None}
    return {"enabled": True, "until": until.isoformat() if until else None}


def write(user_id: int, enabled: bool, until: date | None, conn=None) -> None:
    execute_write(
        "UPDATE users SET auto_scrub = :on, auto_scrub_until = :until, updated_at = NOW() "
        "WHERE id = :id RETURNING id",
        {"on": enabled, "until": until if enabled else None, "id": user_id},
        conn=conn,
    )


def is_on(user_id: int, conn=None) -> bool:
    return read(user_id, conn)["enabled"]
