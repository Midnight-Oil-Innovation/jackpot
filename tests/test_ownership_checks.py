"""Ticket #460 — launch and result post refuse samples that are not theirs.

Every refusal here is made by a caller who holds access to one side and not
the other: a launcher who may read a sample but holds nothing on its project,
and a run token that may write results for its own run but whose run does not
include the sample. A caller with access to neither is stopped by the older
guards and would prove nothing about these checks.
"""

from __future__ import annotations

import pytest
from authz_helpers import sync_grants_from_legacy_roles
from test_pipelines_router_api import (
    SEED_PROJECT_ID,
    _add_lab_membership,
    _cleanup_catalog_by_id,
    _cleanup_run,
    _cleanup_samples,
    _cleanup_users,
    _ensure_other_lab,
    _insert_catalog,
    _insert_sample,
    _make_user,
    _other_project_id,
    _switch_user,
    _unique,
)

from backend.authz.principal import project_resource_scope, sample_resource_scope
from backend.database import execute_query, execute_write


@pytest.fixture
def launcher_with_outside_sample(monkeypatch):
    """A seed-lab member holding a per-sample grant on another lab's sample.

    They may launch in the seed project and may read ``outside``, but hold
    nothing on the project ``outside`` belongs to.
    """
    prefix = _unique("OWN")
    email = f"{_unique('launcher')}@test.com"
    user_id = _make_user(email)
    _add_lab_membership(user_id, 1, "Lab Collaborator")

    other_lab = _ensure_other_lab()
    inside = _insert_sample(f"{prefix}-IN")
    outside = _insert_sample(
        f"{prefix}-OUT", lab_id=other_lab, project_id=_other_project_id(other_lab)
    )
    execute_write(
        "INSERT INTO sample_access_requests (sample_id, requester_id, owner_id, status) "
        "VALUES (:s, :u, 1, 'APPROVED')",
        {"s": outside["id"], "u": user_id},
    )
    sync_grants_from_legacy_roles()
    _switch_user(email, monkeypatch)

    cat_id = _insert_catalog(pipeline_name=_unique("jp-own"))
    yield {"inside": inside, "outside": outside, "pipeline_id": cat_id, "user_id": user_id}

    for row in execute_query(
        "SELECT run_id FROM pipeline_runs WHERE pipeline_catalog_id = :c", {"c": cat_id}
    ):
        _cleanup_run(row["run_id"])
    _cleanup_catalog_by_id(cat_id)
    execute_write("DELETE FROM sample_access_requests WHERE sample_id = :s", {"s": outside["id"]})
    execute_write(
        "DELETE FROM authz_capability_grants WHERE principal_id = :u", {"u": str(user_id)}
    )
    _cleanup_samples(prefix)
    _cleanup_users([email])


def _runs(pipeline_id: int) -> list[dict]:
    return execute_query(
        "SELECT run_id FROM pipeline_runs WHERE pipeline_catalog_id = :c", {"c": pipeline_id}
    )


@pytest.mark.asyncio
async def test_launch_refuses_a_readable_sample_from_outside_the_project(
    client, launcher_with_outside_sample
):
    ctx = launcher_with_outside_sample
    # The premise: the caller can read the sample they are about to be refused.
    read = await client.get(f"/api/v1/samples/{ctx['outside']['id']}")
    assert read.status_code == 200, read.text

    resp = await client.post(
        "/api/v1/pipelines/launch",
        json={
            "pipeline_id": ctx["pipeline_id"],
            "sample_ids": [ctx["inside"]["sample_id"], ctx["outside"]["sample_id"]],
            "project_id": SEED_PROJECT_ID,
        },
    )

    assert resp.status_code == 422, resp.text
    error = resp.json()["error"]
    assert error["code"] == "SAMPLES_NOT_IN_PROJECT"
    assert error["detail"]["sample_ids"] == [ctx["outside"]["sample_id"]]
    assert _runs(ctx["pipeline_id"]) == []


@pytest.mark.asyncio
async def test_launch_accepts_the_in_project_sample(client, launcher_with_outside_sample):
    """Canary: the same caller and pipeline succeed without the outside sample."""
    ctx = launcher_with_outside_sample
    resp = await client.post(
        "/api/v1/pipelines/launch",
        json={
            "pipeline_id": ctx["pipeline_id"],
            "sample_ids": [ctx["inside"]["sample_id"]],
            "project_id": SEED_PROJECT_ID,
        },
    )
    assert resp.status_code == 201, resp.text


