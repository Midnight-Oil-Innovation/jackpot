# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2024-present Glen Otero
"""Sovereignty-compliant deletion lifecycle (B-CARE-3a..3g).

Service layer for the four-state lifecycle from
``docs/architecture/sovereignty-compliant-deletion.md``:

    ACTIVE → DELETION_REQUESTED → TOMBSTONED → VACUUMED

Routers own authorization (§10); this module owns state-machine
preconditions (§3), derivative sealing (§13 B-CARE-3b), the vacuum
sequence (§5/§13 B-CARE-3c), and audit wiring (B-CARE-3f). Every state
transition writes an ``audit_log`` row via the pre-existing
deletion-adjacent ``AuditActions`` constants — no parallel constants.

Vacuum ordering per §13: database content is cleared first in the
caller's transaction; storage deletes are issued after. A storage-delete
failure sets ``samples.vacuum_retry_at`` and records the failed URIs in
the ``HARD_DELETE_SAMPLE`` audit row so the scheduled job can retry.
"""

from __future__ import annotations

import logging
import shutil
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path

from fastapi import HTTPException

from backend.audit import AuditActions, log_audit
from backend.authz.reseed import sync_sample_access_grants
from backend.config import get_settings
from backend.database import execute_query, execute_write
from backend.federation.deletion_propagation import enqueue_deletion_events
from backend.file_fingerprint import local_path_of, object_of
from backend.notifications import create_notification
from backend.pipeline_schemas import RESULT_SCHEMAS
from backend.result_reads import output_dir, output_owners, outputs_missing
from backend.storage import StorageError, delete_file, file_exists, file_recoverable

logger = logging.getLogger(__name__)

# In-row content columns cleared at vacuum time (design §5). The CHECK
# constraint samples_vacuumed_content_gone_chk enforces these are NULL
# on every VACUUMED row.
CONTENT_URI_COLUMNS = (
    "fastq_r1_uri",
    "fastq_r2_uri",
    "raw_fastq_uri",
    "consensus_fasta_uri",
    "assembly_uri",
)

# Submission statuses that count as "pending external submission" for the
# DELETION_REQUESTED → TOMBSTONED precondition (§11).
_PENDING_SUBMISSION_STATUSES = (
    "READY_TO_SUBMIT",
    "SUBMITTED",
    "PARTIAL_SUCCESS",
    "EMBARGOED",
)


def get_sample_any_state(sample_id: int, conn) -> dict | None:
    """Fetch a sample with NO archive/deletion visibility filter.

    Lifecycle endpoints must see tombstoned and vacuumed rows that the
    normal query surfaces hide.
    """
    rows = execute_query(
        "SELECT * FROM samples WHERE id = :id LIMIT 1",
        {"id": sample_id},
        conn=conn,
    )
    return rows[0] if rows else None


def _audit(action, actor_id, sample_id, before, after, metadata, conn) -> None:
    log_audit(
        action=action,
        actor_id=actor_id,
        resource_type="sample",
        resource_id=str(sample_id),
        before=before,
        after=after,
        metadata=metadata,
        db_conn=conn,
    )


def _lifecycle_fields(row: dict) -> dict:
    return {
        "deletion_status": row.get("deletion_status"),
        "deletion_requested_at": str(row.get("deletion_requested_at") or ""),
        "tombstoned_at": str(row.get("tombstoned_at") or ""),
        "vacuumed_at": str(row.get("vacuumed_at") or ""),
        "deletion_reason": row.get("deletion_reason"),
    }


def request_deletion(sample: dict, actor: dict, reason: str, conn) -> dict:
    """ACTIVE → DELETION_REQUESTED (§3). Reason text is required."""
    if not reason or not reason.strip():
        raise HTTPException(status_code=422, detail="A deletion reason is required.")
    if sample["deletion_status"] != "ACTIVE":
        raise HTTPException(
            status_code=409,
            detail=(
                "Deletion already requested or in progress "
                f"(deletion_status={sample['deletion_status']})."
            ),
        )
    row = execute_write(
        "UPDATE samples SET deletion_status = 'DELETION_REQUESTED', "
        "deletion_requested_at = NOW(), deletion_requested_by_user_id = :uid, "
        "deletion_reason = :reason WHERE id = :id AND deletion_status = 'ACTIVE' "
        "RETURNING *",
        {"uid": actor["id"], "reason": reason.strip(), "id": sample["id"]},
        conn=conn,
    )[0]
    _audit(
        AuditActions.REQUEST_DELETION,
        actor["id"],
        sample["id"],
        _lifecycle_fields(sample),
        _lifecycle_fields(row),
        {"reason": reason.strip()},
        conn,
    )
    _notify_approvers(sample, actor, conn)
    return row


