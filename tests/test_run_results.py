"""Ticket #456 — a run is completed only once its results are loaded.

Seam: the HTTP API, with the stub ``nextflow`` of ``test_local_pipeline_runner``.
"""

# ruff: noqa: F811 — the fixtures imported below are used as arguments
from __future__ import annotations

import itertools
import json
import threading
import uuid
from pathlib import Path

import pytest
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

from backend import deletion, local_runner, pipeline_results_loader, result_loading
from backend.authz.principal import project_resource_scope, sample_resource
from backend.config import get_settings
from backend.database import execute_query, execute_write, get_db
from backend.deletion import CONTENT_URI_COLUMNS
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
    # The weblog is the cluster path; a local run belongs to the runner.
    execute_write(
        "UPDATE pipeline_runs SET launcher_type = 'native' WHERE run_id = :r", {"r": run_id}
    )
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


# ── Run results are sample data ──────────────────────────────────────────────


def _grant(user_id: int, capability: str, scope: str) -> None:
    execute_write(
        "INSERT INTO authz_capability_grants (principal_id, capability, scope_ref, source) "
        "VALUES (:p, :c, :s, 'direct')",
        {"p": str(user_id), "c": capability, "s": scope},
    )


def _as_reader_of(client, monkeypatch, sample_id: str, *, reads=()) -> str:
    """Switch to a new caller who may read project 1's runs and this one sample."""
    email = f"partial-{uuid.uuid4().hex[:8]}@example.org"
    user_id = _make_user(email)
    _grant(user_id, "pipeline:read", project_resource_scope(1))
    pk = execute_query("SELECT id FROM samples WHERE sample_id = :s", {"s": sample_id})[0]["id"]
    for capability in ("sample:read_detail", *reads):
        _grant(user_id, capability, sample_resource(pk).scope)
    monkeypatch.setenv("MOCK_USER_EMAIL", email)
    get_settings.cache_clear()
    return email


async def _two_sample_run_seen_partially(client, metadata, monkeypatch, *, reads=()):
    """A completed run over two samples, then a caller who may read the run and
    the first sample only. ``reads`` adds capabilities held on that sample."""
    mine = await _upload(client, metadata)
    theirs = await _upload(client, metadata)
    run_id = await _launch(client, mine, theirs)
    await _drive(client, run_id)

    _as_reader_of(client, monkeypatch, mine, reads=reads)
    return run_id, mine, theirs


async def test_results_leave_out_a_sample_the_caller_cannot_read(
    client, valid_human_sample, stub_nextflow, monkeypatch
):
    run_id, mine, theirs = await _two_sample_run_seen_partially(
        client, valid_human_sample, monkeypatch
    )
    # A typed row for each, as a parser would have posted them.
    for sample_id in (mine, theirs):
        execute_write(
            "INSERT INTO assembly_qc (run_id, sample_id, n50, tool_name) "
            "VALUES (:r, :s, 100, 'quast')",
            {"r": run_id, "s": sample_id},
        )

    results = await _results(client, run_id)

    assert [s["sample_id"] for s in results["samples"]] == [mine]
    assert [r["sample_id"] for r in results["typed"]["assembly_qc"]] == [mine]
    assert results["files"]
    assert {f["sample_id"] for f in results["files"]} == {mine}
    assert results["has_multiqc"] is False
    assert theirs not in json.dumps(results)


async def test_the_report_covering_an_unreadable_sample_is_refused(
    client, valid_human_sample, stub_nextflow, monkeypatch
):
    run_id, _, _ = await _two_sample_run_seen_partially(client, valid_human_sample, monkeypatch)

    report = f"/api/v1/pipelines/{run_id}/multiqc"
    for url in (report, f"{report}?download=true"):
        response = await client.get(url)

        assert response.status_code == 403, url
        assert response.json()["error"]["code"] == "ACCESS_DENIED", url


