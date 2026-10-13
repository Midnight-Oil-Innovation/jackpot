"""rename the seeded identity values (historical no-op)

Revision ID: 00b4bd99ddee
Revises: 8e963caa3d13
Create Date: 2026-04-28 13:51:26.516224

Phase 7 — final renaming step in the institutional-cleanup chain. The
prior `e5315db18d40` and `c1bd67369a7c` renamed the originally seeded
lab and organisation records; this migration moved the seeded operator
identity — organisation display name, denormalised organisation text and
lab names on `sequencing_labs`, the `labs` display name, the
domain-whitelist row that gated sign-ups, and the seeded admin email —
onto neutral `Example Org` / `Example Lab` / `Example Sequencing Lab` /
`Example Reference Lab` / `admin@example.org` values. Matching was by
old value rather than by id so the migration stayed portable and
idempotent.

P0e A.3 (Critical Rule 55): HISTORICAL — no-op. The baseline migration
`5adf11b77c19` was edited in P0e to seed those end-state values
directly, so no reachable database carries the old values and every
UPDATE matched zero rows on a fresh `alembic upgrade head`. They have
been removed rather than left to carry operator-specific organisation,
lab, admin and contact values in source (Critical Rule 55).
Operator-customized seed data goes through `jackpot init`, not
migrations.
"""

from collections.abc import Sequence

revision: str = "00b4bd99ddee"
down_revision: str | None = "8e963caa3d13"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """No-op — see module docstring."""


def downgrade() -> None:
    """No-op — see module docstring."""
