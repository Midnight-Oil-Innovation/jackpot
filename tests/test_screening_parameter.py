"""One reading of the ``screening`` launch parameter, on every path that writes or reads it.

The first version had three readings of it (launch validator, reference-data gate,
result loader) and a second writer, ``POST /{run_id}/resume``, that reached none of
them. Critical Rule 73: the shared helper is tested against the readings it replaced
and against what Nextflow does with the same value, by direct comparison over
malformed inputs, and asserted never more permissive than either.
"""

# ruff: noqa: F811 — the fixtures imported below are used as arguments
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from test_commec_screening import FULL, screened, write
from test_isolate_pipeline import _isolate, installed_reference_data  # noqa: F401
from test_local_pipeline_runner import (  # noqa: F401
    _clean_local_runs,
    _drive,
    _launch,
    _upload,
    local_dirs,
    stub_nextflow,
)
from test_pipelines_router_api import _cleanup_run, _seed_run, as_platform_admin  # noqa: F401
from test_run_results import _results

from backend import screening
from backend.database import execute_query, execute_write

BACKEND = Path(__file__).resolve().parents[1] / "backend" / "backend"
ACTION = "SCREENING_DISABLED_AT_LAUNCH"

# Everything JSON can carry that is not a boolean, spelled the ways a launcher might
# mean "off", plus the booleans themselves.
MALFORMED = [
    "false",
    "False",
    "FALSE",
    "no",
    "off",
    "0",
    "",
    " false",
    0,
    1,
    0.0,
    None,
    [],
    {},
    [False],
]
CANONICAL = [True, False]


# The three readings this replaced, as they were.
def old_reference_data_gate_enabled(parameters) -> bool:
    return (parameters or {}).get("screening") is not False


def old_loader_enabled(run_parameters) -> bool:
    return (run_parameters or {}).get("screening") is not False


def nextflow_enabled(value) -> bool:
    """``params.screening.toString() != 'false'`` of isolate/main.nf, on a JSON value."""
    text = {True: "true", False: "false", None: "null"}.get(value, str(value))
    return text != "false"


def accepted(parameters) -> bool:
    try:
        screening.validated(parameters)
    except ValueError:
        return False
    return True


@pytest.mark.parametrize("value", MALFORMED)
def test_a_value_that_is_not_a_boolean_is_rejected(value):
    assert not accepted({"screening": value})


@pytest.mark.parametrize("value", CANONICAL)
def test_a_boolean_and_an_absent_parameter_are_accepted(value):
    assert accepted({"screening": value}) and accepted({}) and accepted(None)


def test_the_shared_reading_is_never_more_permissive_than_the_ones_it_replaced():
    """Never reads screening as off where an old reading, or Nextflow, read it as on."""
    for value in MALFORMED + CANONICAL:
        parameters = {"screening": value}
        new = screening.enabled(parameters)
        assert new or not old_reference_data_gate_enabled(parameters), value
        assert new or not old_loader_enabled(parameters), value
    for parameters in (None, {}, {"other": False}):
        assert screening.enabled(parameters)


def test_what_is_accepted_is_read_the_same_by_the_backend_and_by_nextflow():
    """The disagreement that matters: the backend calling a run screened that Nextflow skipped."""
    for value in MALFORMED + CANONICAL:
        if accepted({"screening": value}):
            assert screening.enabled({"screening": value}) == nextflow_enabled(value), value


def test_each_spelling_of_off_the_old_readings_missed_is_now_refused_not_ignored():
    # "false" turned screening off in Nextflow while every backend reading called it on.
    assert not nextflow_enabled("false") and screening.enabled({"screening": "false"})
    assert not accepted({"screening": "false"})


def test_only_two_places_insert_a_run_and_both_are_validated_here():
    """Every writer of ``pipeline_runs.parameters``; a new one fails until it is routed here."""
    writers = sorted(
        str(path.relative_to(BACKEND))
        for path in BACKEND.rglob("*.py")
        if re.search(r"INSERT\s+INTO\s+pipeline_runs\b", path.read_text())
    )
    assert writers == ["routers/pipelines.py"]
    count = len(
        re.findall(
            r"INSERT\s+INTO\s+pipeline_runs\b", (BACKEND / "routers/pipelines.py").read_text()
        )
    )
    assert count == 2  # launch and resume


# ── resume ─────────────────────────────────────────────────────────────────────


def _audit(run_id: str) -> list[dict]:
    rows = execute_query(
        "SELECT actor_id, before_state, after_state FROM audit_log "
        "WHERE resource_type = 'pipeline_run' AND resource_id = :r AND action = :a",
        {"r": run_id, "a": ACTION},
    )
    return [{k: json.loads(v) if isinstance(v, str) else v for k, v in row.items()} for row in rows]


