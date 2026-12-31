"""isolate pipeline needs the Kraken2 database

The launch check reads ``compatibility_rules.required_databases``. The name is
appended, so another migration adding its own databases to the same row does
not overwrite it.

Revision ID: 9cfc9798a717
Revises: 35d389b207f8
Create Date: 2026-12-30 17:30:00.000000

"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "9cfc9798a717"  # pragma: allowlist secret
down_revision: str | None = "35d389b207f8"  # pragma: allowlist secret
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_ISOLATE = "pipeline_name = 'jackpot-isolate' AND pipeline_version = '1.0.0'"


def upgrade() -> None:
    op.execute(
        f"""
        UPDATE pipeline_catalog
        SET compatibility_rules = jsonb_set(
            COALESCE(compatibility_rules, '{{}}'),
            '{{required_databases}}',
            COALESCE(compatibility_rules->'required_databases', '[]')
                || '"kraken2-standard-8gb"'
        )
        WHERE {_ISOLATE}
          AND NOT COALESCE(compatibility_rules->'required_databases', '[]')
              ? 'kraken2-standard-8gb'
        """  # noqa: S608 — constants only
    )


def downgrade() -> None:
    op.execute(
        f"""
        UPDATE pipeline_catalog
        SET compatibility_rules = jsonb_set(
            compatibility_rules,
            '{{required_databases}}',
            (compatibility_rules->'required_databases') - 'kraken2-standard-8gb'
        )
        WHERE {_ISOLATE} AND compatibility_rules ? 'required_databases'
        """  # noqa: S608 — constants only
    )
