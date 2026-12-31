"""Which samples make up a collection site's baseline (#470).

The one writer and the one reader of ``site_baseline_entries``, with one exception:
the triggers of migration ``b7d40e1f9a25`` end an approval when what was approved
changes (the sample's id, lab, site or collection date, its archiving or deletion, or
the run's features). So a sample is in a baseline only from the moment someone holding
``anomaly:approve_baseline`` approves it until it is removed or changes, and nothing
but a new approval puts it back. The scoring (#471) is to read ``members``.

A baseline belongs to a lab and a site. ``wwtp_name`` is free text, so two labs can
write the same one, and a director of one must not move the other's scores.
"""

from __future__ import annotations

from fastapi import HTTPException

from backend.audit import AuditActions, log_audit
from backend.auth.guards import permits
from backend.database import execute_query, execute_write
from backend.deletion import lock_live_samples
from backend.detection_provenance import METAGENOMICS_PIPELINE

# Held by lab directors by default (access_model.md §8.2), at their own lab's scope.
APPROVE_CAPABILITY = "anomaly:approve_baseline"


def _require_approver(user: dict, sample_id: str, db) -> int:
    """``samples.id`` if the caller may change that sample's baseline membership.

    The one check both writers go through. It takes nothing from the request but
    which sample is meant: the scope, and so who holds the capability over it, is
    the stored sample's. An unknown sample is refused like a forbidden one.
    """
    rows = execute_query(
        "SELECT id FROM samples WHERE sample_id = :sample_id", {"sample_id": sample_id}, conn=db
    )
    if not rows or not permits(user, APPROVE_CAPABILITY, sample_id=rows[0]["id"]):
        raise HTTPException(status_code=403, detail=f"capability '{APPROVE_CAPABILITY}' required")
    return rows[0]["id"]


def _audit(action: str, user: dict, entry: dict, db) -> None:
    removed = entry["removed_at"] is not None
    state = {k: entry[k] for k in ("site_key", "lab_id", "run_id")}
    log_audit(
        action=action,
        actor_id=user["id"],
        resource_type="sample",
        resource_id=str(entry["sample_pk"]),
        before=state if removed else None,
        after=None if removed else state,
        metadata={"entry_id": entry["id"]},
        db_conn=db,
    )


def approve(user: dict, sample_id: str, run_id: str, db) -> dict:
    """Put a sample, as ``run_id`` read it, into its own site's baseline."""
    sample_pk = _require_approver(user, sample_id, db)
    # The triggers end only approvals they can see. So a write in flight to the sample
    # or the run's row is waited for, and a later one waits for this commit. Sample
    # before row, the order a reload takes them in.
    if not lock_live_samples([sample_pk], db):
        raise HTTPException(status_code=404, detail="Sample not found.")
    # The sample_ids test is there because detection_inputs names its sample by a
    # string a PATCH can change.
    rows = execute_write(
        """
        INSERT INTO site_baseline_entries
            (sample_pk, lab_id, site_key, run_id, approved_by_id)
        SELECT s.id, s.lab_id, s.wwtp_name, d.run_id, :user_id
        FROM samples s, detection_inputs d, pipeline_runs r
        WHERE s.id = :pk AND s.wwtp_name <> ''
          AND d.run_id = :run_id AND d.sample_id = s.sample_id AND d.kmer_vector IS NOT NULL
          AND r.run_id = d.run_id AND r.status = 'COMPLETED' AND r.pipeline_name = :pipeline
          AND s.id = ANY(r.sample_ids)
        FOR SHARE OF d
        ON CONFLICT (sample_pk) WHERE removed_at IS NULL DO NOTHING
        RETURNING *
        """,
        {
            "pk": sample_pk,
            "run_id": run_id,
            "user_id": user["id"],
            "pipeline": METAGENOMICS_PIPELINE,
        },
        conn=db,
    )
    if not rows:
        if execute_query(
            "SELECT 1 FROM site_baseline_entries WHERE sample_pk = :pk AND removed_at IS NULL",
            {"pk": sample_pk},
            conn=db,
        ):
            raise HTTPException(
                status_code=409, detail="Sample is already approved; remove it first."
            )
        raise HTTPException(
            status_code=422,
            detail=(
                "A baseline takes a sample with a collection site, as a completed "
                f"{METAGENOMICS_PIPELINE} run that stored its k-mer vector read it."
            ),
        )
    _audit(AuditActions.APPROVE_BASELINE_SAMPLE, user, rows[0], db)
    return rows[0]


def remove(user: dict, sample_id: str, db) -> dict:
    """Take a sample out of the baseline it was approved into."""
    sample_pk = _require_approver(user, sample_id, db)
    rows = execute_write(
        "UPDATE site_baseline_entries SET removed_at = NOW(), removed_by_id = :user_id "
        "WHERE sample_pk = :pk AND removed_at IS NULL RETURNING *",
        {"pk": sample_pk, "user_id": user["id"]},
        conn=db,
    )
    if not rows:
        raise HTTPException(status_code=404, detail="Sample is not in a baseline.")
    _audit(AuditActions.REMOVE_BASELINE_SAMPLE, user, rows[0], db)
    return rows[0]


def members(site: str, db, *, lab_id: int) -> list[dict]:
    """One lab's baseline for a site, each sample with the features that were approved.

    What a sample is scored against: pass the scored sample's lab. A ``lab_id`` of
    None matches nothing.
    """
    return _standing(site, db, lab_id=lab_id, every_lab=False)


def listing(site: str, db) -> list[dict]:
    """Every lab's baseline samples for a site, without the vectors.

    For showing to a caller, who the route then filters. Never for scoring.
    """
    return [
        {k: v for k, v in entry.items() if k != "kmer_vector"}
        for entry in _standing(site, db, lab_id=None, every_lab=True)
    ]


def _standing(site: str, db, *, lab_id: int | None, every_lab: bool) -> list[dict]:
    """The approvals for a site that have not ended."""
    return execute_query(
        """
        SELECT s.sample_id, e.lab_id, e.run_id, s.date_collected AS collection_date,
               e.approved_by_id, e.approved_at, d.unclassified_fraction, d.kmer_vector
        FROM site_baseline_entries e
        JOIN samples s ON s.id = e.sample_pk
        JOIN detection_inputs d ON d.run_id = e.run_id AND d.sample_id = s.sample_id
        WHERE e.removed_at IS NULL AND e.site_key = :site
          AND (:every_lab OR e.lab_id = :lab_id)
        ORDER BY s.date_collected, s.sample_id
        """,
        {"site": site, "lab_id": lab_id, "every_lab": every_lab},
        conn=db,
    )
