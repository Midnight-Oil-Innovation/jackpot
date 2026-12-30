"""Ticket #456 — a run is completed only once its results are loaded.

Seam: the HTTP API, with the stub ``nextflow`` of ``test_local_pipeline_runner``.
"""

# ruff: noqa: F811 — the fixtures imported below are used as arguments
from __future__ import annotations

import json
import threading
import uuid
from pathlib import Path

from test_local_pipeline_runner import (  # noqa: F401
    _clean_local_runs,
    _drive,
    _launch,
    _stub_pid,
    _upload,
    local_dirs,
    stub_nextflow,
)
from test_pipelines_router_api import _make_user

from backend import local_runner, pipeline_results_loader
from backend.config import get_settings
from backend.database import execute_query
from backend.pipeline_results_loader import SCHEMA_COLUMN_MAP


async def _results(client, run_id: str) -> dict:
    response = await client.get(f"/api/v1/pipelines/{run_id}/results")
    assert response.status_code == 200, response.text
    return response.json()["data"]


async def test_completed_run_has_its_results_loaded(client, valid_human_sample, stub_nextflow):
    sample_id = await _upload(client, valid_human_sample)
    run_id = await _launch(client, sample_id)

    run = await _drive(client, run_id)

    assert run["status"] == "COMPLETED", run["log_tail"]
    results = await _results(client, run_id)
    assert results["has_multiqc"] is True
    [sample] = results["samples"]
    assert sample["sample_id"] == sample_id
    assert sample["metrics"]["multiqc"] == {
        "before_filtering_total_reads": 2000.0,
        "pct_surviving": 83.1,
    }
    files = {f["path"]: f for f in results["files"]}
    assert files[f"fastp/{sample_id}.fastp.json"]["sample_id"] == sample_id
    assert files["multiqc/multiqc_report.html"]["file_type"] == "multiqc_report"
    assert files["multiqc/multiqc_report.html"]["sample_id"] is None


def _write_multiqc_data(run: dict, *sample_ids: str) -> None:
    """Complete the kept output directory, as fixing the cause of a failure would."""
    data = {"report_general_stats_data": {"fastp": {s: {"pct_surviving": 90} for s in sample_ids}}}
    path = Path(run["result_uri"]) / "multiqc" / "multiqc_data" / "multiqc_data.json"
    path.write_text(json.dumps(data))


async def _retry(client, run_id: str):
    return await client.post(f"/api/v1/pipelines/{run_id}/load")


async def test_a_load_failure_fails_the_run_and_loads_nothing(
    client, valid_human_sample, stub_nextflow
):
    """One of two samples has no data, so the other's rows must not survive."""
    first = await _upload(client, valid_human_sample)
    second = await _upload(client, valid_human_sample)
    run_id = await _launch(client, first, second, stub_drop_last=True)

    run = await _drive(client, run_id)

    assert run["status"] == "FAILED"
    assert run["log_tail"].startswith("Loading results failed: ")
    assert "has no data for sample" in run["log_tail"]
    assert run["multiqc_report_uri"] is None
    results = await _results(client, run_id)
    assert results["samples"] == []
    assert results["files"] == []


async def test_loading_is_retried_without_running_the_pipeline_again(
    client, valid_human_sample, stub_nextflow, monkeypatch
):
    first = await _upload(client, valid_human_sample)
    second = await _upload(client, valid_human_sample)
    run_id = await _launch(client, first, second, stub_drop_last=True)
    run = await _drive(client, run_id)
    received = (Path(run["result_uri"]) / "received.json").stat().st_mtime_ns

    still_broken = await _retry(client, run_id)
    assert still_broken.status_code == 422
    assert still_broken.json()["error"]["code"] == "LOAD_FAILED"

    _write_multiqc_data(run, first, second)
    monkeypatch.setenv("PATH", "")  # a second pipeline run would be impossible
    response = await _retry(client, run_id)

    assert response.status_code == 200, response.text
    assert response.json()["data"]["status"] == "COMPLETED"
    assert response.json()["data"]["log_tail"] is None
    assert (Path(run["result_uri"]) / "received.json").stat().st_mtime_ns == received
    results = await _results(client, run_id)
    assert {s["sample_id"] for s in results["samples"]} == {first, second}


