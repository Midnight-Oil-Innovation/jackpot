"""Site baseline entries, and who may approve them (#470).

A sample is in a site's baseline only while it has a row here that has not ended.
``backend.site_baseline`` writes approvals and removals. The triggers here end an
approval, with the same ``REMOVE_BASELINE_SAMPLE`` audit row and no actor, when
what was approved changes. They are in the database because several things write
samples and run results, and a change made and then reverted must not leave the
approval standing: that would let ``sample:update`` take a sample out and put it
back without ``anomaly:approve_baseline``. The write that made the change audits
who made it.

Also issues ``anomaly:approve_baseline`` to lab directors. ``b2f47c1a9e30`` seeds a
fresh database from the live preset, so this half is for existing deployments, the
same shape as ``cab9f75533cb``. The group, verb and source are literals so the
migration produces the same rows whatever the preset later says.

Revision ID: b7d40e1f9a25
Revises: 6e592e328aec
Create Date: 2026-12-30
"""

from collections.abc import Sequence

from alembic import op
from sqlalchemy import text

from backend.authz.scope import lab_scope_sql

revision: str = "b7d40e1f9a25"  # pragma: allowlist secret
down_revision: str | None = "6e592e328aec"  # pragma: allowlist secret
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_GROUP = "Lab Director"
_CAPABILITY = "anomaly:approve_baseline"
# backend.authz.reseed.GRANT_SOURCE: a later membership sync owns these rows.
_SOURCE = "reseed"

_END_FUNCTION = """
CREATE FUNCTION end_site_baseline_approval(changed_sample INTEGER, changed_run TEXT, why TEXT)
RETURNS VOID AS $$
    WITH ended AS (
        UPDATE site_baseline_entries SET removed_at = NOW()
        WHERE sample_pk = changed_sample AND removed_at IS NULL
          AND (changed_run IS NULL OR run_id = changed_run)
        RETURNING *
    )
    INSERT INTO audit_log
        (action, actor_id, resource_type, resource_id, before_state, metadata)
    SELECT 'REMOVE_BASELINE_SAMPLE', NULL, 'sample', sample_pk::text,
           jsonb_build_object('site_key', site_key, 'lab_id', lab_id, 'run_id', run_id),
           jsonb_build_object('entry_id', id, 'reason', why)
    FROM ended
$$ LANGUAGE sql
"""

# What an approval is of on the sample: which sample it is (its results are keyed by
# the sample_id string), whose it is, its site, and its place in the trajectory.
# Archiving and tombstoning end it too, so that undoing either does not revive it.
_SAMPLE_TRIGGER = """
CREATE FUNCTION site_baseline_sample_changed() RETURNS TRIGGER AS $$
BEGIN
    IF (NEW.sample_id, NEW.lab_id, NEW.wwtp_name, NEW.date_collected)
           IS DISTINCT FROM (OLD.sample_id, OLD.lab_id, OLD.wwtp_name, OLD.date_collected)
       OR (NEW.is_archived AND NOT OLD.is_archived)
       OR (NEW.deletion_status IN ('TOMBSTONED', 'VACUUMED')
           AND NEW.deletion_status IS DISTINCT FROM OLD.deletion_status)
    THEN
        PERFORM end_site_baseline_approval(NEW.id, NULL, 'sample changed');
    END IF;
    RETURN NULL;
END;
$$ LANGUAGE plpgsql
"""

# The features the scoring takes from a run's row. A reload writes the row in place,
# so one that stores the same values ends nothing.
_FEATURES_TRIGGER = """
CREATE FUNCTION site_baseline_features_changed() RETURNS TRIGGER AS $$
DECLARE
    changed BOOLEAN := TG_OP = 'DELETE';
BEGIN
    IF TG_OP = 'UPDATE' THEN
        changed := (NEW.run_id, NEW.sample_id, NEW.kmer_vector, NEW.unclassified_fraction)
            IS DISTINCT FROM
            (OLD.run_id, OLD.sample_id, OLD.kmer_vector, OLD.unclassified_fraction);
    END IF;
    IF changed THEN
        PERFORM end_site_baseline_approval(s.id, OLD.run_id, 'run features changed')
        FROM samples s WHERE s.sample_id = OLD.sample_id;
    END IF;
    RETURN NULL;
END;
$$ LANGUAGE plpgsql
"""


def issue_grants(conn) -> int:
    """Separate from ``upgrade`` so a test can run it against a savepoint."""
    return conn.execute(
        text(
            "INSERT INTO authz_capability_grants "
            "    (principal_id, capability, scope_ref, source, not_after) "
            "SELECT lm.user_id::text, :capability, "
            f"       {lab_scope_sql(labs='l')}, :source, NULL "
            "FROM lab_membership lm "
            "JOIN permission_groups pg ON pg.id = lm.permission_group_id "
            "JOIN labs l ON l.id = lm.lab_id "
            "WHERE pg.name = :group_name "
            "ON CONFLICT DO NOTHING"
        ),
        {"capability": _CAPABILITY, "source": _SOURCE, "group_name": _GROUP},
    ).rowcount


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE site_baseline_entries (
            id              SERIAL PRIMARY KEY,
            sample_pk       INTEGER NOT NULL REFERENCES samples(id) ON DELETE CASCADE,
            lab_id          INTEGER NOT NULL,
            site_key        TEXT NOT NULL,
            run_id          TEXT NOT NULL,
            approved_by_id  INTEGER NOT NULL,
            approved_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            removed_by_id   INTEGER,
            removed_at      TIMESTAMPTZ
        )
        """
    )
    # One standing approval per sample; removed rows stay as the record.
    op.execute(
        "CREATE UNIQUE INDEX site_baseline_entries_standing_uniq "
        "ON site_baseline_entries (sample_pk) WHERE removed_at IS NULL"
    )
    op.execute(
        "CREATE INDEX site_baseline_entries_site_idx "
        "ON site_baseline_entries (site_key) WHERE removed_at IS NULL"
    )
    op.execute(_END_FUNCTION)
    op.execute(_SAMPLE_TRIGGER)
    op.execute(
        "CREATE TRIGGER site_baseline_sample_changed AFTER UPDATE ON samples "
        "FOR EACH ROW EXECUTE FUNCTION site_baseline_sample_changed()"
    )
    op.execute(_FEATURES_TRIGGER)
    op.execute(
        "CREATE TRIGGER site_baseline_features_changed AFTER UPDATE OR DELETE "
        "ON detection_inputs FOR EACH ROW EXECUTE FUNCTION site_baseline_features_changed()"
    )
    issue_grants(op.get_bind())


def downgrade() -> None:
    op.execute("DROP TRIGGER site_baseline_features_changed ON detection_inputs")
    op.execute("DROP TRIGGER site_baseline_sample_changed ON samples")
    op.execute("DROP FUNCTION site_baseline_features_changed()")
    op.execute("DROP FUNCTION site_baseline_sample_changed()")
    op.execute("DROP FUNCTION end_site_baseline_approval(INTEGER, TEXT, TEXT)")
    op.execute("DROP TABLE site_baseline_entries")
    op.get_bind().execute(
        text("DELETE FROM authz_capability_grants WHERE source = :src AND capability = :cap"),
        {"src": _SOURCE, "cap": _CAPABILITY},
    )
