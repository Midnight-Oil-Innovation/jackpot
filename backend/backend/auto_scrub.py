"""Opt-in automatic scrubbing of a user's own uploads (#498).

The setting lives on the user: off, on until a date, or on with no end date.
Ingest asks ``is_on`` once, when it creates a sample, and records the answer on
the sample; nothing here re-reads the setting for a sample that already exists.
"""

from __future__ import annotations

import json
import logging
from collections import Counter
from datetime import date

from fastapi import HTTPException

from backend import local_runner
from backend.audit import AuditActions, log_audit
from backend.config import get_settings
from backend.database import execute_query, execute_write, get_db
from backend.notifications import NotificationEvents, create_notification

logger = logging.getLogger(__name__)


def read(user_id: int, conn=None) -> dict:
    """The user's setting as the API shows it. One whose end date passed is off.

    The end date is the last day the setting applies, by the API host's clock:
    the same clock the route checks a new end date against.
    """
    rows = execute_query(
        "SELECT auto_scrub, auto_scrub_until FROM users WHERE id = :id",
        {"id": user_id},
        conn=conn,
    )
    until = rows[0]["auto_scrub_until"] if rows else None
    if not rows or not rows[0]["auto_scrub"] or (until and until < date.today()):
        return {"enabled": False, "until": None}
    return {"enabled": True, "until": until.isoformat() if until else None}


def write(user_id: int, enabled: bool, until: date | None, conn=None) -> None:
    execute_write(
        "UPDATE users SET auto_scrub = :on, auto_scrub_until = :until, updated_at = NOW() "
        "WHERE id = :id RETURNING id",
        {"on": enabled, "until": until if enabled else None, "id": user_id},
        conn=conn,
    )


def is_on(user_id: int, conn=None) -> bool:
    return read(user_id, conn)["enabled"]


# ── the queue ────────────────────────────────────────────────────────────────
#
# samples.auto_scrub_status, for a sample whose uploader had the setting on:
#
#   QUEUED ──▶ RUNNING ──▶ DONE      the run marked the sample scrubbed
#     │  ▲        └──────▶ FAILED    the run ended and the sample is unscrubbed
#     ▼  │
#    HELD                            it cannot run yet; tried again every tick
#     └──────────────────▶ REFUSED   a launch by the uploader would be refused
#
# FAILED and REFUSED are final for the queue. A person can still launch the
# scrubber by hand, and a sample scrubbed that way becomes DONE.

# Launch refusals that say "not yet" about the deployment, not "no" about the
# uploader: the sample waits and the next tick asks again.
_HOLD = frozenset({"REFERENCE_DATA_MISSING", "SLURM_UNREACHABLE"})
_LOCK = "SELECT pg_advisory_xact_lock(hashtext('jackpot.auto_scrub'))"
_COLUMNS = "id, sample_id, project_id, auto_scrub_by_id, auto_scrub_status, auto_scrub_detail"


def run_queue() -> dict[str, int]:
    """One tick of the scrubber queue. Returns how many samples moved to each status.

    Running it again with nothing changed moves nothing: a launched sample waits
    for its run, a held one is asked about again and stays held, and the rest are
    final.
    """
    counts: Counter[str] = Counter()
    with get_db() as db:
        _settle(db, counts)
    seen: list[int] = []
    while True:
        sample = None
        try:
            # One sample per transaction, so one bad sample costs only itself. The
            # lock makes a second API process wait, so the two cannot both count
            # the same free slot.
            with get_db() as db:
                execute_query(_LOCK, conn=db)
                sample = _next(seen, db)
                if sample is None:
                    break
                seen.append(sample["id"])
                _move(sample, *_launch(sample, db), db, counts)
        except Exception:  # noqa: BLE001 — the sample must not block the queue behind it
            logger.exception("auto_scrub: launching for sample %s failed", sample and sample["id"])
            if sample is None:
                break
            detail = "The launch failed unexpectedly. The API log has the cause."
            with get_db() as db:
                # The failed transaction gave up its lock on the row, so read it
                # again: another process may have launched for it since.
                waiting = execute_query(
                    f"SELECT {_COLUMNS} FROM samples WHERE id = :id "  # noqa: S608
                    "AND auto_scrub_status IN ('QUEUED', 'HELD') FOR UPDATE",
                    {"id": sample["id"]},
                    conn=db,
                )
                if waiting:
                    _move(waiting[0], "REFUSED", None, detail, db, counts)
    return dict(counts)


def _settle(db, counts: Counter[str]) -> None:
    """Record how launched runs ended, and samples someone scrubbed by hand."""
    scrubbed = execute_query(
        f"SELECT {_COLUMNS} FROM samples WHERE scrub_status = 'COMPLETE' "  # noqa: S608
        "AND auto_scrub_status IN ('QUEUED', 'HELD', 'RUNNING') FOR UPDATE",
        conn=db,
    )
    for sample in scrubbed:
        _move(sample, "DONE", None, None, db, counts)
    ended = execute_query(
        "SELECT s.id, s.sample_id, s.project_id, s.auto_scrub_by_id, s.auto_scrub_status, "
        "s.auto_scrub_detail, s.auto_scrub_run_id, r.status AS run_status "
        "FROM samples s LEFT JOIN pipeline_runs r ON r.run_id = s.auto_scrub_run_id "
        "WHERE s.auto_scrub_status = 'RUNNING' "
        "AND (r.id IS NULL OR r.status NOT IN ('PENDING', 'QUEUED', 'RUNNING')) "
        "FOR UPDATE OF s",
        conn=db,
    )
    for sample in ended:
        run_id = sample["auto_scrub_run_id"]
        how = f"ended {sample['run_status']}" if sample["run_status"] else "no longer exists"
        detail = (
            f"Scrubber run {run_id} {how} and the sample is still unscrubbed. "
            "It is not tried again automatically; launch the scrubber to retry."
        )
        _move(sample, "FAILED", None, detail, db, counts)