async def test_loading_twice_produces_the_same_rows(client, valid_human_sample, stub_nextflow):
    sample_id = await _upload(client, valid_human_sample)
    run_id = await _launch(client, sample_id)
    before_run = await _drive(client, run_id)
    before = await _results(client, run_id)

    response = await _retry(client, run_id)

    assert response.status_code == 200, response.text
    assert await _results(client, run_id) == before
    assert response.json()["data"]["completed_at"] == before_run["completed_at"]


async def test_only_a_load_failure_can_be_reloaded(client, valid_human_sample, stub_nextflow):
    """A pipeline that failed has partial outputs; loading must not complete it."""
    sample_id = await _upload(client, valid_human_sample)
    run_id = await _launch(client, sample_id, stub_fail=True)
    await _drive(client, run_id)

    response = await _retry(client, run_id)

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "INVALID_STATE"


async def test_multiqc_report_renders_inline_and_downloads(
    client, valid_human_sample, stub_nextflow
):
    sample_id = await _upload(client, valid_human_sample)
    run_id = await _launch(client, sample_id)
    run = await _drive(client, run_id)
    on_disk = Path(run["multiqc_report_uri"]).read_bytes()

    inline = await client.get(f"/api/v1/pipelines/{run_id}/multiqc")

    assert inline.status_code == 200, inline.text
    assert inline.headers["content-type"].startswith("text/html")
    assert not inline.headers.get("content-disposition", "").startswith("attachment")
    assert "stub report" in inline.text
    # The report runs scripts, so it must not run as the API's origin: no
    # allow-same-origin, and the browser storage MultiQC expects is stood in for.
    assert inline.headers["content-security-policy"] == "sandbox allow-scripts allow-downloads"
    assert inline.text.index("localStorage") < inline.text.index("stub report")

    download = await client.get(f"/api/v1/pipelines/{run_id}/multiqc?download=true")

    assert download.headers["content-disposition"] == 'attachment; filename="multiqc_report.html"'
    assert download.content == on_disk


async def test_raw_outputs_download(client, valid_human_sample, stub_nextflow):
    sample_id = await _upload(client, valid_human_sample)
    run_id = await _launch(client, sample_id)
    run = await _drive(client, run_id)
    path = f"fastp/{sample_id}.fastp.json"

    response = await client.get(f"/api/v1/pipelines/{run_id}/outputs/{path}")

    assert response.status_code == 200, response.text
    assert response.content == (Path(run["result_uri"]) / path).read_bytes()
    assert response.headers["content-disposition"].startswith("attachment")
    assert response.headers["x-content-type-options"] == "nosniff"


async def test_output_paths_cannot_leave_the_output_directory(
    client, valid_human_sample, stub_nextflow
):
    sample_id = await _upload(client, valid_human_sample)
    run_id = await _launch(client, sample_id)
    run = await _drive(client, run_id)
    outdir = Path(run["result_uri"])
    secret = outdir.parent / "secret.txt"  # one level above the outputs
    secret.write_text("do not serve")
    (outdir / "link.txt").symlink_to(secret)
    (outdir / "linkdir").symlink_to(outdir.parent)

    hostile = [
        "%2e%2e%2fsecret.txt",
        "..%2Fsecret.txt",
        "fastp%2f..%2f..%2fsecret.txt",
        "%2e%2e/secret.txt",
        f"%2F{str(secret).lstrip('/')}",
        f"/{secret}",
        "link.txt",
        "linkdir/secret.txt",
        "%00",
        "a" * 5000,
        "fastp",
    ]
    for path in hostile:
        response = await client.get(f"/api/v1/pipelines/{run_id}/outputs/{path}")

        assert response.status_code == 404, path
        assert response.json()["error"]["code"] == "NOT_FOUND", path  # reached the route
        assert "do not serve" not in response.text, path

    # Loading does not register what the links point at.
    assert (await _retry(client, run_id)).status_code == 200
    paths = [f["path"] for f in (await _results(client, run_id))["files"]]
    assert not [p for p in paths if "link" in p or "secret" in p]