def _notify_approvers(sample: dict, actor: dict, conn) -> None:
    directors = execute_query(
        "SELECT user_id FROM lab_membership WHERE lab_id = :lab AND is_lab_director = TRUE",
        {"lab": sample["lab_id"]},
        conn=conn,
    )
    for d in directors:
        create_notification(
            recipient_id=d["user_id"],
            event_type="SAMPLE_DELETION_REQUESTED",
            title=f"Deletion requested for sample {sample['sample_id']}",
            body=f"User {actor.get('email', actor['id'])} requested deletion; approval needed.",
            resource_type="sample",
            resource_id=str(sample["id"]),
            action_url=f"/samples/{sample['id']}",
            db_conn=conn,
        )


def cancel_deletion(sample: dict, actor: dict, conn) -> dict:
    """DELETION_REQUESTED → ACTIVE (§3 cancel)."""
    if sample["deletion_status"] != "DELETION_REQUESTED":
        raise HTTPException(
            status_code=409,
            detail=f"No pending deletion request (deletion_status={sample['deletion_status']}).",
        )
    row = execute_write(
        "UPDATE samples SET deletion_status = 'ACTIVE', deletion_requested_at = NULL, "
        "deletion_requested_by_user_id = NULL, deletion_reason = NULL "
        "WHERE id = :id RETURNING *",
        {"id": sample["id"]},
        conn=conn,
    )[0]
    _audit(
        AuditActions.DENY_DELETION,
        actor["id"],
        sample["id"],
        _lifecycle_fields(sample),
        _lifecycle_fields(row),
        {"stage": "cancelled"},
        conn,
    )
    return row


def approve_deletion(sample: dict, actor: dict, conn, *, self_approve: bool = False) -> dict:
    """DELETION_REQUESTED → TOMBSTONED (§3 approve) + derivative sealing (3b)."""
    if sample["deletion_status"] != "DELETION_REQUESTED":
        raise HTTPException(
            status_code=409,
            detail=(
                f"Sample is not deletion-requested (deletion_status={sample['deletion_status']})."
            ),
        )
    # Separation of duties (§6.2-1b) is decided by permit(), not here. M3 made
    # it the deletion.separation_of_duties DENY policy; the route evaluates it
    # with the self-approve condition derived from whether the caller holds
    # deletion:self_approve, so re-deriving it from is_platform_admin would be
    # a second, weaker copy of the rule reading a column M2-DROP removes.
    #
    # `self_approve` survives as a parameter because the audit metadata below
    # records whether the escape was used, which is the whole point of calling
    # it audited.
    pending = execute_query(
        "SELECT sub.id, sub.status FROM submissions sub "
        "JOIN submission_samples ss ON ss.submission_id = sub.id "
        "WHERE ss.sample_id_fk = :id AND sub.is_archived = FALSE "
        f"AND sub.status IN {_PENDING_SUBMISSION_STATUSES}",
        {"id": sample["id"]},
        conn=conn,
    )
    if pending:
        raise HTTPException(
            status_code=409,
            detail=(
                "PENDING_EXTERNAL_SUBMISSION: withdraw or resolve submission(s) "
                f"{[p['id'] for p in pending]} before approving deletion."
            ),
        )
    row = execute_write(
        "UPDATE samples SET deletion_status = 'TOMBSTONED', tombstoned_at = NOW() "
        "WHERE id = :id RETURNING *",
        {"id": sample["id"]},
        conn=conn,
    )[0]
    _seal_derivatives(row, actor, conn)
    # B-CARE-4 (§9): tombstone events MUST reach all federation peers
    # within the SLA. Enqueued here in the same transaction; the
    # propagation job delivers and collects signed receipts.
    enqueue_deletion_events(row, "TOMBSTONE", conn)
    _audit(
        AuditActions.APPROVE_DELETION,
        actor["id"],
        sample["id"],
        _lifecycle_fields(sample),
        _lifecycle_fields(row),
        {"self_approve": self_approve},
        conn,
    )
    return row