def _failed_run(parameters: dict | None = None) -> str:
    run_id, _ = _seed_run(status="FAILED")
    if parameters is not None:
        execute_write(
            "UPDATE pipeline_runs SET parameters = CAST(:p AS JSONB) WHERE run_id = :r",
            {"p": json.dumps(parameters), "r": run_id},
        )
    return run_id


@pytest.mark.parametrize("value", MALFORMED)
async def test_resume_cannot_set_screening_to_anything_but_a_boolean(
    client, as_platform_admin, value
):
    run_id = _failed_run()
    try:
        response = await client.post(
            f"/api/v1/pipelines/{run_id}/resume", json={"parameters": {"screening": value}}
        )

        assert response.status_code == 422, response.text
        assert (
            execute_query(
                "SELECT 1 FROM pipeline_restarts WHERE previous_run_id = :r", {"r": run_id}
            )
            == []
        )
    finally:
        _cleanup_run(run_id)


async def test_resume_that_switches_screening_off_is_audited(client, as_platform_admin):
    run_id = _failed_run({"min_length": 20})
    try:
        response = await client.post(
            f"/api/v1/pipelines/{run_id}/resume", json={"parameters": {"screening": False}}
        )
        assert response.status_code == 201, response.text
        new_id = response.json()["data"]["run_id"]

        [entry] = _audit(new_id)
        assert entry["actor_id"] == 1
        assert entry["before_state"] == {"screening": True}
        assert entry["after_state"] == {"screening": False}
        stored = execute_query(
            "SELECT parameters FROM pipeline_runs WHERE run_id = :r", {"r": new_id}
        )
        assert stored[0]["parameters"] == {"min_length": 20, "screening": False}
        _cleanup_run(new_id)
    finally:
        _cleanup_run(run_id)


async def test_resume_of_a_run_already_off_is_not_a_new_switch_off(client, as_platform_admin):
    run_id = _failed_run({"screening": False})
    try:
        response = await client.post(f"/api/v1/pipelines/{run_id}/resume", json={})
        assert response.status_code == 201, response.text
        new_id = response.json()["data"]["run_id"]

        # Nothing changed on this resume, and the original launch has its own row.
        assert _audit(new_id) == []
        _cleanup_run(new_id)
    finally:
        _cleanup_run(run_id)


async def test_resume_that_leaves_screening_on_is_not_audited(client, as_platform_admin):
    run_id = _failed_run()
    try:
        response = await client.post(
            f"/api/v1/pipelines/{run_id}/resume", json={"parameters": {"screening": True}}
        )
        assert response.status_code == 201, response.text
        new_id = response.json()["data"]["run_id"]

        assert _audit(new_id) == []
        _cleanup_run(new_id)
    finally:
        _cleanup_run(run_id)


# ── the loader trusts the disk before the parameter ────────────────────────────


async def test_a_real_screening_result_is_never_replaced_by_not_screened(
    client, valid_human_sample, stub_nextflow, tmp_path
):
    """The parameter says off, yet commec's result exists: what it found is what is stored."""
    sample_id = await _upload(client, valid_human_sample)
    run_id = await _launch(
        client,
        sample_id,
        pipeline_id=_isolate(),
        screening=False,
        stub_commec=write(tmp_path, FULL),
    )
    run = await _drive(client, run_id)
    assert run["status"] == "COMPLETED", run["log_tail"]

    [row] = (await _results(client, run_id))["typed"]["screening_results"]

    assert (row["outcome"], row["windows_flagged"]) == ("FLAGGED", 2)
    assert "switched off" not in (row["reason"] or "")


async def test_with_screening_off_and_no_result_the_run_is_stored_as_not_screened(
    client, valid_human_sample, stub_nextflow
):
    sample_id = await _upload(client, valid_human_sample)
    run_id = await _launch(client, sample_id, pipeline_id=_isolate(), screening=False)
    run = await _drive(client, run_id)
    assert run["status"] == "COMPLETED", run["log_tail"]

    [row] = (await _results(client, run_id))["typed"]["screening_results"]

    assert (row["outcome"], row["complete"]) == ("INCOMPLETE", False)
    assert "switched off at launch" in row["reason"]


async def test_a_flagged_run_stays_flagged_when_it_is_loaded_again_with_screening_off(
    client, valid_human_sample, stub_nextflow, tmp_path
):
    """The parameter flipped after the fact must not turn a stored finding into silence."""
    run, row = await screened(client, valid_human_sample, write(tmp_path, FULL))
    assert row["outcome"] == "FLAGGED"
    execute_write(
        "UPDATE pipeline_runs SET parameters = parameters || CAST(:p AS JSONB) WHERE run_id = :r",
        {"p": json.dumps({"screening": False}), "r": run["run_id"]},
    )

    reloaded = await client.post(f"/api/v1/pipelines/{run['run_id']}/load")
    assert reloaded.status_code in (200, 202), reloaded.text

    [after] = (await _results(client, run["run_id"]))["typed"]["screening_results"]
    assert (after["outcome"], after["windows_flagged"]) == ("FLAGGED", 2)