async def test_someone_who_cannot_see_the_run_gets_nothing(
    client, valid_human_sample, stub_nextflow, monkeypatch
):
    sample_id = await _upload(client, valid_human_sample)
    run_id = await _launch(client, sample_id)
    await _drive(client, run_id)
    outsider = f"outsider-{uuid.uuid4().hex[:8]}@example.org"
    _make_user(outsider)
    monkeypatch.setenv("MOCK_USER_EMAIL", outsider)
    get_settings.cache_clear()

    base = f"/api/v1/pipelines/{run_id}"
    requests = [
        ("GET", f"{base}/results"),
        ("GET", f"{base}/multiqc"),
        ("GET", f"{base}/multiqc?download=true"),
        ("GET", f"{base}/outputs/multiqc/multiqc_report.html"),
        ("GET", f"{base}/outputs/no-such-file"),
        ("POST", f"{base}/load"),
    ]
    for method, url in requests:
        response = await client.request(method, url)

        assert response.status_code == 403, url
        assert response.json()["error"]["code"] == "ACCESS_DENIED", url


async def test_every_column_the_cluster_loader_maps_exists(
    client, valid_human_sample, stub_nextflow, monkeypatch
):
    """The weblog path updates these sample columns; ten had no migration."""
    values = {str: "x", float: 1.5, int: 7, list: ["a", "b"]}
    metadata = {key: values[kind] for key, (_, kind) in SCHEMA_COLUMN_MAP.items()}
    sample_id = await _upload(client, valid_human_sample)
    run_id = await _launch(client, sample_id)
    token = execute_query(
        "SELECT pipeline_token FROM pipeline_runs WHERE run_id = :r", {"r": run_id}
    )[0]["pipeline_token"]
    # The manifest lives in a bucket; only that read is replaced.
    monkeypatch.setattr(
        pipeline_results_loader,
        "_read_manifest",
        lambda _uri: {"metadata": {"samples": {sample_id: metadata}}},
    )

    response = await client.post(
        "/api/v1/pipelines/events",
        headers={"X-Pipeline-Token": token},
        json={"runId": run_id, "event": "workflow.complete", "workflow": {"success": True}},
    )

    assert response.status_code == 200, response.text
    pk = execute_query("SELECT id FROM samples WHERE sample_id = :s", {"s": sample_id})[0]["id"]
    sample = (await client.get(f"/api/v1/samples/{pk}")).json()["data"]
    for key, (column, _) in SCHEMA_COLUMN_MAP.items():
        assert sample[column] == metadata[key], column


async def test_a_file_belongs_to_the_sample_that_produced_it(
    client, valid_human_sample, stub_nextflow
):
    """``X_R1.trimmed.fastq.gz`` is sample X's first read, not sample X_R1's."""
    short = await _upload(client, valid_human_sample)
    long = await _upload(client, valid_human_sample, f"{short}_R1")
    run_id = await _launch(client, short, long)
    await _drive(client, run_id)

    owners = {f["path"]: f["sample_id"] for f in (await _results(client, run_id))["files"]}

    assert owners[f"fastp/{short}_R1.trimmed.fastq.gz"] == short
    assert owners[f"fastp/{long}_R1.trimmed.fastq.gz"] == long
    assert owners[f"fastp/{long}.fastp.json"] == long
    assert owners["multiqc/multiqc_report.html"] is None


async def test_a_run_failed_by_shutdown_is_not_completed_by_a_late_exit(
    client, valid_human_sample, stub_nextflow, local_dirs, monkeypatch
):
    """The child ignores SIGTERM and finishes during the grace period."""
    release = local_dirs / "release"
    sample_id = await _upload(client, valid_human_sample)
    run_id = await _launch(client, sample_id, stub_wait_for=str(release), stub_ignore_sigterm=True)
    local_runner.run_local_queue()
    await _stub_pid(client, run_id)
    threading.Timer(0.5, release.touch).start()

    local_runner.shutdown()

    run = (await client.get(f"/api/v1/pipelines/{run_id}")).json()["data"]
    assert run["status"] == "FAILED"
    assert "shut down" in run["log_tail"]
    assert (await _results(client, run_id))["samples"] == []
