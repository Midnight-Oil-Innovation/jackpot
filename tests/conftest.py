import os
import subprocess
from pathlib import Path

import container_images
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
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


@pytest.fixture(scope="session")
def test_db_url(postgres_container):
    return postgres_container.get_connection_url()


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
# .pre-commit-config.yaml runs this suite from one. Those variables then reach
# every subprocess.run(["git", ...]) in tests/test_pre_push_hook.py,
# tests/test_check_backlog.py and tests/test_check_docs.py -- 32 invocations
# that stop addressing their own tmp_path fixture repos and start addressing
# the real one. Measured on this branch: 146 passed by hand, 14 failed with
# GIT_DIR/GIT_INDEX_FILE/GIT_PREFIX set the way a hook sets them. Worse than
# the failures, `git add` inside a fixture writes into the real staged index,
# so fixture files (f.txt, docs/tracked.md) show up in `git diff --cached` for
# a commit nobody added them to.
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


@pytest.fixture(autouse=True)
def _no_inherited_git_env(monkeypatch):
    for var in _LEAKED_GIT_ENV:
        monkeypatch.delenv(var, raising=False)
    assert "GIT_DIR" not in os.environ


@pytest.fixture
def git_scrub_internals():
    """Hand the scrub's own pieces to tests/test_git_env_scrub.py.

    That canary has to poison the environment and then run the scrub against
    it, so it needs the name list and the fixture function -- but importing
    them is a trap: `tests.conftest` resolves to cli/tests/conftest.py, and a
    sys.modules lookup found nothing during full-suite collection. A fixture is
    the seam pytest already provides for handing conftest internals to a test.
    """
    return {"leaked": _LEAKED_GIT_ENV, "scrub": _no_inherited_git_env}