def _next(seen: list[int], db) -> dict | None:
    """The next sample to launch for, locked, or None if there is none or no free slot."""
    in_flight = execute_query(
        "SELECT count(*) AS n FROM samples WHERE auto_scrub_status = 'RUNNING'", conn=db
    )[0]["n"]
    if in_flight >= get_settings().scrubber_max_concurrent:
        return None
    rows = execute_query(
        f"SELECT {_COLUMNS} FROM samples "  # noqa: S608
        "WHERE auto_scrub_status IN ('QUEUED', 'HELD') AND scrub_status = 'PENDING' "
        "AND id <> ALL(:seen) ORDER BY (auto_scrub_status = 'HELD'), id LIMIT 1 "
        "FOR UPDATE SKIP LOCKED",
        {"seen": seen},
        conn=db,
    )
    return rows[0] if rows else None


def _launch(sample: dict, db) -> tuple[str, str | None, str | None]:
    """Launch the scrubber for ``sample`` as its uploader: (status, run id, why not)."""
    from backend.routers import pipelines  # the router imports nothing from here

    uploader = execute_query(
        "SELECT id, email, name, organization_id, is_active FROM users "
        "WHERE id = :id AND is_active",
        {"id": sample["auto_scrub_by_id"]},
        conn=db,
    )
    if not uploader:
        return "REFUSED", None, "The uploader's account is no longer active."
    if sample["project_id"] is None:
        return "REFUSED", None, "The sample is in no project, and a run belongs to one."
    # The scrubbers this project is offered: its own first, then its lab's, then
    # shared ones, and the newest of those.
    offered = execute_query(
        "SELECT c.id FROM pipeline_catalog c JOIN projects p ON p.id = :project_id "
        "WHERE c.is_active AND c.pipeline_uri LIKE '%scrubber' "
        "AND (c.scope_lab_id IS NULL OR c.scope_lab_id = p.lab_id) "
        "AND (c.scope_project_id IS NULL OR c.scope_project_id = p.id) "
        "ORDER BY c.scope_project_id IS NULL, c.scope_lab_id IS NULL, c.id DESC",
        {"project_id": sample["project_id"]},
        conn=db,
    )
    pipeline_id = next(
        (c["id"] for c in offered if local_runner.pipeline_of(c["id"], db) == "scrubber"), None
    )
    if pipeline_id is None:
        return "HELD", None, "No scrubber pipeline is offered to this sample's project."

    # launch_run asks pipeline:run at the project and sample:read_detail on the
    # sample of the user it is given. Nothing here answers for the uploader.
    try:
        response = pipelines.launch_run(
            pipelines.LaunchRequest(
                pipeline_id=pipeline_id,
                sample_ids=[sample["sample_id"]],
                project_id=sample["project_id"],
                override_soft_warnings=True,
            ),
            uploader[0],
            db,
        )
    except HTTPException as exc:
        return "REFUSED", None, str(exc.detail)
    body = json.loads(response.body)
    if response.status_code == 201:
        return "RUNNING", body["data"]["run_id"], None
    refusal = body["error"]
    why = refusal["message"]
    if refusal["code"] == "REFERENCE_DATA_MISSING":
        # The launch message also carries the host's reference directory, which
        # is for the person at the terminal, not for everyone who reads the sample.
        why = f"Reference database not installed: {', '.join(refusal['detail']['missing'])}."
    return ("HELD" if refusal["code"] in _HOLD else "REFUSED"), None, why


def _move(
    sample: dict, status: str, run_id: str | None, detail: str | None, db, counts: Counter[str]
) -> None:
    """Record where ``sample`` now stands, once: the same answer again writes nothing."""
    before = (sample["auto_scrub_status"], sample["auto_scrub_detail"])
    if before == (status, detail):
        return
    execute_write(
        "UPDATE samples SET auto_scrub_status = :status, auto_scrub_detail = :detail, "
        "auto_scrub_run_id = COALESCE(:run_id, auto_scrub_run_id) WHERE id = :id RETURNING id",
        {"status": status, "detail": detail, "run_id": run_id, "id": sample["id"]},
        conn=db,
    )
    log_audit(
        action=AuditActions.AUTO_SCRUB,
        actor_id=None,  # the queue acted; the run itself is attributed to the uploader
        resource_type="sample",
        resource_id=str(sample["id"]),
        before={"auto_scrub_status": before[0]},
        after={"auto_scrub_status": status, "run_id": run_id, "detail": detail},
        metadata={"on_behalf_of": sample["auto_scrub_by_id"]},
        db_conn=db,
    )
    if detail:
        logger.warning("auto_scrub: sample %s is %s: %s", sample["sample_id"], status, detail)
        create_notification(
            recipient_id=sample["auto_scrub_by_id"],
            event_type=NotificationEvents.AUTO_SCRUB_NOT_RUN,
            title=f"Sample {sample['sample_id']} was not scrubbed automatically",
            body=detail,
            resource_type="sample",
            resource_id=str(sample["id"]),
            action_url=None,
            db_conn=db,
        )
    counts[status] += 1