async def test_outputs_of_an_unreadable_sample_are_refused(
    client, valid_human_sample, stub_nextflow, monkeypatch
):
    run_id, mine, theirs = await _two_sample_run_seen_partially(
        client, valid_human_sample, monkeypatch, reads=("sample:read_unscrubbed",)
    )
    base = f"/api/v1/pipelines/{run_id}/outputs"
    run = execute_query("SELECT result_uri FROM pipeline_runs WHERE run_id = :r", {"r": run_id})
    outdir = Path(run[0]["result_uri"])
    # A name that reads as the caller's own file and resolves to someone else's.
    (outdir / "fastp" / f"{mine}_R2.trimmed.fastq.gz").unlink()
    (outdir / "fastp" / f"{mine}_R2.trimmed.fastq.gz").symlink_to(
        outdir / "fastp" / f"{theirs}.fastp.json"
    )

    for path in (f"fastp/{mine}.fastp.json", f"fastp/{mine}_R1.trimmed.fastq.gz"):
        assert (await client.get(f"{base}/{path}")).status_code == 200, path

    for path in (
        f"fastp/{theirs}.fastp.json",
        f"fastp/{theirs}_R1.trimmed.fastq.gz",
        f"fastp/{mine}_R2.trimmed.fastq.gz",
        f"fastp/{mine}.fastp.json%2F..%2F{theirs}.fastp.json",
        f"multiqc/..%2Ffastp%2F{theirs}.fastp.json",
        # aggregates, or belongs to no one sample
        "multiqc/multiqc_report.html",
        "multiqc/multiqc_data/multiqc_data.json",
        "received.json",
    ):
        response = await client.get(f"{base}/{path}")

        assert response.status_code == 403, path


async def test_unscrubbed_reads_need_their_own_capability(
    client, valid_human_sample, stub_nextflow, monkeypatch
):
    run_id, mine, _ = await _two_sample_run_seen_partially(client, valid_human_sample, monkeypatch)
    base = f"/api/v1/pipelines/{run_id}/outputs/fastp/{mine}"

    assert (await client.get(f"{base}.fastp.json")).status_code == 200
    assert (await client.get(f"{base}_R1.trimmed.fastq.gz")).status_code == 403
    paths = [f["path"] for f in (await _results(client, run_id))["files"]]
    assert paths == [f"fastp/{mine}.fastp.json"]

    # The run read un-scrubbed input. Scrubbing the sample afterwards changes
    # nothing about what is in its outputs.
    execute_write("UPDATE samples SET scrub_status = 'COMPLETE' WHERE sample_id = :s", {"s": mine})

    assert (await client.get(f"{base}_R1.trimmed.fastq.gz")).status_code == 403


@pytest.mark.parametrize("status", ["COMPLETE", "SKIPPED"])
async def test_outputs_of_a_run_over_cleared_input_need_no_extra_capability(
    client, valid_human_sample, stub_nextflow, monkeypatch, status
):
    mine = await _upload(client, valid_human_sample)
    execute_write(
        "UPDATE samples SET scrub_status = :st WHERE sample_id = :s", {"st": status, "s": mine}
    )
    run_id = await _launch(client, mine)
    await _drive(client, run_id)
    _as_reader_of(client, monkeypatch, mine)
    reads = f"/api/v1/pipelines/{run_id}/outputs/fastp/{mine}_R1.trimmed.fastq.gz"

    assert (await client.get(reads)).status_code == 200
    assert "input_scrub_status" not in (await client.get(f"/api/v1/pipelines/{run_id}")).text

    # A run with nothing recorded is unscrubbed, not cleared.
    execute_write(
        "UPDATE pipeline_runs SET input_scrub_status = NULL WHERE run_id = :r", {"r": run_id}
    )

    assert (await client.get(reads)).status_code == 403


# ── Deleted samples ──────────────────────────────────────────────────────────


def _pk(sample_id: str) -> int:
    return execute_query("SELECT id FROM samples WHERE sample_id = :s", {"s": sample_id})[0]["id"]


def _set_lifecycle(pk: int, deletion_status: str, is_archived: bool) -> None:
    # A CHECK constraint keeps a VACUUMED row free of content.
    nulled = (
        "".join(f", {c} = NULL" for c in CONTENT_URI_COLUMNS)
        if deletion_status == "VACUUMED"
        else ""
    )
    execute_write(
        "UPDATE samples SET deletion_status = :d, is_archived = :a, deletion_requested_at = "
        f"CASE WHEN :d = 'ACTIVE' THEN NULL ELSE NOW() END{nulled} WHERE id = :id",
        {"d": deletion_status, "a": is_archived, "id": pk},
    )


