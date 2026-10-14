"""rename the legacy case-management id to external_case_id (historical no-op)

Revision ID: 8e963caa3d13
Revises: c1bd67369a7c
Create Date: 2026-04-26

Phase 3 of the institutional-cleanup chain. This migration renamed the
human-sample case-management identifier column on `samples` from the
operator-specific name it was originally created with — a state health
agency's case-management system id — to the operator-neutral
`external_case_id`. Column semantics, type, and nullability were
unchanged by the rename.

The schema YAML at schema/schema/jackpot_schema.yaml was updated to
match and the Pydantic models at backend/models_generated.py were
regenerated. Backend code and tests that referenced the old name were
updated in companion changes (Phase 3 — tests, Phase 4 — backend code).

HISTORICAL — no-op (Critical Rule 55). The baseline migration
`5adf11b77c19` now creates the column as `external_case_id` directly, so
no reachable database carries the old name and there is nothing left to
rename on a fresh `alembic upgrade head`. The `alter_column` calls have
been removed rather than left to carry a named agency's system
identifier in source; the same reason retired the sibling renames in
`e5315db18d40`, `c1bd67369a7c` and `00b4bd99ddee`.

The rename was never idempotent — re-running it against an
already-renamed database failed because the source column no longer
existed. That is now moot, which is the other half of why the body is
empty rather than guarded.
"""

from collections.abc import Sequence

revision: str = "8e963caa3d13"
down_revision: str | None = "c1bd67369a7c"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """No-op — see module docstring."""


def downgrade() -> None:
    """No-op — see module docstring."""