@pytest.mark.asyncio
async def test_resume_refuses_a_run_holding_a_sample_from_outside_the_project(
    client, launcher_with_outside_sample
):
    """Resume launches the stored samples again, including any stored before
    launch checked them."""
    ctx = launcher_with_outside_sample
    run_id = _unique("own-run")
    execute_write(
        "INSERT INTO pipeline_runs (lab_id, project_id, launched_by_id, pipeline_name, "
        "sample_ids, status, launcher_type, run_id, pipeline_token, pipeline_catalog_id) "
        "VALUES (1, :p, :u, 'own', :s, 'FAILED', 'native', :r, 'tok', :c)",
        {
            "p": SEED_PROJECT_ID,
            "u": ctx["user_id"],
            "s": [ctx["inside"]["id"], ctx["outside"]["id"]],
            "r": run_id,
            "c": ctx["pipeline_id"],
        },
    )

    resp = await client.post(f"/api/v1/pipelines/{run_id}/resume", json={})

    assert resp.status_code == 422, resp.text
    assert resp.json()["error"]["code"] == "SAMPLES_NOT_IN_PROJECT"
    assert [r["run_id"] for r in _runs(ctx["pipeline_id"])] == [run_id]


@pytest.fixture
def runner_who_cannot_read(monkeypatch):
    """A user who may run pipelines in the seed project and read nothing in it.

    The launch side of the same pair: launch asks for ``sample:read_detail`` on
    every input, so this caller could never have started the run they resume.
    """
    prefix = _unique("RSM")
    email = f"{_unique('runner')}@test.com"
    user_id = _make_user(email)
    execute_write(
        "INSERT INTO authz_capability_grants (principal_id, capability, scope_ref, source) "
        "VALUES (:p, 'pipeline:run', :s, 'direct')",
        {"p": str(user_id), "s": project_resource_scope(SEED_PROJECT_ID)},
    )
    sample = _insert_sample(f"{prefix}-IN")
    cat_id = _insert_catalog(pipeline_name=_unique("jp-rsm"))
    run_id = _unique("rsm-run")
    execute_write(
        "INSERT INTO pipeline_runs (lab_id, project_id, launched_by_id, pipeline_name, "
        "sample_ids, status, launcher_type, run_id, pipeline_token, pipeline_catalog_id) "
        "VALUES (1, :p, 1, 'rsm', :s, 'FAILED', 'native', :r, 'tok', :c)",
        {"p": SEED_PROJECT_ID, "s": [sample["id"]], "r": run_id, "c": cat_id},
    )
    _switch_user(email, monkeypatch)
    yield {"sample": sample, "pipeline_id": cat_id, "run_id": run_id, "user_id": user_id}

    for row in _runs(cat_id):
        _cleanup_run(row["run_id"])
    _cleanup_catalog_by_id(cat_id)
    execute_write(
        "DELETE FROM authz_capability_grants WHERE principal_id = :u", {"u": str(user_id)}
    )
    _cleanup_samples(prefix)
    _cleanup_users([email])


@pytest.mark.asyncio
async def test_resume_refuses_a_run_over_a_sample_the_caller_cannot_read(
    client, runner_who_cannot_read
):
    ctx = runner_who_cannot_read
    # The premise: launch refuses this caller the same sample, for the same reason.
    launch = await client.post(
        "/api/v1/pipelines/launch",
        json={
            "pipeline_id": ctx["pipeline_id"],
            "sample_ids": [ctx["sample"]["sample_id"]],
            "project_id": SEED_PROJECT_ID,
        },
    )
    assert launch.status_code == 403, launch.text

    resp = await client.post(f"/api/v1/pipelines/{ctx['run_id']}/resume", json={})

    assert resp.status_code == 403, resp.text
    assert resp.json()["error"] == launch.json()["error"]
    assert [r["run_id"] for r in _runs(ctx["pipeline_id"])] == [ctx["run_id"]]


