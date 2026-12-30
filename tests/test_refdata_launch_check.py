"""Launch is refused, before a run is queued, when a required database is missing."""

import shlex
import urllib.request

import httpx
import jackpot_refdata
import pytest
from jackpot_refdata import Database, Download
from test_pipelines_router_api import (
    SEED_PROJECT_ID,
    _cleanup_catalog_by_id,
    _cleanup_run,
    _cleanup_samples,
    _insert_catalog,
    _insert_sample,
    _switch_user,
    _unique,
)

from backend.config import get_settings
from backend.database import execute_query


@pytest.fixture
def refdata_dir(tmp_path, monkeypatch):
    path = tmp_path / "ref data"  # the space must survive into the printed command
    path.mkdir()
    monkeypatch.setenv("JACKPOT_REFERENCE_DATA_DIR", str(path))
    monkeypatch.setenv("JACKPOT_WORK_DIR", str(tmp_path / "work"))
    monkeypatch.setitem(
        jackpot_refdata.CATALOG,
        "tiny",
        Database("Tiny", "v1", 1, (Download("https://refs.example.org/tiny.fa", "sha256:0"),)),
    )
    _switch_user("admin@example.org", monkeypatch)
    yield path
    get_settings.cache_clear()


@pytest.fixture
def no_network(monkeypatch):
    """Every way the backend could fetch over HTTP raises. The test client is in-process."""

    def refuse(*args, **kwargs):
        raise AssertionError("a launch must not download anything")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", refuse)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", refuse)
    monkeypatch.setattr(urllib.request.OpenerDirector, "open", refuse)


@pytest.fixture
def launch(client):
    prefix = _unique("RDATA")
    sample = _insert_sample(f"{prefix}-A")
    name = _unique("jp-refdata")
    cat_id = _insert_catalog(
        pipeline_name=name, compatibility_rules={"required_databases": ["tiny"]}
    )

    async def post():
        return await client.post(
            "/api/v1/pipelines/launch",
            json={
                "pipeline_id": cat_id,
                "sample_ids": [sample["sample_id"]],
                "project_id": SEED_PROJECT_ID,
            },
        )

    post.runs = lambda: execute_query(
        "SELECT run_id FROM pipeline_runs WHERE pipeline_name = :n", {"n": name}
    )
    yield post
    for run in post.runs():
        _cleanup_run(run["run_id"])
    _cleanup_samples(prefix)
    _cleanup_catalog_by_id(cat_id)


@pytest.mark.asyncio
async def test_launch_with_a_missing_database_is_refused_with_the_fetch_command(
    launch, refdata_dir, no_network
):
    resp = await launch()

    assert resp.status_code == 400, resp.text
    err = resp.json()["error"]
    command = f"jackpot refdata --dir {shlex.quote(str(refdata_dir.resolve()))} fetch tiny"
    assert err["code"] == "REFERENCE_DATA_MISSING"
    assert command in err["message"]
    assert err["detail"] == {"missing": ["tiny"], "command": command}
    assert launch.runs() == []
    assert list(refdata_dir.iterdir()) == []


@pytest.mark.asyncio
async def test_launch_with_the_database_installed_is_queued(launch, refdata_dir, no_network):
    (refdata_dir / "tiny").mkdir()
    (refdata_dir / "tiny" / "tiny.fa").write_text(">a\nA\n")

    resp = await launch()

    assert resp.status_code == 201, resp.text
    assert len(launch.runs()) == 1
