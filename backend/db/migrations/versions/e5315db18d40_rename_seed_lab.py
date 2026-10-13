"""rename the seeded lab record (historical no-op)

Revision ID: e5315db18d40
Revises: dc1d08fa8c41
Create Date: 2026-04-24 22:38:53.139282

UI-B: originally renamed the pre-P0e local-dev seed lab, updating both
the JACKPOT `labs` row and the linked `sequencing_labs` row. Matching
was by old value rather than by id so the migration stayed portable and
idempotent.

P0e A.3 (Critical Rule 55): HISTORICAL — no-op. The baseline migration
`5adf11b77c19` was edited in P0e to seed `Example Lab` directly, so no
reachable database carries the old lab name and the UPDATE statements
matched zero rows on every fresh `alembic upgrade head`. They have been
removed rather than left to carry an operator-specific lab name in
source (Critical Rule 55). Operator-customized seed data goes through
`jackpot init`, not migrations. The file stays in the chain because
`c1bd67369a7c` names it as its `down_revision`.
"""

from collections.abc import Sequence

revision: str = "e5315db18d40"
down_revision: str | None = "dc1d08fa8c41"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """No-op — see module docstring."""


def downgrade() -> None:
    """No-op — see module docstring."""