def _seal_derivatives(sample: dict, actor: dict, conn) -> None:
    """Seal derivative rows in the caller's transaction (§13 B-CARE-3b)."""
    sealed = execute_write(
        "UPDATE pipeline_results SET tombstoned = TRUE WHERE sample_id = :sid RETURNING id",
        {"sid": sample["sample_id"]},
        conn=conn,
    )
    revoked = execute_write(
        "UPDATE sample_access_grants SET revoked = TRUE, revoked_at = NOW() "
        "WHERE sample_id = :id AND revoked = FALSE RETURNING id",
        {"id": sample["id"]},
        conn=conn,
    )
    # Every requester at once — no requester_id filter. A tombstoned sample
    # conveys access to nobody, and leaving capability grants behind would let
    # the guard allow a read the access table has already withdrawn.
    sync_sample_access_grants(conn, sample_id=sample["id"])
    memberships = execute_query(
        "SELECT * FROM dataset_files WHERE original_sample_id = :id",
        {"id": sample["id"]},
        conn=conn,
    )
    execute_write(
        "DELETE FROM dataset_files WHERE original_sample_id = :id RETURNING id",
        {"id": sample["id"]},
        conn=conn,
    )
    cancelled = execute_write(
        "UPDATE pipeline_runs SET status = 'CANCELLED', completed_at = NOW() "
        "WHERE :id = ANY(sample_ids) AND status IN ('PENDING', 'QUEUED', 'RUNNING') "
        "RETURNING id",
        {"id": sample["id"]},
        conn=conn,
    )
    _audit(
        AuditActions.SOFT_DELETE_SAMPLE,
        actor["id"],
        sample["id"],
        None,
        None,
        {
            "pipeline_results_sealed": len(sealed),
            "grants_revoked": len(revoked),
            # IDs stashed so reverse_tombstone restores exactly these grants
            # (a grant revoked before tombstoning must stay revoked).
            "grants_revoked_ids": [g["id"] for g in revoked],
            # Full rows stashed so reverse_tombstone can restore memberships.
            "dataset_files_removed": [
                {k: (str(v) if v is not None else None) for k, v in m.items()} for m in memberships
            ],
            "pipeline_runs_cancelled": [c["id"] for c in cancelled],
            "cancel_reason": "SAMPLE_TOMBSTONED",
        },
        conn,
    )


def reverse_tombstone(sample: dict, actor: dict, conn) -> dict:
    """TOMBSTONED → ACTIVE (§3 reversal, platform admin only — router enforces)."""
    if sample["deletion_status"] != "TOMBSTONED" or sample.get("vacuumed_at"):
        raise HTTPException(
            status_code=409,
            detail=(
                "Only tombstoned, not-yet-vacuumed samples can be reversed "
                f"(deletion_status={sample['deletion_status']})."
            ),
        )
    row = execute_write(
        "UPDATE samples SET deletion_status = 'ACTIVE', deletion_requested_at = NULL, "
        "deletion_requested_by_user_id = NULL, deletion_reason = NULL, "
        "tombstoned_at = NULL WHERE id = :id RETURNING *",
        {"id": sample["id"]},
        conn=conn,
    )[0]
    execute_write(
        "UPDATE pipeline_results SET tombstoned = FALSE WHERE sample_id = :sid RETURNING id",
        {"sid": sample["sample_id"]},
        conn=conn,
    )
    _restore_sealed_grants(sample, conn)
    _restore_dataset_memberships(sample, conn)
    _audit(
        AuditActions.DENY_DELETION,
        actor["id"],
        sample["id"],
        _lifecycle_fields(sample),
        _lifecycle_fields(row),
        {"stage": "reverse_tombstone"},
        conn,
    )
    return row


def _restore_sealed_grants(sample: dict, conn) -> None:
    """Un-revoke exactly the grants that tombstone sealing revoked."""
    rows = execute_query(
        "SELECT metadata FROM audit_log WHERE action = :a AND resource_type = 'sample' "
        "AND resource_id = :rid ORDER BY id DESC LIMIT 1",
        {"a": AuditActions.SOFT_DELETE_SAMPLE, "rid": str(sample["id"])},
        conn=conn,
    )
    if not rows or not rows[0].get("metadata"):
        return
    ids = [int(g) for g in rows[0]["metadata"].get("grants_revoked_ids", [])]
    if ids:
        execute_write(
            "UPDATE sample_access_grants SET revoked = FALSE, revoked_at = NULL "
            "WHERE id = ANY(:ids) RETURNING id",
            {"ids": ids},
            conn=conn,
        )
        # Reversing the tombstone restores the rows; the grants must follow or
        # the restored access exists only in the access table.
        sync_sample_access_grants(conn, sample_id=sample["id"])


