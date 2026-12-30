"""default-local profile takes its work dir from config

The seeded ``default-local`` execution profile carried ``/srv/jackpot/work``,
a server path a laptop cannot write to. Launch already falls through to the
deployment's configured work dir when a profile's ``work_dir`` is empty, so
the seed becomes empty. Only the untouched seed value is rewritten: an
operator who set their own path keeps it.

Revision ID: a93245cde3d4
Revises: cab9f75533cb
Create Date: 2026-12-30 12:12:21.395889

"""

from collections.abc import Sequence

from alembic import op

revision: str = "a93245cde3d4"  # pragma: allowlist secret
down_revision: str | None = "cab9f75533cb"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_SEED_PATH = "/srv/jackpot/work"


def upgrade() -> None:
    op.execute(
        f"UPDATE execution_profiles SET work_dir = '' "
        f"WHERE name = 'default-local' AND work_dir = '{_SEED_PATH}'"
    )


def downgrade() -> None:
    op.execute(
        f"UPDATE execution_profiles SET work_dir = '{_SEED_PATH}' "
        f"WHERE name = 'default-local' AND work_dir = ''"
    )
