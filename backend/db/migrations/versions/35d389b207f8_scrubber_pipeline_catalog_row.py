"""scrubber pipeline catalog row

Human-read removal ships in the repo (``pipelines/nextflow/scrubber``). A launch
is refused until the human reference it aligns against is installed.

Revision ID: 35d389b207f8
Revises: 36cd267397a2
Create Date: 2026-12-30 17:37:08.374503

"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "35d389b207f8"  # pragma: allowlist secret
down_revision: str | None = "36cd267397a2"  # pragma: allowlist secret
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        INSERT INTO pipeline_catalog
            (pipeline_name, pipeline_version, parser_version, tier,
             pipeline_uri, compatibility_rules)
        VALUES
            ('jackpot-scrubber', '1.0.0', '1.0.0', 'zoo',
             'pipelines/nextflow/scrubber',
             '{"required_scrub": false, "required_databases": ["human-chm13v2"]}')
        ON CONFLICT (pipeline_name, pipeline_version) DO NOTHING
        """
    )


def downgrade() -> None:
    # A row that runs already point at stays.
    op.execute(
        """
        DELETE FROM pipeline_catalog c
        WHERE c.pipeline_name = 'jackpot-scrubber' AND c.pipeline_version = '1.0.0'
          AND NOT EXISTS (SELECT 1 FROM pipeline_runs r WHERE r.pipeline_catalog_id = c.id)
        """
    )