@pytest.mark.asyncio
async def test_resume_goes_ahead_once_the_caller_can_read_the_sample(
    client, runner_who_cannot_read
):
    """Canary: the read grant is the only thing the refusal above was about."""
    ctx = runner_who_cannot_read
    execute_write(
        "INSERT INTO authz_capability_grants (principal_id, capability, scope_ref, source) "
        "VALUES (:p, 'sample:read_detail', :s, 'direct')",
        {"p": str(ctx["user_id"]), "s": sample_resource_scope(ctx["sample"]["id"])},
    )
    resp = await client.post(f"/api/v1/pipelines/{ctx['run_id']}/resume", json={})
    assert resp.status_code == 201, resp.text


@pytest.fixture
def two_runs():
    """Two runs in one project, each over its own sample.

    Each token may write results for its own run; neither run includes the
    other's sample.
    """
    prefix = _unique("OWNR")
    runs = []
    for label in ("a", "b"):
        sample = _insert_sample(f"{prefix}-{label}")
        run_id = _unique("own-run")
        execute_write(
            "INSERT INTO pipeline_runs (lab_id, project_id, launched_by_id, pipeline_name, "
            "sample_ids, status, run_id, pipeline_token, result_uri) "
            "VALUES (1, :p, 1, 'own', :s, 'RUNNING', :r, :t, 'gs://jackpot-results/own/')",
            {"p": SEED_PROJECT_ID, "s": [sample["id"]], "r": run_id, "t": f"tok-{run_id}"},
        )
        runs.append({"run_id": run_id, "token": f"tok-{run_id}", "sample": sample})
    yield runs

    for run in runs:
        execute_write("DELETE FROM pangolin_results WHERE run_id = :r", {"r": run["run_id"]})
        _cleanup_run(run["run_id"])
    _cleanup_samples(prefix)


async def _post_lineage(client, run: dict, sample_id: str):
    return await client.post(
        f"/api/v1/pipelines/{run['run_id']}/results/pangolin_results",
        json={"sample_id": sample_id, "lineage": "BA.2.86", "pangolin_version": "4.3.1"},
        headers={"X-Pipeline-Token": run["token"]},
    )


def _written_for(sample_id: str) -> list[dict]:
    return execute_query(
        "SELECT run_id FROM pangolin_results WHERE sample_id = :s "
        "UNION ALL SELECT run_id FROM pipeline_results WHERE sample_id = :s",
        {"s": sample_id},
    )


@pytest.mark.asyncio
async def test_result_post_refuses_a_sample_from_another_run(client, two_runs):
    run_a, run_b = two_runs
    other = run_b["sample"]["sample_id"]

    resp = await _post_lineage(client, run_a, other)

    assert resp.status_code == 422, resp.text
    assert resp.json()["error"]["code"] == "SAMPLE_NOT_IN_RUN"
    assert _written_for(other) == []
    # Canary: the sample is postable, by the run that holds it.
    accepted = await _post_lineage(client, run_b, other)
    assert accepted.status_code == 201, accepted.text


@pytest.mark.asyncio
async def test_completion_manifest_cannot_write_to_a_sample_from_another_run(
    client, two_runs, monkeypatch
):
    """The weblog path loads results without the result-post route."""
    run_a, run_b = two_runs
    mine = run_a["sample"]["sample_id"]
    other = run_b["sample"]["sample_id"]
    manifest = {
        "metadata": {"samples": {sid: {"pango_lineage": "BA.2.86"} for sid in (mine, other)}}
    }
    monkeypatch.setattr("backend.pipeline_results_loader._read_manifest", lambda _uri: manifest)

    resp = await client.post(
        "/api/v1/pipelines/events",
        json={
            "event": "workflow.complete",
            "runId": run_a["run_id"],
            "workflow": {"success": True},
        },
        headers={"X-Pipeline-Token": run_a["token"]},
    )

    assert resp.status_code == 200, resp.text
    lineages = {
        r["sample_id"]: r["pango_lineage"]
        for r in execute_query(
            "SELECT sample_id, pango_lineage FROM samples WHERE sample_id = ANY(:ids)",
            {"ids": [mine, other]},
        )
    }
    # ``mine`` is the canary: the manifest was read and applied.
    assert lineages == {mine: "BA.2.86", other: None}
    assert _written_for(other) == []
