"""isolate pipeline catalog row

The bacterial isolate pipeline ships in the repo (``pipelines/nextflow/isolate``).

Revision ID: 36cd267397a2
Revises: 6c5cbb679363
Create Date: 2026-12-30 15:58:38.661521

"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "36cd267397a2"  # pragma: allowlist secret
down_revision: str | None = "6c5cbb679363"  # pragma: allowlist secret
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        INSERT INTO pipeline_catalog
            (pipeline_name, pipeline_version, parser_version, tier,
             pipeline_uri, compatibility_rules)
        VALUES
            ('jackpot-isolate', '1.0.0', '1.0.0', 'zoo',
             'pipelines/nextflow/isolate', '{"required_scrub": false}')
        ON CONFLICT (pipeline_name, pipeline_version) DO NOTHING
        """
    )


def downgrade() -> None:
    # A row that runs already point at stays.
    op.execute(
        """
        DELETE FROM pipeline_catalog c
        WHERE c.pipeline_name = 'jackpot-isolate' AND c.pipeline_version = '1.0.0'
          AND NOT EXISTS (SELECT 1 FROM pipeline_runs r WHERE r.pipeline_catalog_id = c.id)
        """
    )
