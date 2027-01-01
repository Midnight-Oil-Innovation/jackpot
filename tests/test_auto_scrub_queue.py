"""Ticket #498 — the queue scrubs what its uploader opted in, as that uploader.

Seam: the HTTP API for the setting and the upload, then the scheduler jobs
(``auto_scrub.run_queue`` and ``run_local_queue``) with a stub ``nextflow``.
The job launches through the same code a person's launch does, so the uploader's
``pipeline:run`` and ``sample:read_detail`` are asked again when it runs.
"""

# ruff: noqa: F811 — the fixtures imported below are used as arguments
from __future__ import annotations

import threading
from unittest.mock import patch

import pytest
from test_local_pipeline_runner import (  # noqa: F401
    _clean_local_runs,
    _drive,
    _upload,
    local_dirs,
)
from test_scrubber_run import INDEX, _sample, catalog, stub_nextflow  # noqa: F401
from test_unscrubbed_read_for_members import member  # noqa: F401

from backend import auto_scrub, jobs, local_runner
from backend.config import get_settings
from backend.database import execute_query, execute_write
from backend.routers import pipelines

SETTING = "/api/v1/users/me/auto-scrub"


@pytest.fixture(autouse=True)
def _clean(monkeypatch, local_dirs):
    # The seeded scrubber needs a reference nobody installed here.
    monkeypatch.setenv("JACKPOT_REFERENCE_DATA_DIR", str(local_dirs / "refdata"))
    get_settings.cache_clear()
    yield
    execute_write("UPDATE users SET auto_scrub = FALSE, auto_scrub_until = NULL RETURNING id")
    execute_write("DELETE FROM notifications WHERE event_type = 'AUTO_SCRUB_NOT_RUN'")
    execute_write(
        "UPDATE samples SET auto_scrub_status = NULL, auto_scrub_by_id = NULL "
        "WHERE auto_scrub_status IS NOT NULL RETURNING id"
    )


async def _opted_in_upload(client, valid_human_sample) -> str:
    resp = await client.put(SETTING, json={"enabled": True, "until": None})
    assert resp.status_code == 200, resp.text
    return await _upload(client, valid_human_sample)


def _runs(sample_id: str) -> list[dict]:
    return execute_query(
        "SELECT r.run_id, r.status, r.launched_by_id FROM pipeline_runs r "
        "JOIN samples s ON s.id = ANY(r.sample_ids) WHERE s.sample_id = :s ORDER BY r.id",
        {"s": sample_id},
    )


def _notices(user_id: int) -> list[str]:
    rows = execute_query(
        "SELECT body FROM notifications WHERE recipient_id = :u "
        "AND event_type = 'AUTO_SCRUB_NOT_RUN' ORDER BY id",
        {"u": user_id},
    )
    return [r["body"] for r in rows]


async def test_an_opted_in_upload_is_scrubbed_with_nobody_launching_a_run(
    client, valid_human_sample, stub_nextflow, catalog
):
    catalog("scrubber")
    sample_id = await _opted_in_upload(client, valid_human_sample)

    auto_scrub.run_queue()

    [run] = _runs(sample_id)
    me = (await client.get("/api/v1/users/me")).json()["data"]["id"]
    assert run["launched_by_id"] == me
    sample = await _sample(client, sample_id)
    assert (sample["auto_scrub_status"], sample["auto_scrub_run_id"]) == ("RUNNING", run["run_id"])

    assert (await _drive(client, run["run_id"]))["status"] == "COMPLETED"
    auto_scrub.run_queue()

    sample = await _sample(client, sample_id)
    assert (sample["scrub_status"], sample["auto_scrub_status"]) == ("COMPLETE", "DONE")
    assert len(_runs(sample_id)) == 1


async def test_an_upload_with_the_setting_off_is_left_alone(
    client, valid_human_sample, stub_nextflow, catalog
):
    catalog("scrubber")
    sample_id = await _upload(client, valid_human_sample)

    auto_scrub.run_queue()

    assert _runs(sample_id) == []


async def test_a_queued_sample_is_scrubbed_after_the_setting_is_turned_off(
    client, valid_human_sample, stub_nextflow, catalog
):
    catalog("scrubber")
    sample_id = await _opted_in_upload(client, valid_human_sample)
    await client.put(SETTING, json={"enabled": False, "until": None})

    auto_scrub.run_queue()

    assert len(_runs(sample_id)) == 1


async def test_running_the_job_twice_changes_nothing_the_second_time(
    client, valid_human_sample, stub_nextflow, catalog
):
    catalog("scrubber")
    sample_id = await _opted_in_upload(client, valid_human_sample)
    auto_scrub.run_queue()
    before = (
        await _sample(client, sample_id),
        _runs(sample_id),
        execute_query("SELECT count(*) AS n FROM audit_log WHERE action = 'AUTO_SCRUB'"),
    )

    auto_scrub.run_queue()

    assert before == (
        await _sample(client, sample_id),
        _runs(sample_id),
        execute_query("SELECT count(*) AS n FROM audit_log WHERE action = 'AUTO_SCRUB'"),
    )