def _restore_dataset_memberships(sample: dict, conn) -> None:
    rows = execute_query(
        "SELECT metadata FROM audit_log WHERE action = :a AND resource_type = 'sample' "
        "AND resource_id = :rid ORDER BY id DESC LIMIT 1",
        {"a": AuditActions.SOFT_DELETE_SAMPLE, "rid": str(sample["id"])},
        conn=conn,
    )
    if not rows or not rows[0].get("metadata"):
        return
    for m in rows[0]["metadata"].get("dataset_files_removed", []):
        dataset = execute_query(
            "SELECT id FROM analytical_datasets WHERE id = :d",
            {"d": int(m["analytical_dataset_id"])},
            conn=conn,
        )
        if not dataset:
            continue  # dataset no longer exists — nothing to restore into
        execute_write(
            "INSERT INTO dataset_files (analytical_dataset_id, original_sample_id, "
            "gcs_file_path, file_size, status) VALUES (:d, :s, :p, :z, :st) RETURNING id",
            {
                "d": int(m["analytical_dataset_id"]),
                "s": sample["id"],
                "p": m["gcs_file_path"],
                "z": int(m["file_size"]) if m.get("file_size") else None,
                "st": m.get("status") or "PENDING",
            },
            conn=conn,
        )


def _delete_storage_uri(uri: str) -> str:
    """Delete what ``uri`` names and say what that proves about its bytes.

    ``"deleted"``: they were here and this call erased them. ``"unaccounted"``:
    nothing was seen here, or another hardlink still holds them. ``"retained"``: the
    bucket keeps a noncurrent or soft-deleted copy of them. ``"failed"``: try
    again. ``"skipped"``: neither a bucket object nor a file inside managed local
    storage once symlinks are resolved, so not ours to delete.
    """
    target = object_of(uri)
    try:
        if not isinstance(target, str):
            # Backends call deleting a missing object a success, so look first. A
            # look that fails must not stop the delete; it only proves nothing.
            try:
                existed = file_exists(*target)
            except StorageError:
                logger.warning("vacuum: could not check %s before deleting it", uri)
                existed = False
            delete_file(*target)
            try:
                if file_recoverable(*target):
                    return "retained"
            except StorageError:
                logger.warning("vacuum: could not list what is left of %s", uri)
                existed = False
            return "deleted" if existed else "unaccounted"
        path, root = local_path_of(uri), get_settings().local_storage_root
        if path and root:
            file, managed = Path(path), Path(root).expanduser().resolve()
            if file != managed and file.is_relative_to(managed):
                try:
                    only_name = file.lstat().st_nlink == 1
                    file.unlink()
                except FileNotFoundError:
                    only_name = False
                Path(f"{path}.jackpot-meta").unlink(missing_ok=True)
                return "deleted" if only_name else "unaccounted"
    except (StorageError, OSError):
        logger.exception("vacuum: storage delete failed for %s", uri)
        return "failed"
    logger.warning("vacuum: not deleted, outside managed storage: %s", uri)
    return "skipped"


def _delete_storage_uris(uris: Iterable[str]) -> dict[str, str]:
    """The outcome for each of ``uris``, deleting each object once.

    Spellings of one object share its outcome: the second would find it absent
    only because the first erased it.
    """
    outcomes: dict[str, str] = {}
    by_object: dict[tuple[str, str] | str, str] = {}
    for uri in sorted(uris):
        # Not object_of for a local file: it folds case, and two files that
        # differ only in case each need their own delete.
        target = local_path_of(uri) or object_of(uri)
        if target not in by_object:
            by_object[target] = _delete_storage_uri(uri)
        outcomes[uri] = by_object[target]
    return outcomes


# Every column of a file row that names bytes. Any of them keeps an object that
# another sample shares; which of them vacuum erases is file_locations().
_FILE_LOCATIONS = "ARRAY[uri, raw_uri, original_uri] || COALESCE(alternate_uris, ARRAY[]::TEXT[])"


def file_locations(sample_id: int, conn) -> tuple[set[str], set[str]]:
    """``(own, unproven)`` locations named by the sample's file rows.

    No unproven location is the same object as an own one. A ``samples`` column
    proves nothing either way: a client may have written it.

    The content-hash merge moves another sample's locations into the surviving
    row's ``alternate_uris`` and keeps no record of whose they were, so the
    aliases of a row that was ever a survivor are not shown to be this sample's.
    Failing to delete can be put right later; deleting cannot.

    ponytail: recording the sample per location (a migration) is what would let
    a merged row's own aliases be erased too.
    """
    rows = execute_query(
        """
        SELECT ARRAY[f.uri, f.raw_uri, f.original_uri] AS own,
               COALESCE(f.alternate_uris, ARRAY[]::TEXT[]) AS aliases,
               EXISTS (
                   SELECT 1 FROM audit_log a
                   WHERE a.action = :merge AND a.resource_type = 'sample_files'
                     AND a.resource_id = f.id::text
               ) AS merged
        FROM sample_files f
        WHERE f.sample_id_fk = :id
        """,
        {"id": sample_id, "merge": AuditActions.RECONCILE_SAMPLE_FILES_HASH_COLLISION},
        conn=conn,
    )
    own, unproven = set(), set()
    for row in rows:
        own.update(u for u in row["own"] if u)
        (unproven if row["merged"] else own).update(row["aliases"])
    own_objects = {object_of(u) for u in own}
    return own, {u for u in unproven if object_of(u) not in own_objects}


