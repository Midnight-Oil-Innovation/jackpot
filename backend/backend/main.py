import logging
from contextlib import asynccontextmanager

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from jackpot_schema import schema_version
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware

from backend.config import get_settings
from backend.credentials import credentials
from backend.database import execute_query, get_db
from backend.jobs import (
    cleanup_expired_import_sessions,
    cleanup_old_refresh_tokens,
    compute_full_content_hash,
    propagate_federation_deletion_events_job,
    release_embargoed_submissions,
    run_access_request_job,
    run_pii_scan_job,
    run_scrubber_queue_job,
    vacuum_tombstoned_samples_job,
    verify_file_references,
)
from backend.local_runner import run_local_queue
from backend.local_runner import shutdown as stop_local_run
from backend.log_poller import poll_cluster_run_logs
from backend.logging_config import configure_logging
from backend.middleware import RequestIDMiddleware
from backend.rate_limit import limiter
from backend.responses import error
from backend.routers import (
    archive_requests,
    auth,
    billing,
    byop,
    dataharmonizer,
    dataset_access,
    datasets,
    domain_whitelist,
    federation,
    files,
    gisaid,
    import_mappings,
    imports,
    ingest,
    labs,
    ncbi_submissions,
    notifications,
    organizations,
    pipelines,
    profiles,
    projects,
    sample_access,
    samples,
    saved_searches,
    sequencing_labs,
    submissions,
    templates,
    tokens,
    users,
    wastewater,
)
from backend.routers import (
    settings as settings_router,
)
from backend.services.byop_quarterly_revalidation import register as register_byop_revalidation
from backend.submissions import recover_interrupted_executions
from backend.version import __version__

scheduler = AsyncIOScheduler()
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    configure_logging()
    get_settings().validate_for_production()
    credentials.validate_required()

    # I-3a: recover any submissions left in EXECUTING by a prior shutdown.
    # Per Critical Rule 60, the DB row survives a restart but the
    # in-flight Seqsender subprocess does not; we transition each row to
    # EXECUTION_INTERRUPTED so the user can decide whether to retry. The
    # query is a no-op when no submissions are in EXECUTING — backed by
    # the partial index added in migration 3644749bf4c6.
    with get_db() as db:
        counters = recover_interrupted_executions(db)
        if counters.get("recovered", 0) > 0:
            logger.warning(
                "i3a recovery: transitioned %d submission(s) from EXECUTING "
                "to EXECUTION_INTERRUPTED",
                counters["recovered"],
            )

    if get_settings().scheduler_enabled:
        scheduler.add_job(
            run_scrubber_queue_job,
            "interval",
            seconds=60,
            id="scrubber_queue",
            replace_existing=True,
        )
        scheduler.add_job(
            run_access_request_job,
            "cron",
            hour=2,
            minute=0,
            id="access_request_expiry",
            replace_existing=True,
        )
        scheduler.add_job(
            compute_full_content_hash,
            "interval",
            seconds=get_settings().full_hash_interval_seconds,
            id="compute_full_content_hash",
            replace_existing=True,
            max_instances=1,
        )
        scheduler.add_job(
            run_pii_scan_job,
            "interval",
            seconds=get_settings().pii_scan_interval_seconds,
            id="pii_scan",
            replace_existing=True,
            max_instances=1,
        )
        scheduler.add_job(
            verify_file_references,
            "interval",
            seconds=get_settings().verification_interval_seconds,
            id="verify_file_references",
            replace_existing=True,
            max_instances=1,
        )
        scheduler.add_job(
            cleanup_expired_import_sessions,
            "interval",
            seconds=get_settings().import_session_cleanup_interval_seconds,
            id="cleanup_expired_import_sessions",
            replace_existing=True,
            max_instances=1,
        )
        scheduler.add_job(
            release_embargoed_submissions,
            "cron",
            hour=get_settings().embargo_release_check_hour,
            minute=0,
            id="release_embargoed_submissions",
            replace_existing=True,
            max_instances=1,
        )
        scheduler.add_job(
            cleanup_old_refresh_tokens,
            "interval",
            seconds=get_settings().refresh_token_cleanup_interval_seconds,
            id="cleanup_old_refresh_tokens",
            replace_existing=True,
            max_instances=1,
        )
        # Runs in-repo pipelines on this machine, one at a time. A sync
        # function, so APScheduler runs it off the event loop.
        scheduler.add_job(
            run_local_queue,
            "interval",
            seconds=5,
            id="local_pipeline_runner",
            replace_existing=True,
            max_instances=1,
        )
        # P0h H-4: weblog-fallback log poller. Tails .nextflow.log on
        # the shared filesystem so cluster runs whose compute nodes have
        # no outbound HTTP still reach a terminal state.
        scheduler.add_job(
            poll_cluster_run_logs,
            "interval",
            seconds=get_settings().log_poller_interval_seconds,
            id="poll_cluster_run_logs",
            replace_existing=True,
            max_instances=1,
        )
        scheduler.add_job(
            vacuum_tombstoned_samples_job,
            "interval",
            seconds=get_settings().vacuum_job_interval_seconds,
            id="vacuum_tombstoned_samples",
            replace_existing=True,
            max_instances=1,
        )
        # B-CARE-4 (§9): push signed tombstone/vacuum events to federation
        # peers, collect signed receipts, flag SLA breaches.
        scheduler.add_job(
            propagate_federation_deletion_events_job,
            "interval",
            seconds=get_settings().federation_propagation_job_interval_seconds,
            id="propagate_federation_deletion_events",
            replace_existing=True,
            max_instances=1,
        )
        # P0f B-BYOP-6: quarterly Stage 1 revalidation of ACTIVE BYOP
        # pipelines (design doc §5.4 — upstream-rot detection).
        register_byop_revalidation(scheduler)
        scheduler.start()

    try:
        yield
    finally:
        # finally, not a bare trailing statement: an exception raised by
        # anything holding the lifespan open -- a later startup hook, a
        # server-level error, a cancelled serving task -- used to propagate
        # straight past the shutdown call and leave the scheduler running
        # with its jobs still firing against a half-torn-down process.
        if scheduler.running:
            scheduler.shutdown()
        stop_local_run()


