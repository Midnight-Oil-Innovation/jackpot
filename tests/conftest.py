import os
import re
import subprocess
from pathlib import Path
from types import SimpleNamespace

import container_images
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine, text
from testcontainers.postgres import PostgresContainer

from backend.config import get_settings
from backend.credentials import _reset_backend, _set_backend
from backend.credentials.test_helpers import InMemoryBackend
from backend.database import reset_engine
from backend.main import app

# Backend directory holds alembic.ini and db/migrations/. Resolved from
# this file's path so the suite runs from any cwd in the workspace.
_BACKEND_DIR = Path(__file__).resolve().parent.parent / "backend"


@pytest.fixture(scope="session")
def postgres_container():
    with PostgresContainer(container_images.POSTGRES) as pg:
        yield pg


def _resolve_test_db_url(request) -> str:
    """The database the suite runs against.

    `TEST_DATABASE_URL` wins when set, and the point of it is what does NOT
    happen: `postgres_container` is reached for through `request`, so on the
    env-var path the container fixture is never resolved and Docker is never
    touched. CI already runs a `services: postgres` and sets `DATABASE_URL`
    for it, so without this the job starts a second Postgres nothing reads.

    An empty value counts as unset: `TEST_DATABASE_URL=` in a matrix entry
    means "not here", and falling back to the container is the safe reading.

    Declaring `postgres_container` as a parameter instead would resolve it
    before this body runs and make the branch dead code -- pinned by
    tests/test_test_database_url.py, which is also where the contract is
    written down.
    """
    if url := os.environ.get("TEST_DATABASE_URL"):
        return url
    return request.getfixturevalue("postgres_container").get_connection_url()


# Every database name below is interpolated into CREATE/DROP DATABASE, which
# takes no bind parameter for an identifier.
_IDENTIFIER = re.compile(r"[A-Za-z0-9_]+")


def _split_db_url(url: str) -> tuple[str, str]:
    """(server URL, database name), refusing a name that cannot be quoted.

    The check lives here rather than at one call site because every caller
    puts the name straight into DDL. A trailing slash (empty name, where
    `_gw0` would then be a perfectly valid identifier for a database the
    operator never asked for), a query string, and a URL with no path at all
    each reach a DDL string otherwise.
    """
    head, sep, name = url.rpartition("/")
    if not sep or not _IDENTIFIER.fullmatch(name):
        raise ValueError(f"{url!r} does not end in a plain database identifier")
    return head, name


def _worker_db_url(resolved: str, worker_id: str, env_url: str | None) -> str | None:
    """A database of this worker's own, or None to use `resolved` as handed over.

    Under `-n auto` every xdist worker is its own pytest session, so the
    session-scoped `initialize_test_db` below runs once PER WORKER. On the
    container path that is fine -- each worker started its own server. On the
    env-var path there is one database, so N workers migrate it and then share
    its rows, and the symptom is tests seeing each other's data rather than
    anything that fails.

    None in the two cases where there is nothing to separate: no xdist
    (`worker_id == "master"`), and the container path, where the resolved URL
    names a server this function has no business creating databases on.

    The suffix survives truncation, not the prefix: Postgres cuts identifiers
    at 63 bytes silently, and two workers whose names collide after the cut
    would share a database again.

    The name is deliberately deterministic rather than carrying a per-run
    token, which costs one thing and buys another. The cost: two suites run at
    the same moment against the SAME `TEST_DATABASE_URL` would both claim
    `<db>_gw0`. The buy: a run killed mid-session leaves a database whose name
    the next run can predict, which is what the drop-before-create in
    `_recreate_database` cleans up. Nothing would ever collect orphans named
    after a token nobody recorded. jackpot_batch gives each session its own
    `<db>`, so the collision needs one operator starting two suites on one
    URL by hand.
    """
    if worker_id == "master" or not env_url:
        return None
    head, base = _split_db_url(resolved)
    if not _IDENTIFIER.fullmatch(worker_id):
        raise ValueError(f"worker id {worker_id!r} is not a plain database identifier")
    # 63 bytes, less the "_" and the worker suffix. A base already inside the
    # limit slices unchanged, so this needs no length check of its own.
    return f"{head}/{base[: 62 - len(worker_id)]}_{worker_id}"