def _named_elsewhere(uris: set[str], sample_id: int, conn) -> set[str]:
    """The ``uris`` whose object another sample still names, in any spelling."""
    targets = {u: object_of(u) for u in uris}
    if not targets:
        return set()
    # strpos narrows the rows; object_of decides. A local file has too many
    # spellings to search for, so it matches every row.
    needles = [
        t[1] if isinstance(t, tuple) else "" if t.startswith("file://") else t
        for t in targets.values()
    ]
    rows = execute_query(
        f"""
        SELECT r.u FROM (
            SELECT sample_id_fk AS sid, unnest({_FILE_LOCATIONS}) AS u
              FROM sample_files
            UNION ALL
            SELECT id, unnest(ARRAY[{", ".join(CONTENT_URI_COLUMNS)}]) FROM samples
        ) r
        WHERE r.sid <> :id
          AND EXISTS (SELECT 1 FROM unnest(CAST(:needles AS TEXT[])) n WHERE strpos(r.u, n) > 0)
        """,
        {"id": sample_id, "needles": needles},
        conn=conn,
    )
    others = {object_of(r["u"]) for r in rows}
    return {u for u, target in targets.items() if target in others}


# What the sample routes treat as existing; anything serving or writing data
# derived from a sample asks with the same words.
_LIVE = "is_archived = FALSE AND deletion_status NOT IN ('TOMBSTONED', 'VACUUMED')"


def get_live_sample(sample_id: int, conn) -> dict | None:
    """The sample, unless it is archived, tombstoned or vacuumed."""
    rows = execute_query(
        f"SELECT * FROM samples WHERE id = :id AND {_LIVE} LIMIT 1",
        {"id": sample_id},
        conn=conn,
    )
    return rows[0] if rows else None


def lock_live_samples(sample_ids: list[int], conn) -> list[dict]:
    """The live ones among ``sample_ids``, held until ``conn``'s transaction ends.

    A deletion waits for the holder to commit, so its sealing sees what was
    written. Ordered, so two holders cannot deadlock.
    """
    return execute_query(
        f"SELECT id, sample_id FROM samples WHERE id = ANY(:ids) AND {_LIVE} ORDER BY id FOR SHARE",
        {"ids": sample_ids},
        conn=conn,
    )


def _remove_run_outputs(sample: dict, conn) -> tuple[list[str], list[str], set[str]]:
    """Erase what local runs over this sample left on this machine (§5).

    Removes the sample's own files, the MultiQC report (it aggregates the
    sample) and the work directory (it holds copies of the reads). Nothing is
    removed while any of those runs still has a live process; the sample stays
    TOMBSTONED for the next attempt, as it does if a removal fails.

    Returns ``(run ids cleared, run ids whose files are unaccounted for, paths
    of the files this call erased)``. The second must not be reported as erased:
    a run that started, whatever became of it, may have written files that now
    live elsewhere when its directories are missing or an output is a link. A run whose nextflow
    finished cleanly (completed, or failed only at loading) also published every
    file of this sample, so each one is expected.
    """
    # The runner imports the loader, which imports this module.
    from backend import local_runner
    from backend.result_loading import LOAD_FAILED

    runs = execute_query(
        "SELECT * FROM pipeline_runs WHERE launcher_type = 'local' AND :id = ANY(sample_ids)",
        {"id": sample["id"]},
        conn=conn,
    )
    locks = []
    try:
        for run in runs:
            try:
                locks.append(local_runner._lock(Path(run["work_dir"]).parent))
            except BlockingIOError:
                raise HTTPException(
                    status_code=409,
                    detail=(
                        f"Run {run['run_id']} still has a process writing its files; "
                        "vacuum again once it has stopped."
                    ),
                ) from None
            except FileNotFoundError:
                pass  # no run directory, so no process either
        cleared, unaccounted, erased = [], [], set()
        for run in runs:
            root = output_dir(run)
            files = [root / name for name in output_owners([sample["sample_id"]])] if root else []
            published = run["status"] == "COMPLETED" or (run["log_tail"] or "").startswith(
                LOAD_FAILED
            )
            # The runner records input_scrub_status just before it starts nextflow.
            started = published or run["input_scrub_status"] is not None
            gone = not (root and root.is_dir() and Path(run["work_dir"]).parent.is_dir())
            pipeline = local_runner.pipeline_of(run["pipeline_catalog_id"], conn) or ""
            missing = started and (
                root is None  # implies gone; spelled out for the type checker
                or gone
                or published
                and outputs_missing(root, sample["sample_id"], pipeline)
            )
            for file in files:
                # Only a file's one name takes its bytes with it: not a link, and
                # not a file already gone, which may only have been moved.
                if file.is_symlink() or (file.is_file() and file.stat().st_nlink > 1):
                    missing = True
                elif file.is_file():
                    erased.add(str(file.resolve()))
                file.unlink(missing_ok=True)
            (unaccounted if missing else cleared).append(run["run_id"])
            for directory in ([root / "multiqc"] if root else []) + [Path(run["work_dir"])]:
                if directory.exists():
                    shutil.rmtree(directory)
        return cleared, unaccounted, erased
    finally:
        for lock in locks:
            lock.close()


