"""Which samples make up a collection site's baseline (#470).

The one writer and the one reader of ``site_baseline_entries``, with one exception:
the triggers of migration ``b7d40e1f9a25`` end an approval when what was approved
changes (the sample's id, lab, site or collection date, its archiving or deletion, or
the run's features). So a sample is in a baseline only from the moment someone holding
``anomaly:approve_baseline`` approves it until it is removed or changes, and nothing
but a new approval puts it back. The scoring (#471) is to read ``members``.

The species composition is defended the other way round: ``approve`` snapshots it
onto the entry, because a result reload rewrites ``taxonomic_profile`` wholesale and
a trigger there would end every approval on every reload. Migration
``c3a8e2b61f47`` has the reasoning.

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

# The composition the snapshot is of: Bracken's species lines of the approved run.
# A taxon with no name cannot be a JSON key, so it is not one.
_SPECIES_OF = (
    "t.run_id = d.run_id AND t.sample_id = s.sample_id "
    "AND t.tool_name = 'bracken' AND t.rank = 'species' AND t.taxon_name IS NOT NULL"
)


def _require_approver(user: dict, sample_id: str, db) -> tuple[int, int | None]:
    """``samples.id`` and the lab it was authorized at, if the caller may change
    that sample's baseline membership.

    The one check both writers go through. It takes nothing from the request but
    which sample is meant: the scope, and so who holds the capability over it, is
    the stored sample's. An unknown sample is refused like a forbidden one.

    The lab comes back because the caller holds the capability at a *scope*, and
    a sample's scope is its lab. ``permits`` resolves that scope on its own
    connection, so between this check and a write the sample may be moved to
    another lab, and the write would then be filed under a lab no approver of
    that lab ever approved it into. Both writers pin the lab read here, so a
    transfer in flight refuses instead of crossing tenants.
    """
    rows = execute_query(
        "SELECT id, lab_id FROM samples WHERE sample_id = :sample_id",
        {"sample_id": sample_id},
        conn=db,
    )
    if not rows or not permits(user, APPROVE_CAPABILITY, sample_id=rows[0]["id"]):
        raise HTTPException(status_code=403, detail=f"capability '{APPROVE_CAPABILITY}' required")
    return rows[0]["id"], rows[0]["lab_id"]


def _moved_lab(sample_pk: int, approved_lab: int | None, db) -> bool:
    """Whether the sample no longer sits in the lab the capability was checked at.

    Only to tell a transfer in flight apart from the other reasons a write finds no
    row, so the caller is told to read the sample again rather than that its run is
    unusable. The refusal itself is the ``lab_id`` test in the write.
    """
    rows = execute_query("SELECT lab_id FROM samples WHERE id = :pk", {"pk": sample_pk}, conn=db)
    return bool(rows) and rows[0]["lab_id"] != approved_lab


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
    """Put a sample, as ``run_id`` read it, into its own site's baseline.

    What the run read includes its species composition, stored on the entry here so
    that a later reload cannot move it.
    """
    sample_pk, approved_lab = _require_approver(user, sample_id, db)
    # The triggers end only approvals they can see. So a write in flight to the sample
    # or the run's row is waited for, and a later one waits for this commit. Sample
    # before row, the order a reload takes them in.
    if not lock_live_samples([sample_pk], db):
        raise HTTPException(status_code=404, detail="Sample not found.")
    # The run's features row is locked in a statement of its own, so the INSERT
    # below takes its snapshot after any reload in flight has committed. Holding
    # the lock inside the INSERT instead leaves the taxonomic_profile aggregate to
    # EvalPlanQual's recheck, which re-reads the locked row and is not a thing to
    # rest the composition's snapshot on: the entry could then be filed with the
    # features the reload wrote and the composition it replaced.
    execute_query(
        """
        SELECT 1 FROM detection_inputs d JOIN samples s ON s.sample_id = d.sample_id
        WHERE d.run_id = :run_id AND s.id = :pk
        FOR SHARE OF d
        """,
        {"run_id": run_id, "pk": sample_pk},
        conn=db,
    )
    # The sample_ids test is there because detection_inputs names its sample by a
    # string a PATCH can change.
    # ``species_percent`` is snapshotted rather than read back through the run,
    # because a reload rewrites ``taxonomic_profile`` wholesale and no trigger
    # watches it — see migration ``c3a8e2b61f47`` for why one would be wrong, and
    # for why the aggregate and the ``FOR SHARE`` need no lock of their own.
    # The aggregate sits in a subquery: ``FOR SHARE`` is not allowed beside an
    # aggregate at the same query level.
    rows = execute_write(
        f"""
        INSERT INTO site_baseline_entries
            (sample_pk, lab_id, site_key, run_id, approved_by_id, species_percent)
        SELECT s.id, s.lab_id, s.wwtp_name, d.run_id, :user_id,
               (SELECT jsonb_object_agg(t.taxon_name, t.abundance_percent)
                FROM taxonomic_profile t WHERE {_SPECIES_OF})
        FROM samples s, detection_inputs d, pipeline_runs r
        WHERE s.id = :pk AND s.wwtp_name <> ''
          AND s.lab_id IS NOT DISTINCT FROM :approved_lab
          AND d.run_id = :run_id AND d.sample_id = s.sample_id AND d.kmer_vector IS NOT NULL
          AND r.run_id = d.run_id AND r.status = 'COMPLETED' AND r.pipeline_name = :pipeline
          AND s.id = ANY(r.sample_ids)
          AND EXISTS (SELECT 1 FROM taxonomic_profile t WHERE {_SPECIES_OF})
        FOR SHARE OF d
        ON CONFLICT (sample_pk) WHERE removed_at IS NULL DO NOTHING
        RETURNING *
        """,  # noqa: S608 — _SPECIES_OF is a literal predicate, not caller input
        {
            "pk": sample_pk,
            "run_id": run_id,
            "user_id": user["id"],
            "approved_lab": approved_lab,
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
        if _moved_lab(sample_pk, approved_lab, db):
            raise HTTPException(
                status_code=409,
                detail="Sample changed lab while being approved; read it again and reapprove.",
            )
        raise HTTPException(
            status_code=422,
            detail=(
                "A baseline takes a sample with a collection site, as a completed "
                f"{METAGENOMICS_PIPELINE} run that stored its k-mer vector and its "
                "Bracken species profile read it."
            ),
        )
    _audit(AuditActions.APPROVE_BASELINE_SAMPLE, user, rows[0], db)
    return rows[0]


def remove(user: dict, sample_id: str, db) -> dict:
    """Take a sample out of the baseline it was approved into.

    The entry's own lab must be the lab the capability was checked at, for the same
    reason ``approve`` pins it: a baseline belongs to a lab, and a director of the
    lab a sample has moved to must not reach into the baseline it was approved into.
    A lab change ends the approval by trigger anyway; this is the case where the
    change lands between the check and this write.
    """
    sample_pk, approved_lab = _require_approver(user, sample_id, db)
    rows = execute_write(
        "UPDATE site_baseline_entries SET removed_at = NOW(), removed_by_id = :user_id "
        "WHERE sample_pk = :pk AND removed_at IS NULL "
        "AND lab_id IS NOT DISTINCT FROM :approved_lab RETURNING *",
        {"pk": sample_pk, "user_id": user["id"], "approved_lab": approved_lab},
        conn=db,
    )
    if not rows:
        raise HTTPException(status_code=404, detail="Sample is not in a baseline.")
    _audit(AuditActions.REMOVE_BASELINE_SAMPLE, user, rows[0], db)
    return rows[0]


def erase_snapshot(sample_pk: int, db) -> None:
    """Clear the stored composition on every entry of a sample, ended or standing.

    Called by ``deletion.vacuum_sample``, which erases the sample's typed results
    for the same reason: the snapshot is a copy of that sample's species
    composition, so leaving it behind leaves taxonomic data about a vacuumed
    sample in the database. The row itself stays, because an approval and its
    removal are the audit record of who admitted the sample to a baseline, and
    erasure is not supposed to erase that.

    The one writer of this table that does not go through ``_require_approver``,
    because vacuum is the platform completing a deletion a Lab Director already
    approved, not a change to who is in a baseline. The approval is already ended
    by then: ``b7d40e1f9a25``'s trigger fires on VACUUMED. Named as the exception
    in ``test_every_writer_of_the_baseline_goes_through_the_approver_check``.
    """
    execute_write(
        "UPDATE site_baseline_entries SET species_percent = '{}'::jsonb "
        "WHERE sample_pk = :pk RETURNING id",
        {"pk": sample_pk},
        conn=db,
    )


def members(site: str, db, *, lab_id: int | None) -> list[dict]:
    """One lab's baseline for a site, each sample with the features that were approved.

    What a sample is scored against: pass the scored sample's lab. A ``lab_id`` of
    None matches nothing, which is the point of admitting None in the annotation:
    ``samples.lab_id`` is nullable, so a caller scoring a site's samples has a lab of
    None to pass for some of them and the honest answer is an empty baseline. The
    annotation said ``int`` while the docstring said otherwise, and every caller that
    exercised the documented behaviour carried a ``pyright: ignore`` for it.
    """
    return _standing(site, db, lab_id=lab_id, every_lab=False)


def listing(site: str, db) -> list[dict]:
    """Every lab's baseline samples for a site, without the features the fit reads.

    For showing to a caller, who the route then filters. Never for scoring, so
    neither the vector nor the species snapshot is read at all — 2080 floats and a
    map of every species the run called, which a reader has no use for.
    """
    return _standing(site, db, lab_id=None, every_lab=True, features=False)


def _standing(
    site: str, db, *, lab_id: int | None, every_lab: bool, features: bool = True
) -> list[dict]:
    """The approvals for a site that have not ended."""
    return execute_query(
        f"""
        SELECT s.sample_id, e.lab_id, e.run_id, s.date_collected AS collection_date,
               e.approved_by_id, e.approved_at, d.unclassified_fraction
               {", d.kmer_vector, e.species_percent" if features else ""}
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
