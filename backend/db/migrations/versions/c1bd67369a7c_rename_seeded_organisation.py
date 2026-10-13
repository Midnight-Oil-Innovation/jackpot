"""rename the seeded organisation record (historical no-op)

Revision ID: c1bd67369a7c
Revises: e5315db18d40
Create Date: 2026-04-24 22:53:33.792568

Originally renamed the pre-P0e seeded organisation record, the
denormalised organisation text on the seeded sequencing lab, and the
domain-whitelist row that gated sign-ups, from an operator-specific
institutional name to `Linux Prophet`. Matching was by old value rather
than by id so the migration stayed portable and idempotent.

P0e A.3 (Critical Rule 55): HISTORICAL — no-op. The baseline migration
`5adf11b77c19` was edited in P0e to seed `Example Org` directly, so no
reachable database carries the old institutional name and the UPDATE
statements matched zero rows on every fresh `alembic upgrade head`.
They have been removed rather than left to carry an operator-specific
institutional name in source (Critical Rule 55); the rename that is
still live is `00b4bd99ddee` (`Linux Prophet` → `Example Org`).
Operator-customized seed data goes through `jackpot init`, not
migrations.

The file stays in the chain because `8e963caa3d13` names it as its
`down_revision`.
"""

from collections.abc import Sequence

revision: str = "c1bd67369a7c"
down_revision: str | None = "e5315db18d40"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """No-op — see module docstring."""


def downgrade() -> None:
    """No-op — see module docstring."""