def vacuum_sample(
    sample: dict,
    actor_id: int | None,
    conn,
    *,
    trigger: str,
    justification: str | None = None,
) -> dict:
    """TOMBSTONED → VACUUMED (§5, §13 B-CARE-3c/3d).

    DB content is cleared first in the caller's transaction; storage
    deletes follow. Failed deletes set ``vacuum_retry_at`` and are stored
    in the ``HARD_DELETE_SAMPLE`` audit row for the retry job.
    """
    if sample["deletion_status"] != "TOMBSTONED":
        raise HTTPException(
            status_code=409,
            detail=(
                "Only tombstoned samples can be vacuumed "
                f"(deletion_status={sample['deletion_status']})."
            ),
        )
    outputs_removed, outputs_not_found, erased = _remove_run_outputs(sample, conn)
    uris = {sample[c] for c in CONTENT_URI_COLUMNS if sample.get(c)}
    own, unproven = file_locations(sample["id"], conn)
    uris |= own
    unproven_objects = {object_of(u) for u in unproven}
    held = {u for u in uris if object_of(u) in unproven_objects}  # named by a column
    unproven = sorted(unproven | held)
    uris -= held
    # An object another sample still names must survive this sample's vacuum.
    kept_shared = sorted(_named_elsewhere(uris, sample["id"], conn))
    uris -= set(kept_shared)
    if unproven or kept_shared:
        logger.warning(
            "vacuum: sample %s: kept %d location(s) not shown to be its own, %d shared",
            sample["id"],
            len(unproven),
            len(kept_shared),
        )

    sentinel_ts = datetime.now(UTC).isoformat()
    for table in RESULT_SCHEMAS:  # typed results are data about the sample too
        execute_write(
            f"DELETE FROM {table} WHERE sample_id = :sid RETURNING id",  # noqa: S608
            {"sid": sample["sample_id"]},
            conn=conn,
        )
    # So is the species composition copied onto a baseline approval (#471). The
    # approval row survives as the audit record of who admitted the sample; what
    # it copied of the sample does not.
    #
    # Imported here, not at module scope: site_baseline takes lock_live_samples
    # from this module, so a top-level import is a cycle.
    from backend import site_baseline

    site_baseline.erase_snapshot(sample["id"], conn)
    execute_write(
        "UPDATE pipeline_results SET tombstoned = TRUE, metrics = CAST(:sent AS JSONB), "
        "results_json = CAST(:sent AS JSONB) WHERE sample_id = :sid RETURNING id",
        {
            "sid": sample["sample_id"],
            "sent": f'{{"vacuumed": true, "vacuumed_at": "{sentinel_ts}"}}',
        },
        conn=conn,
    )
    execute_write(
        "DELETE FROM sample_files WHERE sample_id_fk = :id RETURNING id",
        {"id": sample["id"]},
        conn=conn,
    )
    execute_write(
        "DELETE FROM dataset_files WHERE original_sample_id = :id RETURNING id",
        {"id": sample["id"]},
        conn=conn,
    )
    row = execute_write(
        "UPDATE samples SET "
        + ", ".join(f"{c} = NULL" for c in CONTENT_URI_COLUMNS)
        + ", deletion_status = 'VACUUMED', vacuumed_at = NOW() WHERE id = :id RETURNING *",
        {"id": sample["id"]},
        conn=conn,
    )[0]
    _audit(
        AuditActions.COMPLETE_DELETION,
        actor_id,
        sample["id"],
        _lifecycle_fields(sample),
        _lifecycle_fields(row),
        {"trigger": trigger, "justification": justification},
        conn,
    )

    # A sample's cleaned reads are a run's outputs, outside managed storage.
    with_run = {uri for uri in uris if local_path_of(uri) in erased}
    outcomes = _delete_storage_uris(uris - with_run) | dict.fromkeys(with_run, "deleted")
    deleted, failed, skipped, unaccounted, retained = (
        sorted(u for u, o in outcomes.items() if o == outcome)
        for outcome in ("deleted", "failed", "skipped", "unaccounted", "retained")
    )
    if failed:
        execute_write(
            "UPDATE samples SET vacuum_retry_at = NOW() WHERE id = :id RETURNING id",
            {"id": sample["id"]},
            conn=conn,
        )
    _audit(
        AuditActions.HARD_DELETE_SAMPLE,
        actor_id,
        sample["id"],
        None,
        None,
        {
            "trigger": trigger,
            "storage_deleted": deleted,
            "storage_failed": failed,
            "storage_skipped": skipped,
            "storage_unaccounted": unaccounted,
            "storage_retained": retained,
            "storage_not_proven": unproven,
            "storage_kept_shared": kept_shared,
            "run_outputs_removed": outputs_removed,
            "run_outputs_not_found": outputs_not_found,
        },
        conn,
    )
    # B-CARE-4 (§9): vacuum events follow the same propagation pattern as
    # tombstone events; peers that fail to acknowledge within 2× the SLA
    # are auto-flagged for operator intervention.
    enqueue_deletion_events(row, "VACUUM", conn)
    return row


