"""contig screening results, and the isolate pipeline needs commec's databases

One row per screened sample in a run. ``outcome`` is FLAGGED, NO_FLAGS or
INCOMPLETE, and the table refuses a NO_FLAGS that is not ``complete``: a screen
that did not run every stage over every contig can never be stored as clear.

The isolate pipeline now screens its contigs, so launching it requires the
``commec`` reference database. The name is appended to ``required_databases``
rather than set, so it composes with whatever else that list already holds.

Revision ID: 64ed2dc8e9fc
Revises: 35d389b207f8
Create Date: 2026-12-30 17:45:00.000000

"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "64ed2dc8e9fc"  # pragma: allowlist secret
down_revision: str | None = "35d389b207f8"  # pragma: allowlist secret
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_REQUIRED = "COALESCE(compatibility_rules -> 'required_databases', '[]'::jsonb)"


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS screening_results (
            id                  SERIAL PRIMARY KEY,
            run_id              TEXT NOT NULL,
            sample_id           TEXT NOT NULL,
            outcome             TEXT NOT NULL
                CHECK (outcome IN ('FLAGGED', 'NO_FLAGS', 'INCOMPLETE')),
            complete            BOOLEAN NOT NULL,
            reason              TEXT,
            windows_screened    INTEGER NOT NULL DEFAULT 0,
            windows_flagged     INTEGER NOT NULL DEFAULT 0,
            stages              JSONB NOT NULL DEFAULT '{}'::jsonb,
            flags               JSONB NOT NULL DEFAULT '[]'::jsonb,
            database_revisions  JSONB,
            tool_name           TEXT NOT NULL,
            tool_version        TEXT,
            created_at          TIMESTAMPTZ DEFAULT NOW(),
            UNIQUE (run_id, sample_id),
            CONSTRAINT screening_no_flags_means_complete
                CHECK (outcome <> 'NO_FLAGS' OR complete),
            CONSTRAINT screening_incomplete_says_why
                CHECK (outcome <> 'INCOMPLETE' OR reason IS NOT NULL)
        )
        """
    )
    op.execute(
        f"""
        UPDATE pipeline_catalog
        SET compatibility_rules = jsonb_set(
            COALESCE(compatibility_rules, '{{}}'::jsonb),
            '{{required_databases}}',
            {_REQUIRED} || '"commec"'::jsonb
        )
        WHERE pipeline_name = 'jackpot-isolate'
          AND NOT ({_REQUIRED} @> '["commec"]'::jsonb)
        """
    )


def downgrade() -> None:
    op.execute(
        f"""
        UPDATE pipeline_catalog
        SET compatibility_rules = jsonb_set(
            compatibility_rules,
            '{{required_databases}}',
            COALESCE(
                (SELECT jsonb_agg(name) FROM jsonb_array_elements({_REQUIRED}) AS name
                 WHERE name <> '"commec"'::jsonb),
                '[]'::jsonb
            )
        )
        WHERE pipeline_name = 'jackpot-isolate'
          AND {_REQUIRED} @> '["commec"]'::jsonb
        """
    )
    op.execute("DROP TABLE IF EXISTS screening_results")
