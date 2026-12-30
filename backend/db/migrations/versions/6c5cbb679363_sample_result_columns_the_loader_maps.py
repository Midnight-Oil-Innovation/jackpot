"""result columns for samples and runs

``pipeline_results_loader.SCHEMA_COLUMN_MAP`` writes these ``samples`` columns,
but no migration defined them, so loading a manifest that carried any of them
failed for that sample.

``pipeline_runs.input_scrub_status`` records each sample's ``scrub_status`` when
the samplesheet is written; access to sequence outputs is decided on it.

Revision ID: 6c5cbb679363
Revises: 3107acdcdb73
Create Date: 2026-12-30 14:02:51.094924

"""

from collections.abc import Sequence

from alembic import op

revision: str = "6c5cbb679363"  # pragma: allowlist secret
down_revision: str | None = "3107acdcdb73"  # pragma: allowlist secret
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_COLUMNS = {
    "lineage_confidence": "DOUBLE PRECISION",
    "nextclade_clade": "TEXT",
    "nextclade_qc_status": "TEXT",
    "consensus_n_count": "INTEGER",
    "assembly_length": "BIGINT",
    "mlst_st": "TEXT",
    "amr_genes": "TEXT[]",
    "mag_strain_heterogeneity": "DOUBLE PRECISION",
    "tb_lineage": "TEXT",
    "tb_lineage_confidence": "DOUBLE PRECISION",
}


def upgrade() -> None:
    for name, kind in _COLUMNS.items():
        op.execute(f"ALTER TABLE samples ADD COLUMN {name} {kind}")
    op.execute("ALTER TABLE pipeline_runs ADD COLUMN input_scrub_status JSONB")


def downgrade() -> None:
    for name in _COLUMNS:
        op.execute(f"ALTER TABLE samples DROP COLUMN {name}")
    op.execute("ALTER TABLE pipeline_runs DROP COLUMN input_scrub_status")