async def test_no_more_than_the_configured_number_of_runs_are_in_flight(
    client, valid_human_sample, stub_nextflow, catalog, monkeypatch
):
    catalog("scrubber")
    monkeypatch.setenv("SCRUBBER_MAX_CONCURRENT", "1")
    get_settings.cache_clear()
    first = await _opted_in_upload(client, valid_human_sample)
    second = await _upload(client, valid_human_sample)

    auto_scrub.run_queue()
    auto_scrub.run_queue()

    assert [len(_runs(first)), len(_runs(second))] == [1, 0]
    assert (await _sample(client, second))["auto_scrub_status"] == "QUEUED"

    await _drive(client, _runs(first)[0]["run_id"])
    auto_scrub.run_queue()

    assert len(_runs(second)) == 1


@pytest.mark.parametrize("lost", ["every grant", "pipeline:run", "the sample", "account"])
async def test_an_uploader_who_lost_their_access_gets_no_run_and_the_sample_says_why(
    client, valid_human_sample, stub_nextflow, catalog, member, lost
):
    """Each of the two permissions a launch asks for is asked again by the job."""
    catalog("scrubber")
    uploader = member("Lab Collaborator")
    sample_id = await _opted_in_upload(client, valid_human_sample)
    grants = "DELETE FROM authz_capability_grants WHERE principal_id = :p"
    if lost == "every grant":
        execute_write(grants, {"p": str(uploader)})
    elif lost == "pipeline:run":
        execute_write(f"{grants} AND capability = 'pipeline:run'", {"p": str(uploader)})
    elif lost == "the sample":
        # Still may run pipelines in the project, but no longer reads this sample.
        execute_write(f"{grants} AND capability <> 'pipeline:run'", {"p": str(uploader)})
        execute_write(
            "UPDATE samples SET owner_id = 1 WHERE sample_id = :s RETURNING id", {"s": sample_id}
        )
    else:
        execute_write(
            "UPDATE users SET is_active = FALSE WHERE id = :u RETURNING id", {"u": uploader}
        )

    auto_scrub.run_queue()
    auto_scrub.run_queue()

    assert _runs(sample_id) == []
    row = execute_query(
        "SELECT auto_scrub_status, auto_scrub_detail, scrub_status FROM samples "
        "WHERE sample_id = :s",
        {"s": sample_id},
    )[0]
    assert (row["auto_scrub_status"], row["scrub_status"]) == ("REFUSED", "PENDING")
    assert (
        row["auto_scrub_detail"]
        == {
            "every grant": "You do not have access to this project's lab.",
            "pipeline:run": "You do not have access to this project's lab.",
            "the sample": f"You do not have access to sample {sample_id}.",
            "account": "The uploader's account is no longer active.",
        }[lost]
    )
    assert _notices(uploader) == [row["auto_scrub_detail"]]
    execute_write("DELETE FROM notifications WHERE recipient_id = :u", {"u": uploader})
    execute_write(
        "DELETE FROM sample_files WHERE sample_id_fk IN "
        "(SELECT id FROM samples WHERE sample_id = :s)",
        {"s": sample_id},
    )
    execute_write("DELETE FROM samples WHERE sample_id = :s", {"s": sample_id})


async def test_with_the_reference_missing_the_sample_is_held_until_it_can_run(
    client, valid_human_sample, stub_nextflow, catalog
):
    """Only the seeded scrubber is offered, and its human reference is not installed."""
    sample_id = await _opted_in_upload(client, valid_human_sample)
    me = (await client.get("/api/v1/users/me")).json()["data"]["id"]

    auto_scrub.run_queue()
    auto_scrub.run_queue()

    sample = await _sample(client, sample_id)
    assert sample["auto_scrub_status"] == "HELD"
    assert sample["auto_scrub_detail"] == f"Reference database not installed: {INDEX}."
    assert _runs(sample_id) == []
    assert _notices(me) == [sample["auto_scrub_detail"]]  # told once, not every minute

    catalog("scrubber")  # a scrubber that can run is now offered
    auto_scrub.run_queue()

    sample = await _sample(client, sample_id)
    assert (sample["auto_scrub_status"], sample["auto_scrub_detail"]) == ("RUNNING", None)
    assert len(_runs(sample_id)) == 1


async def test_a_failed_scrub_is_surfaced_and_not_tried_again(
    client, valid_human_sample, local_dirs, catalog, monkeypatch
):
    catalog("scrubber")
    monkeypatch.setenv("PATH", str(local_dirs))  # no nextflow: the run fails
    sample_id = await _opted_in_upload(client, valid_human_sample)
    me = (await client.get("/api/v1/users/me")).json()["data"]["id"]
    auto_scrub.run_queue()
    [run] = _runs(sample_id)
    assert (await _drive(client, run["run_id"]))["status"] == "FAILED"

    auto_scrub.run_queue()
    auto_scrub.run_queue()

    sample = await _sample(client, sample_id)
    assert (sample["scrub_status"], sample["auto_scrub_status"]) == ("PENDING", "FAILED")
    assert run["run_id"] in sample["auto_scrub_detail"]
    assert len(_runs(sample_id)) == 1
    assert _notices(me) == [sample["auto_scrub_detail"]]