def retry_failed_storage_deletes(conn) -> int:
    """Retry storage deletes recorded as failed by a prior vacuum."""
    retried = 0
    rows = execute_query(
        "SELECT id FROM samples WHERE deletion_status = 'VACUUMED' AND vacuum_retry_at IS NOT NULL",
        conn=conn,
    )
    for r in rows:
        audit = execute_query(
            "SELECT metadata FROM audit_log WHERE action = :a AND resource_type = 'sample' "
            "AND resource_id = :rid ORDER BY id DESC LIMIT 1",
            {"a": AuditActions.HARD_DELETE_SAMPLE, "rid": str(r["id"])},
            conn=conn,
        )
        pending = (audit[0].get("metadata") or {}).get("storage_failed", []) if audit else []
        # Another sample may have registered the object since the failure.
        kept = _named_elsewhere(set(pending), r["id"], conn)
        pending = [u for u in pending if u not in kept]
        outcomes = _delete_storage_uris(pending)
        still_failed = [u for u in pending if outcomes[u] == "failed"]
        if not still_failed:
            execute_write(
                "UPDATE samples SET vacuum_retry_at = NULL WHERE id = :id RETURNING id",
                {"id": r["id"]},
                conn=conn,
            )
            retried += 1
        _audit(
            AuditActions.HARD_DELETE_SAMPLE,
            None,
            r["id"],
            None,
            None,
            {
                "trigger": "retry",
                "storage_deleted": [u for u in pending if outcomes[u] == "deleted"],
                "storage_failed": still_failed,
                "storage_skipped": [u for u in pending if outcomes[u] == "skipped"],
                "storage_unaccounted": [u for u in pending if outcomes[u] == "unaccounted"],
                "storage_retained": [u for u in pending if outcomes[u] == "retained"],
                "storage_kept_shared": sorted(kept),
            },
            conn,
        )
    return retried


