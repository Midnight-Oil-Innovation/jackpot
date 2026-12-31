"""metagenomics pipeline, detection inputs, site and date on taxon rows

The metagenomics pipeline ships in the repo (``pipelines/nextflow/metagenomics``)
and needs the Kraken2 database installed. ``detection_inputs`` holds one row of
measurements per (run, sample) for the screening and scoring work that reads
them; the columns a later pipeline fills (assembly, host depletion, k-mer vector)
start empty. ``taxonomic_profile`` rows carry the sample's site and date so a
series reads without a join.

Revises 35d389b207f8, the scrubber pipeline's catalog row, which was head.

Revision ID: 5693ba6ca836
Revises: 35d389b207f8
Create Date: 2026-12-30 17:40:00.000000

"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "5693ba6ca836"  # pragma: allowlist secret
down_revision: str | None = "35d389b207f8"  # pragma: allowlist secret
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        INSERT INTO pipeline_catalog
            (pipeline_name, pipeline_version, parser_version, tier,
             pipeline_uri, compatibility_rules)
        VALUES
            ('jackpot-metagenomics', '1.0.0', '1.0.0', 'zoo',
             'pipelines/nextflow/metagenomics',
             '{"required_scrub": false, "required_databases": ["kraken2-standard-8gb"]}')
        ON CONFLICT (pipeline_name, pipeline_version) DO NOTHING
        """
    )
    op.execute(
        """
        ALTER TABLE taxonomic_profile
            ADD COLUMN IF NOT EXISTS collection_site_key TEXT,
            ADD COLUMN IF NOT EXISTS collection_date DATE
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS detection_inputs (
            id                     SERIAL PRIMARY KEY,
            run_id                 TEXT NOT NULL,
            sample_id              TEXT NOT NULL,
            collection_site_key    TEXT,
            collection_date        DATE,
            total_reads            BIGINT,
            unclassified_fraction  DOUBLE PRECISION
                CHECK (unclassified_fraction BETWEEN 0 AND 1),
            contig_n50             BIGINT,
            fraction_assembled     DOUBLE PRECISION
                CHECK (fraction_assembled BETWEEN 0 AND 1),
            platform               TEXT,
            batch                  TEXT,
            library_index          TEXT,
            tool_versions          JSONB,
            database_versions      JSONB,
            host_reads_removed     BIGINT,
            host_depleted_reads    BIGINT,
            kmer_vector            JSONB,
            created_at             TIMESTAMPTZ DEFAULT NOW(),
            UNIQUE (run_id, sample_id)
        )
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS detection_inputs_site_date_idx
            ON detection_inputs (collection_site_key, collection_date)
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS detection_inputs")
    op.execute(
        """
        ALTER TABLE taxonomic_profile
            DROP COLUMN IF EXISTS collection_date,
            DROP COLUMN IF EXISTS collection_site_key
        """
    )
    # A row that runs already point at stays.
    op.execute(
        """
        DELETE FROM pipeline_catalog c
        WHERE c.pipeline_name = 'jackpot-metagenomics' AND c.pipeline_version = '1.0.0'
          AND NOT EXISTS (SELECT 1 FROM pipeline_runs r WHERE r.pipeline_catalog_id = c.id)
        """
    )