async def test_no_route_admits_a_sample_the_sample_routes_hide(
    client, valid_human_sample, stub_nextflow, monkeypatch
):
    """Differential: ``GET /samples/{id}`` is the oracle for who sees a sample.

    Every lifecycle state, for a caller who may read the sample and one who may
    not. The run routes may refuse more than the oracle, never less.
    """
    kept = await _upload(client, valid_human_sample)
    varied = await _upload(client, valid_human_sample)
    run_id = await _launch(client, kept, varied)
    await _drive(client, run_id)
    pk = _pk(varied)
    outsider = _as_reader_of(client, monkeypatch, kept)
    base = f"/api/v1/pipelines/{run_id}"
    outcomes = set()

    for caller, archived, state in itertools.product(
        ("admin@example.org", outsider),
        (False, True),
        ("ACTIVE", "DELETION_REQUESTED", "TOMBSTONED", "VACUUMED"),
    ):
        monkeypatch.setenv("MOCK_USER_EMAIL", caller)
        get_settings.cache_clear()
        _set_lifecycle(pk, state, archived)
        case = (caller, archived, state)

        oracle = (await client.get(f"/api/v1/samples/{pk}")).status_code == 200
        results = await _results(client, run_id)
        admitted = {
            "results": varied in json.dumps(results),
            "report": (await client.get(f"{base}/multiqc")).status_code == 200,
            "has_multiqc": results["has_multiqc"],
            "output": (await client.get(f"{base}/outputs/fastp/{varied}.fastp.json")).status_code
            == 200,
            "reads": (
                await client.get(f"{base}/outputs/fastp/{varied}_R1.trimmed.fastq.gz")
            ).status_code
            == 200,
        }

        assert oracle or not any(admitted.values()), (case, admitted)
        outcomes.add((oracle, admitted["output"]))

    # Canary: the comparison saw both an admitted sample and a hidden one.
    assert {(True, True), (False, False)} <= outcomes


async def test_a_deleted_sample_leaves_the_results_the_report_and_the_disk(
    client, valid_human_sample, stub_nextflow
):
    kept = await _upload(client, valid_human_sample)
    gone = await _upload(client, valid_human_sample)
    run_id = await _launch(client, kept, gone)
    run = await _drive(client, run_id)
    outdir, pk = Path(run["result_uri"]), _pk(gone)
    base = f"/api/v1/pipelines/{run_id}"

    response = await client.post(f"/api/v1/samples/{pk}/request-deletion", json={"reason": "r"})
    assert response.status_code == 200, response.text
    response = await client.post(
        f"/api/v1/samples/{pk}/approve-deletion", json={"platform_admin_self_approve": True}
    )
    assert response.status_code == 200, response.text

    results = await _results(client, run_id)
    assert gone not in json.dumps(results)
    assert [s["sample_id"] for s in results["samples"]] == [kept]
    assert (await client.get(f"{base}/multiqc")).status_code == 403
    for name in (f"{gone}.fastp.json", f"{gone}_R1.trimmed.fastq.gz"):
        assert (await client.get(f"{base}/outputs/fastp/{name}")).status_code == 403

    response = await client.post(
        f"/api/v1/samples/{pk}/vacuum-now", json={"justification": "erasure"}
    )
    assert response.status_code == 200, response.text

    report = (await client.get(f"/api/v1/samples/{pk}/deletion-report")).json()["data"]
    assert (report["content_erased"], report["run_outputs_not_found"]) == (True, [])
    assert not list((outdir / "fastp").glob(f"{gone}*"))
    assert (outdir / "fastp" / f"{kept}.fastp.json").is_file()
    assert not (outdir / "multiqc").exists()  # it aggregated the erased sample
    assert not Path(run["work_dir"]).exists()  # copies of every sample's reads
    # Loading again must not write the erased sample back.
    assert (await _retry(client, run_id)).status_code == 422
    assert gone not in json.dumps(await _results(client, run_id))


async def test_a_reload_does_not_write_results_for_a_deleted_sample(
    client, valid_human_sample, stub_nextflow
):
    kept = await _upload(client, valid_human_sample)
    gone = await _upload(client, valid_human_sample)
    run_id = await _launch(client, kept, gone, stub_drop_last=True)
    run = await _drive(client, run_id)
    assert run["status"] == "FAILED"
    _set_lifecycle(_pk(gone), "TOMBSTONED", False)
    _write_multiqc_data(run, kept, gone)

    assert (await _retry(client, run_id)).status_code == 200

    written = execute_query(
        "SELECT sample_id FROM pipeline_results WHERE run_id = :r", {"r": run_id}
    )
    assert [r["sample_id"] for r in written] == [kept]