def _recreate_database(url: str) -> None:
    """Drop and create the database `url` names, connecting to `postgres`.

    Dropped first because a worker database can survive a killed run, and a
    leftover one carries that run's rows into this one. FORCE needs Postgres
    13; both the CI service and the harness run 16.
    """
    head, name = _split_db_url(url)
    engine = create_engine(f"{head}/postgres", isolation_level="AUTOCOMMIT")
    try:
        with engine.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
            conn.execute(text(f'CREATE DATABASE "{name}"'))
    finally:
        engine.dispose()


def _drop_database(url: str) -> None:
    head, name = _split_db_url(url)
    engine = create_engine(f"{head}/postgres", isolation_level="AUTOCOMMIT")
    try:
        with engine.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
    finally:
        engine.dispose()


@pytest.fixture(scope="session")
def test_db_url(request, worker_id):
    resolved = _resolve_test_db_url(request)
    worker_url = _worker_db_url(resolved, worker_id, os.environ.get("TEST_DATABASE_URL"))
    if worker_url is None:
        yield resolved
        return
    _recreate_database(worker_url)
    try:
        yield worker_url
    finally:
        _drop_database(worker_url)


@pytest.fixture
def test_db_url_internals():
    """Hand the resolver and the fixture itself to their guard.

    Same seam as `git_env_scrub` below, for the same reason: importing
    `tests.conftest` resolves to cli/tests/conftest.py, and a fixture is the
    way pytest already offers to pass conftest internals to a test. The
    fixture object comes too because the guard is about its signature.
    """
    return SimpleNamespace(
        resolve=_resolve_test_db_url,
        fixture=test_db_url,
        worker_url=_worker_db_url,
        recreate=_recreate_database,
        drop=_drop_database,
    )