app = FastAPI(
    title="JACKPOT API",
    description=(
        "JACKPOT pathogen genomics platform. APGAP-compatible. "
        "Standards: GenEpiO, NCBI BioSample, PHA4GE, MIxS, GA4GH DUO, "
        "LOINC, SNOMED CT, MMWR epiweek."
    ),
    version=__version__,
    lifespan=lifespan,
)

app.state.limiter = limiter

app.include_router(archive_requests.router)
app.include_router(auth.router)
app.include_router(billing.router)
app.include_router(byop.router)
app.include_router(dataharmonizer.router)
app.include_router(dataset_access.router)
app.include_router(datasets.router)
app.include_router(domain_whitelist.router)
app.include_router(federation.router)
app.include_router(files.router)
app.include_router(gisaid.router)
app.include_router(import_mappings.router)
app.include_router(imports.router)
app.include_router(ingest.router)
app.include_router(labs.router)
app.include_router(ncbi_submissions.router)
app.include_router(notifications.router)
app.include_router(organizations.router)
app.include_router(pipelines.router)
app.include_router(profiles.router)
app.include_router(projects.router)
app.include_router(sample_access.router)
app.include_router(samples.router)
app.include_router(saved_searches.router)
app.include_router(sequencing_labs.router)
app.include_router(settings_router.router)
app.include_router(submissions.router)
app.include_router(tokens.router)
app.include_router(users.router)
app.include_router(templates.router)
app.include_router(wastewater.router)

app.add_middleware(RequestIDMiddleware)
app.add_middleware(SlowAPIMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=get_settings().cors_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=[
        "Authorization",
        "Content-Type",
        "X-Requested-With",
        "Accept",
        "Origin",
        "X-Mock-User-Email",
        "X-Request-ID",
    ],
)


# Critical Rule 24: every error response goes through the JACKPOT envelope
# from backend/responses.py. A handful of routers still raise HTTPException
# directly (FastAPI's idiomatic error pattern); these handlers normalise
# the response shape so the frontend ApiClient can always extract a clean
# message from `error.message` instead of falling back to a raw JSON dump.
@app.exception_handler(HTTPException)
async def _http_exception_to_envelope(request: Request, exc: HTTPException) -> JSONResponse:
    detail = exc.detail
    if isinstance(detail, dict):
        # Structured detail (e.g. validator output: {"errors": [...], "warnings": [...]}).
        # Primary message = first error if available; full structure preserved in detail.
        errors = detail.get("errors") if isinstance(detail.get("errors"), list) else None
        message = errors[0] if errors else "Request failed."
        return error(
            code=f"HTTP_{exc.status_code}",
            message=message,
            detail=detail,
            status_code=exc.status_code,
        )
    return error(
        code=f"HTTP_{exc.status_code}",
        message=str(detail) if detail is not None else "Request failed.",
        status_code=exc.status_code,
    )


@app.exception_handler(RateLimitExceeded)
async def _rate_limit_to_envelope(request: Request, exc: RateLimitExceeded) -> JSONResponse:
    # Critical Rule 24: surface rate-limit rejections through the JACKPOT
    # envelope so the frontend ApiClient gets a uniform shape. slowapi's
    # default handler returns a bare {"error": "..."} dict and would skip
    # the envelope. We hand the JSONResponse to slowapi's _inject_headers
    # afterwards so clients still receive Retry-After + RateLimit-* hints
    # (slowapi sets request.state.view_rate_limit before raising).
    response = error(
        code="HTTP_429",
        message=f"Rate limit exceeded: {exc.detail}",
        status_code=429,
    )
    view_limit = getattr(request.state, "view_rate_limit", None)
    if view_limit is not None:
        request.app.state.limiter._inject_headers(response, view_limit)
    return response


