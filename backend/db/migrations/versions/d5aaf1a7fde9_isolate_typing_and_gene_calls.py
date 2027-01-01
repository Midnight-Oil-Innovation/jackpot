"""isolate typing and gene calls

AMRFinderPlus reports resistance, virulence and stress genes in one table, told
apart by its ``Type`` column, and says how it found each (``Method``, which is
where an internal stop shows). ``amr_results`` had nowhere to put either.

The isolate pipeline also now reads the MLST and AMRFinderPlus databases, so its
catalog row names them and a launch is refused until ``jackpot refdata`` has
fetched both. Added to whatever the row already requires, so a migration for
another database does not have to know about this one.

Revision ID: d5aaf1a7fde9
Revises: 9cfc9798a717
Create Date: 2026-12-30 17:21:51.829627

"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "d5aaf1a7fde9"  # pragma: allowlist secret
down_revision: str | None = "9cfc9798a717"  # pragma: allowlist secret
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE amr_results
            ADD COLUMN IF NOT EXISTS element_type TEXT,
            ADD COLUMN IF NOT EXISTS method TEXT
        """
    )
    op.execute(
        """
        UPDATE pipeline_catalog
        SET compatibility_rules = jsonb_set(
            COALESCE(compatibility_rules, '{}'::JSONB),
            '{required_databases}',
            (
                SELECT jsonb_agg(DISTINCT name)
                FROM jsonb_array_elements_text(
                    COALESCE(compatibility_rules -> 'required_databases', '[]'::JSONB)
                    || '["mlst", "amrfinderplus"]'::JSONB
                ) AS name
            )
        )
        WHERE pipeline_name = 'jackpot-isolate'
        """
    )


def downgrade() -> None:
    op.execute(
        """
        UPDATE pipeline_catalog
        SET compatibility_rules = jsonb_set(
            compatibility_rules,
            '{required_databases}',
            COALESCE(
                (
                    SELECT jsonb_agg(name)
                    FROM jsonb_array_elements_text(compatibility_rules -> 'required_databases')
                        AS name
                    WHERE name NOT IN ('mlst', 'amrfinderplus')
                ),
                '[]'::JSONB
            )
        )
        WHERE pipeline_name = 'jackpot-isolate'
          AND compatibility_rules ? 'required_databases'
        """
    )
    op.execute(
        "ALTER TABLE amr_results DROP COLUMN IF EXISTS method, DROP COLUMN IF EXISTS element_type"
    )
