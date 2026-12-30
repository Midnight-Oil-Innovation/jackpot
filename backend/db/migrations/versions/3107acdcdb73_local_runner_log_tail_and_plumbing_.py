"""local runner log tail and plumbing catalog row

The local runner (``backend/local_runner.py``) keeps the end of a failed
run's output on the run itself. The plumbing pipeline ships in the repo, so
its catalog row is seeded here; ``pipeline_uri`` is relative to the repo root
and the runner resolves it. It does not require scrubbed reads: no scrubber
pipeline exists yet.

Revision ID: 3107acdcdb73
Revises: a93245cde3d4
Create Date: 2026-12-30 13:26:36.996436

"""

from collections.abc import Sequence

from alembic import op

revision: str = "3107acdcdb73"  # pragma: allowlist secret
down_revision: str | None = "a93245cde3d4"  # pragma: allowlist secret
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("ALTER TABLE pipeline_runs ADD COLUMN log_tail TEXT")
    op.execute(
        """
        INSERT INTO pipeline_catalog
            (pipeline_name, pipeline_version, parser_version, tier,
             pipeline_uri, compatibility_rules)
        VALUES
            ('jackpot-plumbing', '1.0.0', '1.0.0', 'zoo',
             'pipelines/nextflow/plumbing', '{"required_scrub": false}')
        ON CONFLICT (pipeline_name, pipeline_version) DO NOTHING
        """
    )


def downgrade() -> None:
    # A row that runs already point at stays.
    op.execute(
        """
        DELETE FROM pipeline_catalog c
        WHERE c.pipeline_name = 'jackpot-plumbing' AND c.pipeline_version = '1.0.0'
          AND NOT EXISTS (SELECT 1 FROM pipeline_runs r WHERE r.pipeline_catalog_id = c.id)
        """
    )
    op.execute("ALTER TABLE pipeline_runs DROP COLUMN log_tail")