async def _tombstone(client, pk: int) -> None:
    response = await client.post(f"/api/v1/samples/{pk}/request-deletion", json={"reason": "r"})
    assert response.status_code == 200, response.text
    response = await client.post(
        f"/api/v1/samples/{pk}/approve-deletion", json={"platform_admin_self_approve": True}
    )
    assert response.status_code == 200, response.text


async def _vacuum(client, pk: int):
    return await client.post(f"/api/v1/samples/{pk}/vacuum-now", json={"justification": "erasure"})


async def _deletion_report(client, pk: int) -> dict:
    return (await client.get(f"/api/v1/samples/{pk}/deletion-report")).json()["data"]


async def test_a_sample_in_a_run_cannot_be_renamed(client, valid_human_sample, stub_nextflow):
    """Output files, result rows and erasure are all found by the sample's name."""
    used = await _upload(client, valid_human_sample)
    unused = await _upload(client, valid_human_sample)
    await _launch(client, used)
    pk = _pk(used)

    response = await client.patch(f"/api/v1/samples/{pk}", json={"sample_id": f"{used}-b"})

    assert response.status_code == 409, response.text
    assert _pk(used) == pk
    assert (await client.patch(f"/api/v1/samples/{pk}", json={"comments": "c"})).status_code == 200
    response = await client.patch(
        f"/api/v1/samples/{_pk(unused)}", json={"sample_id": f"{unused}-b"}
    )
    assert response.status_code == 200, response.text


async def test_vacuum_does_not_claim_outputs_it_could_not_find(
    client, valid_human_sample, stub_nextflow
):
    sample = await _upload(client, valid_human_sample)
    run_id = await _launch(client, sample)
    run = await _drive(client, run_id)
    pk = _pk(sample)
    outdir = Path(run["result_uri"])
    outdir.rename(outdir.with_name("moved-away"))  # as an unmounted or moved disk would

    await _tombstone(client, pk)
    assert (await _vacuum(client, pk)).status_code == 200

    report = await _deletion_report(client, pk)
    assert report["content_erased"] is False
    assert report["run_outputs_not_found"] == [run_id]


async def test_vacuum_waits_while_a_process_still_writes_the_run(
    client, valid_human_sample, stub_nextflow
):
    sample = await _upload(client, valid_human_sample)
    run_id = await _launch(client, sample)
    run = await _drive(client, run_id)
    pk = _pk(sample)
    reads = Path(run["result_uri"]) / "fastp" / f"{sample}_R1.trimmed.fastq.gz"
    await _tombstone(client, pk)
    held = local_runner._lock(Path(run["work_dir"]).parent)  # as a live child holds it

    try:
        response = await _vacuum(client, pk)
    finally:
        held.close()

    assert response.status_code == 409, response.text
    assert reads.is_file()
    assert (await _deletion_report(client, pk))["deletion_status"] == "TOMBSTONED"
    assert (await _vacuum(client, pk)).status_code == 200
    assert not reads.exists()


async def _run_awaiting_load(client, metadata) -> tuple[str, str, dict]:
    """A RUNNING run of two samples whose outputs are ready to load."""
    kept = await _upload(client, metadata)
    gone = await _upload(client, metadata)
    run_id = await _launch(client, kept, gone, stub_drop_last=True)
    run = await _drive(client, run_id)
    _write_multiqc_data(run, kept, gone)
    execute_write("UPDATE pipeline_runs SET status = 'RUNNING' WHERE run_id = :r", {"r": run_id})
    response = await client.post(
        f"/api/v1/samples/{_pk(gone)}/request-deletion", json={"reason": "r"}
    )
    assert response.status_code == 200, response.text
    return run_id, gone, execute_query("SELECT * FROM samples WHERE sample_id = :s", {"s": gone})[0]


def _in_thread(target) -> tuple[threading.Thread, list]:
    errors: list = []

    def run():
        try:
            target()
        except Exception as exc:  # noqa: BLE001 — reported by the test
            errors.append(exc)

    return threading.Thread(target=run), errors


