"""scrubber needs the hostile index

The scrubber aligns with Hostile against its human-t2t-hla-argos985 index, so a
launch is refused until that is installed, not the plain human FASTA.

Revision ID: 6e592e328aec
Revises: d5aaf1a7fde9
Create Date: 2026-12-30 20:13:29.056846

"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "6e592e328aec"  # pragma: allowlist secret
down_revision: str | None = "d5aaf1a7fde9"  # pragma: allowlist secret
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _require(database: str) -> None:
    op.execute(
        f"""
        UPDATE pipeline_catalog
        SET compatibility_rules =
            jsonb_set(compatibility_rules, '{{required_databases}}', '["{database}"]')
        WHERE pipeline_name = 'jackpot-scrubber' AND pipeline_version = '1.0.0'
        """  # noqa: S608  # nosec B608 — both values are literals in this file
    )


def upgrade() -> None:
    _require("human-t2t-hla-argos985")


def downgrade() -> None:
    _require("human-chm13v2")