async def test_two_api_processes_do_not_both_take_the_last_free_slot(
    client, valid_human_sample, stub_nextflow, catalog, monkeypatch
):
    """A second tick waits for the first to commit its launch, then sees the slot gone."""
    catalog("scrubber")
    monkeypatch.setenv("SCRUBBER_MAX_CONCURRENT", "1")
    get_settings.cache_clear()
    first = await _opted_in_upload(client, valid_human_sample)
    second = await _upload(client, valid_human_sample)
    launch_run, other, waited, errors = pipelines.launch_run, [], [], []

    def second_tick():
        try:
            auto_scrub.run_queue()
        except Exception as exc:  # noqa: BLE001 — re-raised below, in the test's thread
            errors.append(exc)

    def launch_while_another_tick_starts(*args):
        if not other:
            other.append(threading.Thread(target=second_tick))
            other[0].start()
            other[0].join(timeout=2)
            waited.append(other[0].is_alive())
        return launch_run(*args)

    monkeypatch.setattr(pipelines, "launch_run", launch_while_another_tick_starts)

    auto_scrub.run_queue()
    other[0].join(timeout=30)

    assert not other[0].is_alive()
    assert not errors, errors
    assert waited == [True]
    assert [len(_runs(first)), len(_runs(second))] == [1, 0]


async def test_a_launch_that_raises_costs_one_sample_and_not_the_queue_behind_it(
    client, valid_human_sample, stub_nextflow, catalog, monkeypatch
):
    catalog("scrubber")
    first = await _opted_in_upload(client, valid_human_sample)
    second = await _upload(client, valid_human_sample)
    launch_run = pipelines.launch_run

    def raise_for_the_first(payload, *args):
        if payload.sample_ids == [first]:
            raise RuntimeError("boom")
        return launch_run(payload, *args)

    monkeypatch.setattr(pipelines, "launch_run", raise_for_the_first)

    auto_scrub.run_queue()

    sample = await _sample(client, first)
    assert sample["auto_scrub_status"] == "REFUSED"
    assert "boom" not in sample["auto_scrub_detail"]  # the cause is in the log, not on the sample
    assert [len(_runs(first)), len(_runs(second))] == [0, 1]


async def test_a_failed_launch_does_not_overwrite_what_another_process_recorded(
    client, valid_human_sample, stub_nextflow, catalog, monkeypatch
):
    """Between the failed transaction and its cleanup, the row is nobody's."""
    catalog("scrubber")
    sample_id = await _opted_in_upload(client, valid_human_sample)
    monkeypatch.setattr(pipelines, "launch_run", lambda *args: 1 / 0)

    def another_process_launches(*args, **kwargs):
        execute_write(
            "UPDATE samples SET auto_scrub_status = 'RUNNING' WHERE sample_id = :s RETURNING id",
            {"s": sample_id},
        )

    monkeypatch.setattr(auto_scrub.logger, "exception", another_process_launches)

    auto_scrub.run_queue()

    assert (await _sample(client, sample_id))["auto_scrub_status"] == "RUNNING"


async def test_a_launch_whose_audit_fails_submits_nothing(
    client, valid_human_sample, local_dirs, catalog, monkeypatch
):
    """Submission is the last step, so no write can fail after a job is submitted."""
    sample_id = await _upload(client, valid_human_sample)
    monkeypatch.setattr(local_runner, "launcher_type", lambda catalog, profile: "batch")
    monkeypatch.setattr(pipelines, "_log_launch_audit", lambda *args: 1 / 0)
    with patch("backend.routers.pipelines.submit_to_batch") as submit:
        with pytest.raises(ZeroDivisionError):
            await client.post(
                "/api/v1/pipelines/launch",
                json={
                    "pipeline_id": catalog("scrubber"),
                    "sample_ids": [sample_id],
                    "project_id": 1,
                },
            )
        assert not submit.called
    assert _runs(sample_id) == []

    monkeypatch.undo()  # and with the audit working, the same launch does submit
    monkeypatch.setattr(local_runner, "launcher_type", lambda catalog, profile: "batch")
    with patch("backend.routers.pipelines.submit_to_batch") as submit:
        await client.post(
            "/api/v1/pipelines/launch",
            json={"pipeline_id": catalog("scrubber"), "sample_ids": [sample_id], "project_id": 1},
        )
        assert submit.called
    execute_write("DELETE FROM pipeline_runs WHERE launcher_type = 'batch'")


async def test_the_scheduled_job_launches_from_its_worker_thread(
    client, valid_human_sample, stub_nextflow, catalog
):
    """The scheduler awaits the job, which runs the queue in a thread with no event loop."""
    catalog("scrubber")
    sample_id = await _opted_in_upload(client, valid_human_sample)

    await jobs.run_scrubber_queue_job()

    [run] = _runs(sample_id)
    assert (await _drive(client, run["run_id"]))["status"] == "COMPLETED"