async def test_a_deletion_during_a_load_seals_what_the_load_wrote(
    client, valid_human_sample, stub_nextflow, monkeypatch
):
    run_id, gone, sample = await _run_awaiting_load(client, valid_human_sample)
    admin = execute_query("SELECT * FROM users WHERE email = 'admin@example.org'")[0]

    def approve():
        with get_db() as db:
            deletion.approve_deletion(sample, admin, db, self_approve=True)

    deleting, errors = _in_thread(approve)
    parse = result_loading.parse_multiqc

    def parse_while_deleting(path):
        deleting.start()
        deleting.join(1.0)  # still waiting for the load if the sample is locked
        return parse(path)

    monkeypatch.setattr(result_loading, "parse_multiqc", parse_while_deleting)

    assert result_loading.load_run(run_id) is None
    deleting.join(10)

    assert not errors
    rows = execute_query(
        "SELECT sample_id, tombstoned FROM pipeline_results WHERE run_id = :r", {"r": run_id}
    )
    assert {r["sample_id"]: r["tombstoned"] for r in rows}[gone] is True


async def test_a_load_and_a_deletion_take_their_locks_in_the_same_order(
    client, valid_human_sample, stub_nextflow
):
    run_id, _, sample = await _run_awaiting_load(client, valid_human_sample)
    loading, errors = _in_thread(lambda: errors.append(result_loading.load_run(run_id)))

    with get_db() as db:  # a tombstone: the sample first, then its runs
        execute_write(
            "UPDATE samples SET deletion_status = 'TOMBSTONED', tombstoned_at = NOW() "
            "WHERE id = :id RETURNING id",
            {"id": sample["id"]},
            conn=db,
        )
        loading.start()
        loading.join(1.0)
        execute_write(
            "UPDATE pipeline_runs SET status = 'CANCELLED' WHERE run_id = :r RETURNING id",
            {"r": run_id},
            conn=db,
        )
    loading.join(10)

    assert errors == [None]
    status = execute_query("SELECT status FROM pipeline_runs WHERE run_id = :r", {"r": run_id})
    assert status[0]["status"] == "CANCELLED"
    assert not execute_query("SELECT 1 FROM pipeline_results WHERE run_id = :r", {"r": run_id})


def _move_outputs_away(run: dict) -> None:
    outdir = Path(run["result_uri"])
    outdir.rename(outdir.with_name("moved-away"))


async def test_vacuum_does_not_claim_the_outputs_of_a_load_failure(
    client, valid_human_sample, stub_nextflow
):
    sample = await _upload(client, valid_human_sample)
    run_id = await _launch(client, sample, stub_drop_last=True)
    run = await _drive(client, run_id)
    assert run["status"] == "FAILED"
    pk = _pk(sample)
    _move_outputs_away(run)

    await _tombstone(client, pk)
    assert (await _vacuum(client, pk)).status_code == 200

    report = await _deletion_report(client, pk)
    assert report["content_erased"] is False
    assert report["run_outputs_not_found"] == [run_id]


async def test_vacuum_does_not_claim_the_outputs_of_a_cancelled_run(
    client, valid_human_sample, stub_nextflow, local_dirs
):
    sample = await _upload(client, valid_human_sample)
    finish = local_dirs / "finish"
    run_id = await _launch(client, sample, stub_wait_for=str(finish))
    local_runner.run_local_queue()  # starts it
    pk = _pk(sample)
    await _tombstone(client, pk)  # cancels the run; its process carries on
    finish.touch()
    assert local_runner._child is not None
    local_runner._child[1].wait(30)
    local_runner.run_local_queue()  # releases the run's lock
    run = (await client.get(f"/api/v1/pipelines/{run_id}")).json()["data"]
    assert run["status"] == "CANCELLED"
    _move_outputs_away(run)

    assert (await _vacuum(client, pk)).status_code == 200

    report = await _deletion_report(client, pk)
    assert report["content_erased"] is False
    assert report["run_outputs_not_found"] == [run_id]


async def test_vacuum_has_nothing_to_account_for_when_a_run_never_started(
    client, valid_human_sample, stub_nextflow
):
    sample = await _upload(client, valid_human_sample)
    await _launch(client, sample)
    pk = _pk(sample)

    await _tombstone(client, pk)
    assert (await _vacuum(client, pk)).status_code == 200

    report = await _deletion_report(client, pk)
    assert (report["content_erased"], report["run_outputs_not_found"]) == (True, [])
