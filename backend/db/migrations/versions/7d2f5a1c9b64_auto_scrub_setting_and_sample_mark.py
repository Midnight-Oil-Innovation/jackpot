"""A user's automatic-scrubbing setting, and the mark it leaves on a sample.

Ticket #498. ``users.auto_scrub`` with ``auto_scrub_until`` is the setting: off,
on until a date (inclusive), or on with no end date. A date that has passed
reads as off; nothing rewrites the row when it does.

``samples.auto_scrub_status`` is the answer ingest recorded when the sample was
created, and afterwards where the sample stands with the scrubber queue. NULL
means its uploader had the setting off. ``auto_scrub_by_id`` is that uploader,
kept apart from ``owner_id`` because a run is launched as the person who opted
in, whoever owns the sample by then.

Revision ID: 7d2f5a1c9b64
Revises: e4b19a6c2d08
Create Date: 2026-12-31
"""

from collections.abc import Sequence

from alembic import op

revision: str = "7d2f5a1c9b64"  # pragma: allowlist secret
down_revision: str | None = "e4b19a6c2d08"  # pragma: allowlist secret
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("ALTER TABLE users ADD COLUMN auto_scrub BOOLEAN NOT NULL DEFAULT FALSE")
    op.execute("ALTER TABLE users ADD COLUMN auto_scrub_until DATE")
    op.execute(
        "ALTER TABLE samples ADD COLUMN auto_scrub_status TEXT CONSTRAINT "
        "samples_auto_scrub_status_check CHECK (auto_scrub_status IN "
        "('QUEUED', 'HELD', 'RUNNING', 'DONE', 'REFUSED', 'FAILED'))"
    )
    op.execute("ALTER TABLE samples ADD COLUMN auto_scrub_by_id INTEGER REFERENCES users(id)")
    op.execute("ALTER TABLE samples ADD COLUMN auto_scrub_run_id TEXT")
    op.execute("ALTER TABLE samples ADD COLUMN auto_scrub_detail TEXT")
    op.execute(
        "CREATE INDEX samples_auto_scrub_open_idx ON samples (auto_scrub_status, id) "
        "WHERE auto_scrub_status IN ('QUEUED', 'HELD', 'RUNNING')"
    )


def downgrade() -> None:
    op.execute("DROP INDEX samples_auto_scrub_open_idx")
    for column in (
        "auto_scrub_detail",
        "auto_scrub_run_id",
        "auto_scrub_by_id",
        "auto_scrub_status",
    ):
        op.execute(f"ALTER TABLE samples DROP COLUMN {column}")
    op.execute("ALTER TABLE users DROP COLUMN auto_scrub_until")
    op.execute("ALTER TABLE users DROP COLUMN auto_scrub")