@app.exception_handler(RequestValidationError)
async def _request_validation_to_envelope(
    request: Request, exc: RequestValidationError
) -> JSONResponse:
    # FastAPI's auto-422 for missing/invalid request fields. Surface the first
    # validation error as the primary message so the UI gets a readable string.
    # Pydantic v2 puts the originating exception object in ctx["error"] when a
    # custom field_validator raises ValueError. That object is not JSON
    # serializable, so passing errors() through verbatim turns a 422 into a 500
    # TypeError for every endpoint with a custom validator. Stringify ctx values
    # before they reach the envelope; built-in validators are unaffected.
    errs = [
        {**e, "ctx": {k: str(v) for k, v in e["ctx"].items()}}
        if isinstance(e.get("ctx"), dict)
        else e
        for e in exc.errors()
    ]
    if errs:
        first = errs[0]
        loc = ".".join(str(p) for p in first.get("loc", []) if p not in ("body",))
        message = f"{loc}: {first.get('msg', 'invalid')}" if loc else first.get("msg", "invalid")
    else:
        message = "Request validation failed."
    return error(
        code="HTTP_422",
        message=message,
        detail={"errors": errs},
        status_code=422,
    )


@app.get("/service-info")
def service_info() -> dict:
    """GA4GH service-info v1.0.0 (P0i).

    Served unauthenticated at the root, like /health, because the point of
    the endpoint is discovery by a peer that has no credentials yet. It is
    deliberately outside the /api/v1 prefix of Critical Rule 6 — the spec
    fixes the path relative to the service base, and a JACKPOT-specific
    path would advertise nothing a GA4GH client knows how to read.

    Publishing `host_organization_name` here is a deliberate divergence
    from tests/test_i3c_public_settings.py, which forbids that same value
    on the unauthenticated /api/v1/settings/public response under "no
    operator identity". GA4GH requires `organization.name`, and being
    identifiable to an unauthenticated peer is the entire function of this
    endpoint. The I-3c rule is about a settings dump, not about identity.

    `type.artifact` names JACKPOT, not a GA4GH standard API — rationale
    and the assertion that holds it live in tests/test_service_info.py.

    This is the only home for the neutral defaults of the GA4GH-required
    fields; Settings holds them blank. Why, and what breaks without them,
    is pinned by test_service_info_stays_conformant_when_env_vars_are_blank.
    """
    settings = get_settings()
    body = {
        "id": settings.service_id or "org.example.jackpot",
        "name": "JACKPOT",
        "type": {"group": "io.jackpot", "artifact": "jackpot", "version": "1"},
        "organization": {
            "name": settings.host_organization_name or "Example Organization",
            "url": settings.host_organization_url or "https://example.org",
        },
        "version": __version__,
        "description": (
            "JACKPOT pathogen genomics platform for genomic epidemiology, "
            "bioinformatics, and public health research."
        ),
        "environment": settings.env,
    }
    if settings.service_contact_url:
        body["contactUrl"] = settings.service_contact_url
    return body


@app.get("/health")
def health() -> JSONResponse:
    """Liveness plus the two versions that identify what is running.

    `app_version` and `schema_version` are separate fields because they move
    for different reasons: the first when the service changes, the second when
    the data model does. They were one `version` field through v5.0.0, which
    made "which schema does that deployment speak?" unanswerable without
    reading its source tree -- the number it reported was the app's.

    Replacing `version` is a breaking change to a public surface; the commit
    carries the `BREAKING CHANGE:` footer the release step greps for. The old
    field is gone rather than kept as an alias: per CLAUDE.md, JACKPOT is
    pre-production by deliberate decision and compatibility shims are refused
    rather than written.

    `schema_version()` reads the schema package and is deliberately not
    wrapped: a missing or versionless schema is a broken image, and a liveness
    probe that 500s is the correct signal for one. Only the database degrades
    to a 503-with-body here.
    """
    try:
        execute_query("SELECT 1")
        db_status = "connected"
    except Exception:
        db_status = "unavailable"
    status_code = 503 if db_status == "unavailable" else 200
    body_status = "unavailable" if db_status == "unavailable" else "ok"
    return JSONResponse(
        status_code=status_code,
        content={
            "status": body_status,
            "app_version": __version__,
            "schema_version": schema_version(),
            "project": "JACKPOT",
            "database": db_status,
        },
    )