def deletion_report(sample: dict, conn) -> dict:
    """RTBF confirmation report (B-CARE-3g): lifecycle + erasure state."""
    file_count = execute_query(
        "SELECT COUNT(*) AS n FROM sample_files WHERE sample_id_fk = :id",
        {"id": sample["id"]},
        conn=conn,
    )[0]["n"]
    trail = execute_query(
        'SELECT action, actor_id, "timestamp" FROM audit_log '
        "WHERE resource_type = 'sample' AND resource_id = :rid AND action IN "
        "('REQUEST_DELETION', 'APPROVE_DELETION', 'DENY_DELETION', "
        "'SOFT_DELETE_SAMPLE', 'COMPLETE_DELETION', 'HARD_DELETE_SAMPLE') "
        "ORDER BY id",
        {"rid": str(sample["id"])},
        conn=conn,
    )
    retractions = execute_query(
        "SELECT repository, accession, retraction_protocol, status, requested_at "
        "FROM external_retraction_requests WHERE sample_id = :id ORDER BY id",
        {"id": sample["id"]},
        conn=conn,
    )
    hard_deletes = [
        row["metadata"] or {}
        for row in execute_query(
            "SELECT metadata FROM audit_log WHERE action = :a AND resource_type = 'sample' "
            "AND resource_id = :rid ORDER BY id",
            {"a": AuditActions.HARD_DELETE_SAMPLE, "rid": str(sample["id"])},
            conn=conn,
        )
    ]
    not_found = [run_id for m in hard_deletes for run_id in m.get("run_outputs_not_found", [])]
    # Counts only: these may be other samples' locations. The audit rows name them.
    not_proven, kept_shared, skipped, unaccounted, retained = (
        len({uri for m in hard_deletes for uri in m.get(key, [])})
        for key in (
            "storage_not_proven",
            "storage_kept_shared",
            "storage_skipped",
            "storage_unaccounted",
            "storage_retained",
        )
    )
    # A row without the key did not look, which is not the same as finding none.
    unverified = sum(
        not {"storage_kept_shared", "storage_skipped", "storage_unaccounted", "storage_retained"}
        <= m.keys()
        for m in hard_deletes
    )
    merges = execute_query(
        "SELECT metadata->>'merged_sample_id' AS owner FROM audit_log WHERE action = :a "
        "AND (metadata->>'merged_sample_id' = :id OR "
        "(metadata->>'merged_sample_id' IS NULL AND \"timestamp\" >= :created))",
        {
            "a": AuditActions.RECONCILE_SAMPLE_FILES_HASH_COLLISION,
            "id": str(sample["id"]),
            "created": sample["ingest_timestamp"],
        },
        conn=conn,
    )
    merged_away = sum(m["owner"] is not None for m in merges)
    unattributed = len(merges) - merged_away
    retry_pending = sample.get("vacuum_retry_at") is not None
    previously_published = bool(
        sample.get("biosample_accession")
        or sample.get("sra_accession")
        or sample.get("genbank_accession")
        or sample.get("gisaid_accession")
        or sample.get("ncbi_submission_status") not in (None, "NOT_SUBMITTED")
        or sample.get("gisaid_submission_status") not in (None, "NOT_SUBMITTED")
    )
    return {
        "sample_id": sample["id"],
        "external_sample_id": sample["sample_id"],
        **_lifecycle_fields(sample),
        "content_erased": (
            sample["deletion_status"] == "VACUUMED"
            and all(not sample.get(c) for c in CONTENT_URI_COLUMNS)
            and file_count == 0
            and bool(hard_deletes)
            and not (not_found or retry_pending or unverified)
            and not (not_proven or kept_shared or skipped or unaccounted or retained)
            and not (merged_away or unattributed)
        ),
        "run_outputs_not_found": not_found,
        "storage_not_proven_count": not_proven,
        "storage_kept_shared_count": kept_shared,
        "storage_merged_away_count": merged_away,
        "storage_merged_unattributed_count": unattributed,
        "storage_skipped_count": skipped,
        "storage_unaccounted_count": unaccounted,
        "storage_retained_count": retained,
        "storage_unverified_delete_count": unverified,
        "registered_file_count": file_count,
        "storage_delete_retry_pending": retry_pending,
        "previously_published": previously_published,
        "audit_trail": [
            {"action": t["action"], "actor_id": t["actor_id"], "at": str(t["timestamp"])}
            for t in trail
        ],
        "external_retraction_requests": [
            {**r, "requested_at": str(r["requested_at"])} for r in retractions
        ],
    }


def record_retraction_request(
    sample: dict,
    actor: dict,
    conn,
    *,
    repository: str,
    accession: str | None,
    retraction_protocol: str | None,
) -> dict:
    """B-CARE-3g stub: record external-retraction intent. No protocol I/O."""
    row = execute_write(
        "INSERT INTO external_retraction_requests "
        "(sample_id, repository, accession, retraction_protocol, requested_by_user_id) "
        "VALUES (:sid, :repo, :acc, :proto, :uid) RETURNING *",
        {
            "sid": sample["id"],
            "repo": repository,
            "acc": accession,
            "proto": retraction_protocol,
            "uid": actor["id"],
        },
        conn=conn,
    )[0]
    _audit(
        AuditActions.REQUEST_DELETION,
        actor["id"],
        sample["id"],
        None,
        None,
        {"kind": "external_retraction", "repository": repository, "accession": accession},
        conn,
    )
    return row