@pytest.fixture(scope="session", autouse=True)
def initialize_test_db(test_db_url):
    env = os.environ.copy()
    env["DATABASE_URL"] = test_db_url
    result = subprocess.run(
        ["uv", "run", "alembic", "upgrade", "head"],
        env=env,
        cwd=_BACKEND_DIR,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise RuntimeError("Alembic upgrade failed: " + result.stdout + result.stderr)

    yield


@pytest.fixture(autouse=True)
def override_settings(test_db_url, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", test_db_url)
    monkeypatch.setenv("ENV", "local")
    monkeypatch.setenv("MOCK_USER_EMAIL", "admin@example.org")
    monkeypatch.setenv("STORAGE_ENDPOINT", "http://localhost:9000")
    monkeypatch.setenv("STORAGE_ACCESS_KEY", "minioadmin")
    # Legacy env name resolves through EnvVarBackend's legacy_env_names
    # fallback to the canonical credential key 's3_storage_secret_key'.
    monkeypatch.setenv("STORAGE_SECRET_KEY", "minioadmin")
    # JWT signing key is now always required. Tests use a fixed value via
    # the canonical JACKPOT_CRED_* env so EnvVarBackend resolves it under
    # the default test config.
    monkeypatch.setenv("JACKPOT_CRED_JWT_SIGNING_KEY", "test-jwt-signing-key")
    # OAuth client secret: pre-C-1 tests relied on Settings.google_oauth_client_secret
    # defaulting to an empty string so that hitting /auth/google/login during
    # rate-limit tests would proceed to a 4xx response from Google. With the
    # credential layer, an empty value is treated as not set and raises;
    # provide a non-empty placeholder so Google still rejects the bogus code
    # but the credential read itself succeeds.
    monkeypatch.setenv("JACKPOT_CRED_GOOGLE_OAUTH_CLIENT_SECRET", "test-oauth-secret")
    monkeypatch.setenv("RATE_LIMIT_ENABLED", "false")
    # R-1 #4: legacy GCP-Batch renderer requires gcp_project_id (Rule 55:
    # operator-specific values must come from env / DB / operator config,
    # not source code). Tests provide a fixture-shaped value so the legacy
    # path tests still exercise it.
    monkeypatch.setenv("GCP_PROJECT_ID", "jackpot-test")
    # P0h H-6: disable the pre-launch Slurm reachability probe by
    # default so the existing SLURM-profile launch suite isn't tied
    # to having ``sinfo`` on the test runner. New H-6 tests opt back
    # in explicitly via monkeypatch.setenv(
    # "SLURM_REACHABILITY_CHECK_ENABLED", "true").
    monkeypatch.setenv("SLURM_REACHABILITY_CHECK_ENABLED", "false")
    get_settings.cache_clear()
    _reset_backend()
    reset_engine()  # ← force engine rebuild with test URL
    # The slowapi limiter was constructed at import time with the original
    # rate_limit_enabled value. Re-evaluate it now so test runs aren't
    # tripping the live 5/minute auth gate after a few login attempts.
    from backend.rate_limit import limiter

    limiter.enabled = get_settings().rate_limit_enabled
    yield
    get_settings.cache_clear()
    _reset_backend()
    reset_engine()


@pytest.fixture
def fake_credentials():
    """In-memory credential backend for tests.

    Populate with `fake_credentials.set('key', 'value')`. The fixture
    swaps the active credential backend and restores it afterwards.
    """
    backend = InMemoryBackend()
    _set_backend(backend)
    yield backend
    _reset_backend()


@pytest_asyncio.fixture
async def client():
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as c:
        yield c


@pytest.fixture
def valid_human_sample():
    return {
        "sample_id": "EXAMPLE-TEST-001",
        "organism_name": "Severe acute respiratory syndrome coronavirus 2",
        "source_type": "Human",
        "date_collected": "2026-01-15",
        "date_sequenced": "2026-01-17",
        "collection_location_country": "United States",
        "collection_location_state": "California",
        "sequencing_platform": "Illumina",
        "sequencing_lab": "Example Lab",
        "type_of_experiment": "WGS",
        "library_preparation_method": "ARTIC",
        "nucleic_acid_extraction_method": ["QIAamp DSP Viral RNA"],
        "sequencing_protocol": "https://www.protocols.io/view/artic-v4-1",
        "collection_facility": "Example Hospital",
        "purpose_for_collection": ["clinical"],
        "sharing_level": "PRIVATE",
        "sector": "clinical",
        "scrub_status": "PENDING",
        "pii_scan_status": "PENDING",
        "ingest_method": "gui",
        "fastq_r1_uri": "gs://jackpot-sequences/example/EXAMPLE-TEST-001/R1.fastq.gz",
        "external_case_id": "CASE-2026-001",
        "biospecimen_type": "nasopharyngeal_swab",
        "reason_for_collection": ["clinical"],
        "host_disease": ["covid-19"],
        "project_id": "1",
        "lab_id": "1",
    }


# ---------------------------------------------------------------------------
# git's hook environment must not reach the tests that shell out to git.
#
# `git commit` exports GIT_DIR, GIT_INDEX_FILE and friends to its hooks, and
# .pre-commit-config.yaml runs this suite from one. Those variables override
# the `cwd=` of every subprocess.run(["git", ...]) in test_pre_push_hook.py,
# test_check_backlog.py and test_check_docs.py, so those tests address the
# real repository instead of their own tmp_path one -- visibly as failures,
# silently as `git add` writing into the real staged index.
#
# Autouse and unconditional: the suite must behave the same run by hand as run
# from a hook, and a test that needs a GIT_* variable can set it itself.
#
# GIT_AUTHOR_* / GIT_COMMITTER_* are deliberately not scrubbed -- they carry
# identity, not repository location, and fixtures set user.email themselves.
_LEAKED_GIT_ENV = (
    "GIT_DIR",
    "GIT_INDEX_FILE",
    "GIT_WORK_TREE",
    "GIT_PREFIX",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_COMMON_DIR",
    "GIT_INDEX_VERSION",
    "GIT_QUARANTINE_PATH",
)


def _scrub_git_env(monkeypatch) -> None:
    for var in _LEAKED_GIT_ENV:
        monkeypatch.delenv(var, raising=False)


@pytest.fixture(autouse=True)
def _no_inherited_git_env(monkeypatch):
    _scrub_git_env(monkeypatch)
    assert "GIT_DIR" not in os.environ


@pytest.fixture
def git_env_scrub():
    """Hand the scrub itself to the canary in tests/test_git_env_scrub.py.

    The canary poisons the environment and runs the scrub against it, so it
    needs this function -- but importing it is a trap: `tests.conftest`
    resolves to cli/tests/conftest.py, and a sys.modules lookup found nothing
    during full-suite collection. A fixture is the seam pytest already
    provides for handing conftest internals to a test.
    """
    return _scrub_git_env
