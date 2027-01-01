"""What a baseline member's composition was when it was approved (#471).

``b7d40e1f9a25`` defends the features the scoring reads off ``detection_inputs``
with triggers, so a reload that changes them ends the approval. The species
composition has no such defence and cannot have one of the same shape:
``result_loading._load_composition`` reloads ``taxonomic_profile`` by DELETE then
INSERT, so a row-level trigger on that table would end every approval on every
reload, including one storing identical values — the opposite of what
``_FEATURES_TRIGGER`` was written for. So the composition is snapshotted here
instead, onto the approval row, and "the sample as that run read it" holds for
all three feature kinds: the vector, the unclassified fraction, and the species
map.

**No new lock is needed**, and the claim is about these two code paths:

* ``_load_composition`` writes ``taxonomic_profile`` (DELETE then INSERT) and
  then upserts ``detection_inputs``, both on the one session ``load_run`` opens
  through ``database.get_db``, which commits once. One transaction, so no reader
  sees the new composition beside the old features or the reverse.
* ``site_baseline.approve`` reads the composition and takes ``FOR SHARE OF d`` on
  the ``detection_inputs`` row in a single statement, so both come from one
  committed state. ``FOR SHARE`` conflicts with the row lock the upsert takes, so
  a reload in flight blocks the approval until it commits and an approval in
  flight blocks the reload's upsert until it commits. The two serialize on that
  row.

Reads are READ COMMITTED (nothing sets another level). An approval whose
statement snapshot predates a reload's commit therefore stores the composition
that was committed when it ran, which is what "at approval time" means, and the
stored column is what makes it stay that.

Standing entries are backfilled from ``taxonomic_profile``; an entry whose rows
have since gone keeps the ``{}`` the default gives it.

Revision ID: c3a8e2b61f47
Revises: b7d40e1f9a25
Create Date: 2026-12-31
"""

from collections.abc import Sequence

from alembic import op
from sqlalchemy import text

revision: str = "c3a8e2b61f47"  # pragma: allowlist secret
down_revision: str | None = "b7d40e1f9a25"  # pragma: allowlist secret
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# The same aggregate ``site_baseline.approve`` stores: Bracken's species lines of the
# run that was approved, by name. A null name cannot be a JSON key.
_BACKFILL = """
UPDATE site_baseline_entries e
SET species_percent = COALESCE((
        SELECT jsonb_object_agg(t.taxon_name, t.abundance_percent)
        FROM taxonomic_profile t
        WHERE t.run_id = e.run_id AND t.sample_id = s.sample_id
          AND t.tool_name = 'bracken' AND t.rank = 'species'
          AND t.taxon_name IS NOT NULL
    ), '{}'::jsonb)
FROM samples s
WHERE s.id = e.sample_pk AND e.removed_at IS NULL
"""


def backfill(conn) -> int:
    """Separate from ``upgrade`` so a test can run it against a savepoint."""
    return conn.execute(text(_BACKFILL)).rowcount


def upgrade() -> None:
    op.execute(
        "ALTER TABLE site_baseline_entries "
        "ADD COLUMN species_percent JSONB NOT NULL DEFAULT '{}'::jsonb"
    )
    backfill(op.get_bind())


def downgrade() -> None:
    op.execute("ALTER TABLE site_baseline_entries DROP COLUMN species_percent")
