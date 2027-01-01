"""Screening of the isolate pipeline's contigs is switchable at launch, and on by default.

Seam: the HTTP API with the stub ``nextflow`` of ``test_local_pipeline_runner``, which
like the real pipeline writes no commec result when ``screening`` is false.

What matters is the failure this guards against: a run launched with screening off
that later reads as screened and clear. A skipped run is stored as an INCOMPLETE
screen that says why, never as NO_FLAGS and never as a missing row (which is what a
pipeline that never screened looks like), and the launch that switched it off is in
the audit log, with who did it.
"""

# ruff: noqa: F811 — the fixtures imported below are used as arguments
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from test_commec_screening import FULL, screened, write
from test_isolate_pipeline import _isolate, install_commec, installed_reference_data  # noqa: F401
from test_local_pipeline_runner import (  # noqa: F401
    _clean_local_runs,
    _drive,
    _launch,
    _run,
    _upload,
    local_dirs,
    stub_nextflow,
)
from test_run_results import _results

from backend.database import execute_query

ACTION = "SCREENING_DISABLED_AT_LAUNCH"


def _audit(run_id: str) -> list[dict]:
    rows = execute_query(
        "SELECT actor_id, before_state, after_state, metadata FROM audit_log "
        "WHERE resource_type = 'pipeline_run' AND resource_id = :r AND action = :a",
        {"r": run_id, "a": ACTION},
    )
    return [
        {
            key: json.loads(row[key]) if isinstance(row[key], str) else row[key]
            for key in ("before_state", "after_state", "metadata")
        }
        | {"actor_id": row["actor_id"]}
        for row in rows
    ]


async def _unscreened(client, metadata, **parameters) -> tuple[str, str]:
    """A completed isolate run launched with ``parameters``: ``(run_id, sample_id)``."""
    sample_id = await _upload(client, metadata)
    run_id = await _launch(client, sample_id, pipeline_id=_isolate(), **parameters)
    run = await _drive(client, run_id)
    assert run["status"] == "COMPLETED", run["log_tail"]
    return run_id, sample_id


async def test_screening_is_on_when_the_launch_says_nothing_about_it(
    client, valid_human_sample, stub_nextflow, tmp_path
):
    run, row = await screened(client, valid_human_sample, write(tmp_path, FULL))

    assert (row["outcome"], row["complete"]) == ("FLAGGED", True)
    assert _audit(run["run_id"]) == []


async def test_a_run_launched_with_screening_off_still_produces_everything_else(
    client, valid_human_sample, stub_nextflow
):
    run_id, sample_id = await _unscreened(client, valid_human_sample, screening=False)

    typed = (await _results(client, run_id))["typed"]

    assert [r["sample_id"] for r in typed["assembly_qc"]] == [sample_id]
    assert [r["sample_id"] for r in typed["typing_results"]] == [sample_id]
    assert typed["taxonomic_profile"] and typed["amr_results"]


async def test_the_pipeline_is_told_screening_is_off(client, valid_human_sample, stub_nextflow):
    run_id, _ = await _unscreened(client, valid_human_sample, screening=False)

    run = await _run(client, run_id)

    received = json.loads((Path(run["result_uri"]) / "received.json").read_text())
    assert received["params"]["screening"] is False


async def test_a_run_launched_with_screening_off_never_reads_as_cleared(
    client, valid_human_sample, stub_nextflow
):
    run_id, sample_id = await _unscreened(client, valid_human_sample, screening=False)

    [row] = (await _results(client, run_id))["typed"]["screening_results"]

    assert row["sample_id"] == sample_id
    assert (row["outcome"], row["complete"]) == ("INCOMPLETE", False)
    assert "switched off at launch" in row["reason"]
    assert (row["windows_screened"], row["flags"], row["stages"]) == (0, [], {})


async def test_switching_screening_off_is_audited_with_who_and_the_before_and_after(
    client, valid_human_sample, stub_nextflow
):
    run_id, _ = await _unscreened(client, valid_human_sample, screening=False)

    [entry] = _audit(run_id)

    launcher = execute_query(
        "SELECT launched_by_id FROM pipeline_runs WHERE run_id = :r", {"r": run_id}
    )[0]["launched_by_id"]
    assert entry["actor_id"] == launcher
    assert entry["before_state"] == {"screening": True}
    assert entry["after_state"] == {"screening": False}
    assert entry["metadata"]["project_id"] == 1


async def test_saying_screening_is_on_is_not_a_change_and_is_not_audited(
    client, valid_human_sample, stub_nextflow
):
    run_id, _ = await _unscreened(client, valid_human_sample, screening=True)

    assert _audit(run_id) == []
    [row] = (await _results(client, run_id))["typed"]["screening_results"]
    assert "switched off" not in (row["reason"] or "")


@pytest.mark.parametrize("value", ["false", 0, "no", None])
async def test_anything_but_a_boolean_is_refused_rather_than_guessed_at(
    client, valid_human_sample, stub_nextflow, value
):
    sample = await _upload(client, valid_human_sample)

    response = await client.post(
        "/api/v1/pipelines/launch",
        json={
            "pipeline_id": _isolate(),
            "sample_ids": [sample],
            "project_id": 1,
            "parameters": {"screening": value},
        },
    )

    assert response.status_code == 422, response.text


async def test_without_the_commec_database_only_a_screened_launch_is_refused(
    client, valid_human_sample, stub_nextflow, installed_reference_data
):
    shutil.rmtree(installed_reference_data / "commec")
    sample = await _upload(client, valid_human_sample)
    launch = {"pipeline_id": _isolate(), "sample_ids": [sample], "project_id": 1}

    screened_launch = await client.post("/api/v1/pipelines/launch", json=launch)
    unscreened_launch = await client.post(
        "/api/v1/pipelines/launch", json=launch | {"parameters": {"screening": False}}
    )

    assert screened_launch.status_code == 400
    assert screened_launch.json()["error"]["code"] == "REFERENCE_DATA_MISSING"
    assert unscreened_launch.status_code == 201, unscreened_launch.text
