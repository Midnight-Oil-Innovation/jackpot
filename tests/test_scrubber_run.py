"""Ticket #468 — human-read removal is a real run, and only it marks reads clean.

Seam: the HTTP API plus ``run_local_queue``, with a stub ``nextflow`` writing
the scrubber's output layout. The last test is opt-in and removes a real human
spike; it needs the human reference installed:

    uv run jackpot refdata fetch human-t2t-hla-argos985
    uv run pytest -m real_nextflow tests/test_scrubber_run.py --no-cov

``JACKPOT_REFERENCE_DATA_DIR`` names another reference directory.
"""

# ruff: noqa: F811 — the fixtures imported below are used as arguments
from __future__ import annotations

import gzip
import hashlib
import io
import itertools
import json
import os
import random
import shutil
import sys
import tempfile
import time
import urllib.request
import uuid
from collections.abc import Callable
from pathlib import Path
from unittest.mock import MagicMock

import jackpot_refdata
import pytest
from botocore.exceptions import ClientError
from google.api_core.exceptions import Forbidden
from test_local_pipeline_runner import (  # noqa: F401
    FIXTURE,
    R1,
    R2,
    REPO_ROOT,
    _clean_local_runs,
    _drive,
    _launch,
    _received,
    _run,
    _upload,
    _use_local_dirs,
    local_dirs,
)
from test_run_results import _tombstone

from backend import deletion, jobs, local_runner
from backend.config import get_settings
from backend.database import execute_query, execute_write, get_db
from backend.storage import StorageError
from backend.storage.base import StorageBackend
from backend.storage.factory import clear_cache, get_storage_backend
from backend.storage.gcs import GCSStorageBackend
from backend.storage.local import LocalFSStorageBackend
from backend.storage.s3 import S3StorageBackend
from backend.storage.settings import JackpotBucket, get_bucket_name

# The human spike: the first 50,000 read pairs of public run ERR4279204 (Coriell
# HG03743, 1000 Genomes, open access), renamed HUMANSPIKE_<n>. Fetched rather
# than committed: it is 8 MB of one person's reads. The digests are of the
# renamed, uncompressed FASTQ.
SPIKE_URL = "https://ftp.sra.ebi.ac.uk/vol1/fastq/ERR427/004/ERR4279204/ERR4279204_{}.fastq.gz"
SPIKE_PAIRS = 50_000
SPIKE_SHA256 = dict(
    enumerate(
        (
            "2fe4ad74d1bbe4afc0e52cb4d191eeb2"  # pragma: allowlist secret
            "6326aafec0ceaf5bb5cafc3183f3b756",  # pragma: allowlist secret
            "7f53284ca8f596284e7b40e876c43453"  # pragma: allowlist secret
            "554f9f930fa53b300991c344f9aee360",  # pragma: allowlist secret
        ),
        start=1,
    )
)
INDEX = "human-t2t-hla-argos985"

STUB_NEXTFLOW = f"""#!{sys.executable}
import csv, gzip, json, sys
from pathlib import Path

args = sys.argv[1:]
value = lambda flag: args[args.index(flag) + 1]
params = json.loads(Path(value("-params-file")).read_text())
with open(params["input"], newline="") as handle:
    rows = list(csv.DictReader(handle))
outdir = Path(params["outdir"])
(outdir / "scrub").mkdir(parents=True)
for row in rows:
    name = row["sample"]
    paired = bool(row["fastq_2"])
    for suffix in ("_R1", "_R2") if paired else (".single",):
        with gzip.open(outdir / "scrub" / f"{{name}}{{suffix}}.clean.fastq.gz", "wt") as out:
            out.write(f"@{{name}}{{suffix}}\\nACGT\\n+\\nIIII\\n")
    # Hostile's log for 10 pairs, or 20 unpaired reads: it counts reads. Long
    # reads go through both aligners, one after the other, and log twice.
    runs = [("bowtie2", 20, 14)]
    if row.get("read_type") == "long_read":
        runs = [("minimap2", 20, 16), ("bowtie2", 16, 14)]
    logs = []
    for aligner, reads_in, reads_out in runs[: params.get("stub_runs", 2)]:
        log = dict(version="2.0.2", aligner=aligner, index="{INDEX}", options=[],
                   reads_in=reads_in, reads_out=reads_out, reads_removed=reads_in - reads_out)
        log.update(params.get("stub_counts", {{}}))
        logs.append(log)
    if not params.get("stub_no_counts"):
        (outdir / "scrub" / f"{{name}}.scrub.json").write_text(json.dumps(logs))
(outdir / "received.json").write_text(json.dumps(
    {{"argv": args, "params": params, "samples": rows}}))
sys.exit(int(params.get("stub_exit", 0)))
"""


@pytest.fixture
def stub_nextflow(local_dirs, monkeypatch):
    bin_dir = local_dirs / "bin"
    bin_dir.mkdir()
    stub = bin_dir / "nextflow"
    stub.write_text(STUB_NEXTFLOW)
    stub.chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_dir), prepend=":")


def _catalog(pipeline: str, **rules) -> int:
    name = f"t468-{uuid.uuid4().hex[:8]}"
    return execute_write(
        "INSERT INTO pipeline_catalog (pipeline_name, pipeline_version, parser_version, "
        "pipeline_uri, compatibility_rules) VALUES (:n, '1', '1', :u, CAST(:r AS JSONB)) "
        "RETURNING id",
        {"n": name, "u": f"pipelines/nextflow/{pipeline}", "r": json.dumps(rules)},
    )[0]["id"]


@pytest.fixture
def catalog(_clean_local_runs):
    """Catalog rows for one test, removed with their runs."""
    made: list[int] = []

    def make(pipeline: str, **rules) -> int:
        made.append(_catalog(pipeline, **rules))
        return made[-1]

    yield make
    execute_write("DELETE FROM pipeline_runs WHERE pipeline_catalog_id = ANY(:ids)", {"ids": made})
    execute_write("DELETE FROM pipeline_catalog WHERE id = ANY(:ids)", {"ids": made})


def _pk(sample_id: str) -> int:
    return execute_query("SELECT id FROM samples WHERE sample_id = :s", {"s": sample_id})[0]["id"]


async def _sample(client, sample_id: str) -> dict:
    response = await client.get(f"/api/v1/samples/{_pk(sample_id)}")
    assert response.status_code == 200, response.text
    return response.json()["data"]


async def _results(client, run_id: str) -> dict:
    response = await client.get(f"/api/v1/pipelines/{run_id}/results")
    assert response.status_code == 200, response.text
    return response.json()["data"]


async def test_a_successful_scrubber_run_marks_the_sample_and_records_the_counts(
    client, valid_human_sample, stub_nextflow, catalog
):
    sample_id = await _upload(client, valid_human_sample)
    assert (await _sample(client, sample_id))["scrub_status"] == "PENDING"
    run_id = await _launch(client, sample_id, pipeline_id=catalog("scrubber"))

    run = await _drive(client, run_id)

    assert run["status"] == "COMPLETED", run["log_tail"]
    sample = await _sample(client, sample_id)
    assert sample["scrub_status"] == "COMPLETE"
    clean = f"file://{Path(run['result_uri']).resolve()}/scrub/{sample_id}_"
    assert {f["read_direction"]: f["uri"] for f in sample["files"]} == {
        "R1": f"{clean}R1.clean.fastq.gz",
        "R2": f"{clean}R2.clean.fastq.gz",
    }
    assert {f["scrub_status"] for f in sample["files"]} == {"COMPLETE"}
    assert sample["fastq_r1_uri"] == f"{clean}R1.clean.fastq.gz"
    [result] = (await _results(client, run_id))["samples"]
    assert result["metrics"]["scrub"] == {
        "read_pairs_in": 10,
        "read_pairs_out": 7,
        "read_pairs_removed": 3,
        "tool": "hostile",
        "tool_version": "2.0.2",
        "aligner": "bowtie2",
        "reference": INDEX,
    }


async def test_loading_a_scrubber_run_again_changes_nothing(
    client, valid_human_sample, stub_nextflow, catalog
):
    sample_id = await _upload(client, valid_human_sample)
    run_id = await _launch(client, sample_id, pipeline_id=catalog("scrubber"))
    await _drive(client, run_id)
    before = await _sample(client, sample_id)

    response = await client.post(f"/api/v1/pipelines/{run_id}/load")

    assert response.status_code == 200, response.text
    assert await _sample(client, sample_id) == before


@pytest.mark.parametrize(
    "parameters",
    [
        {"stub_exit": 3},
        {"stub_no_counts": True},
        {"stub_counts": {"reads_removed": 8}},  # 14 + 8 != 20
        {"stub_counts": {"reads_removed": "6"}},
        {"stub_counts": {"reads_out": 13, "reads_removed": 7}},  # half a pair
    ],
)
async def test_an_unsuccessful_scrubber_run_leaves_the_sample_unscrubbed(
    client, valid_human_sample, stub_nextflow, catalog, parameters
):
    sample_id = await _upload(client, valid_human_sample)
    before = await _sample(client, sample_id)
    run_id = await _launch(client, sample_id, pipeline_id=catalog("scrubber"), **parameters)

    run = await _drive(client, run_id)

    assert run["status"] == "FAILED"
    assert await _sample(client, sample_id) == before
    assert before["scrub_status"] == "PENDING"


async def test_only_the_scrubber_pipeline_marks_reads_clean(
    client, valid_human_sample, stub_nextflow, catalog
):
    """A catalog row's name is the registrant's choice; what ran is what counts."""
    sample_id = await _upload(client, valid_human_sample)
    pipeline_id = catalog("plumbing")
    execute_write(
        "UPDATE pipeline_catalog SET pipeline_name = :n WHERE id = :id",
        {"n": f"jackpot-scrubber-{pipeline_id}", "id": pipeline_id},
    )
    run_id = await _launch(client, sample_id, pipeline_id=pipeline_id)

    await _drive(client, run_id)  # the stub wrote scrubber outputs all the same

    assert (await _sample(client, sample_id))["scrub_status"] == "PENDING"


async def test_reads_added_after_the_run_took_them_are_not_marked_clean(
    client, valid_human_sample, stub_nextflow, catalog
):
    sample_id = await _upload(client, valid_human_sample)
    run_id = await _launch(client, sample_id, pipeline_id=catalog("scrubber"), stub_no_counts=True)
    run = await _drive(client, run_id)
    execute_write(
        "INSERT INTO sample_files (sample_id_fk, uri, filename, file_type, read_direction) "
        "VALUES (:s, :u, 'late.fastq.gz', 'FASTQ', 'UNPAIRED')",
        {"s": _pk(sample_id), "u": f"file:///srv/late/{sample_id}.fastq.gz"},
    )
    counts = '[{"reads_in": 2, "reads_out": 2, "reads_removed": 0, '
    counts += '"version": "2.0.2", "aligner": "bowtie2"}]'
    (Path(run["result_uri"]) / "scrub" / f"{sample_id}.scrub.json").write_text(counts)

    response = await client.post(f"/api/v1/pipelines/{run_id}/load")

    assert response.status_code == 422, response.text
    assert "changed since" in response.json()["error"]["message"]
    assert (await _sample(client, sample_id))["scrub_status"] == "PENDING"


@pytest.mark.parametrize("event", ["workflow.started", "workflow.complete", "process.failed"])
async def test_a_weblog_event_cannot_move_a_local_run(
    client, valid_human_sample, stub_nextflow, catalog, event
):
    """The launcher holds the run's token; only the runner saw what nextflow did."""
    sample_id = await _upload(client, valid_human_sample)
    run_id = await _launch(client, sample_id, pipeline_id=catalog("scrubber"), stub_exit=3)
    failed = await _drive(client, run_id)
    token = execute_query(
        "SELECT pipeline_token FROM pipeline_runs WHERE run_id = :r", {"r": run_id}
    )[0]["pipeline_token"]

    response = await client.post(
        "/api/v1/pipelines/events",
        json={"event": event, "runId": run_id, "workflow": {"success": True}},
        headers={"X-Pipeline-Token": token},
    )

    assert response.status_code == 409, response.text
    assert await _run(client, run_id) == failed
    assert (await _sample(client, sample_id))["scrub_status"] == "PENDING"


async def test_a_pipeline_that_requires_scrubbed_reads_waits_for_the_scrubber(
    client, valid_human_sample, stub_nextflow, catalog
):
    sample_id = await _upload(client, valid_human_sample)
    downstream = catalog("plumbing", required_scrub=True)
    launch = {"pipeline_id": downstream, "sample_ids": [sample_id], "project_id": 1}

    refused = await client.post("/api/v1/pipelines/launch", json=launch)

    assert refused.status_code == 422, refused.text
    assert refused.json()["error"]["code"] == "INCOMPATIBLE_SAMPLES"

    scrub = await _launch(client, sample_id, pipeline_id=catalog("scrubber"))
    await _drive(client, scrub)
    run_id = await _launch(client, sample_id, pipeline_id=downstream)
    run = await _drive(client, run_id)

    [row] = _received(run)["samples"]
    assert row["fastq_1"].endswith(f"/scrub/{sample_id}_R1.clean.fastq.gz")
    assert row["fastq_2"].endswith(f"/scrub/{sample_id}_R2.clean.fastq.gz")


async def test_a_launch_parameter_cannot_choose_the_reference(
    client, valid_human_sample, stub_nextflow, catalog, local_dirs
):
    """An empty index would remove nothing and still pass for a scrub."""
    sample_id = await _upload(client, valid_human_sample)
    run_id = await _launch(
        client, sample_id, pipeline_id=catalog("scrubber"), hostile_index=str(local_dirs / "mine")
    )

    run = await _drive(client, run_id)

    expected = Path(get_settings().reference_data_dir).expanduser().resolve() / INDEX
    assert _received(run)["params"]["hostile_index"] == str(expected)


async def test_launch_is_refused_until_the_human_reference_is_installed(
    client, valid_human_sample, stub_nextflow, catalog, local_dirs, monkeypatch
):
    monkeypatch.setenv("JACKPOT_REFERENCE_DATA_DIR", str(local_dirs / "refdata"))
    get_settings.cache_clear()
    sample_id = await _upload(client, valid_human_sample)
    pipeline_id = catalog("scrubber", required_databases=[INDEX])

    response = await client.post(
        "/api/v1/pipelines/launch",
        json={"pipeline_id": pipeline_id, "sample_ids": [sample_id], "project_id": 1},
    )

    assert response.status_code == 400, response.text
    assert f"fetch {INDEX}" in response.json()["error"]["message"]


def _install_index(directory: Path) -> Path:
    directory.mkdir(parents=True)
    for name in jackpot_refdata.CATALOG[INDEX].files:  # presence is all a launch checks
        (directory / name).touch()
    return directory


async def test_the_shipped_catalog_row_runs_the_scrubber(
    client, valid_human_sample, stub_nextflow, local_dirs, monkeypatch
):
    installed = _install_index(local_dirs / "refdata" / INDEX)
    monkeypatch.setenv("JACKPOT_REFERENCE_DATA_DIR", str(installed.parent))
    get_settings.cache_clear()
    [row] = execute_query(
        "SELECT id FROM pipeline_catalog WHERE pipeline_name = 'jackpot-scrubber'"
    )
    sample_id = await _upload(client, valid_human_sample)

    run_id = await _launch(client, sample_id, pipeline_id=row["id"])
    run = await _drive(client, run_id)

    assert run["status"] == "COMPLETED", run["log_tail"]
    assert (await _sample(client, sample_id))["scrub_status"] == "COMPLETE"


async def test_hostile_cache_dir_names_where_the_index_is(
    client, valid_human_sample, stub_nextflow, catalog, local_dirs, monkeypatch
):
    cache = _install_index(local_dirs / "hostile-cache")
    monkeypatch.setenv("HOSTILE_CACHE_DIR", str(cache))
    sample_id = await _upload(client, valid_human_sample)
    pipeline_id = catalog("scrubber", required_databases=[INDEX])

    run_id = await _launch(client, sample_id, pipeline_id=pipeline_id)
    run = await _drive(client, run_id)

    assert run["status"] == "COMPLETED", run["log_tail"]
    assert _received(run)["params"]["hostile_index"] == str(cache.resolve())


async def test_vacuum_erases_the_scrubbed_reads_too(
    client, valid_human_sample, stub_nextflow, catalog
):
    sample_id = await _upload(client, valid_human_sample)
    run_id = await _launch(client, sample_id, pipeline_id=catalog("scrubber"))
    run = await _drive(client, run_id)
    pk = _pk(sample_id)
    scrubbed = sorted((Path(run["result_uri"]) / "scrub").iterdir())
    assert len(scrubbed) == 3

    await _tombstone(client, pk)
    response = await client.post(
        f"/api/v1/samples/{pk}/vacuum-now", json={"justification": "erasure"}
    )

    assert response.status_code == 200, response.text
    assert not any(path.exists() for path in scrubbed)
    report = (await client.get(f"/api/v1/samples/{pk}/deletion-report")).json()["data"]
    assert report["run_outputs_not_found"] == []


def _fastq(*lengths: int) -> bytes:
    """A gzipped FASTQ with one read of each length."""
    return gzip.compress(
        "".join(f"@r{n}\n{'A' * k}\n+\n{'I' * k}\n" for n, k in enumerate(lengths)).encode(),
        mtime=0,
    )


LONG_READS = _fastq(*[5000] * 7, 200)
SHORT_READS = _fastq(*[150] * 8)


async def _single(client, metadata: dict, platform: str, content: bytes | None = None) -> str:
    """Upload a sample that is one read file, long reads if the platform makes them."""
    if content is None:
        content = LONG_READS if platform in ("Oxford_Nanopore", "PacBio") else SHORT_READS
    sample_id = f"T468-{uuid.uuid4().hex[:8]}"
    metadata = {k: v for k, v in metadata.items() if k != "fastq_r1_uri"}
    metadata |= {"sample_id": sample_id, "sequencing_platform": platform}
    response = await client.post(
        "/api/v1/ingest/upload",
        data={"metadata": json.dumps(metadata)},
        files={"fastq_r1": (f"{sample_id}.fastq.gz", content)},
    )
    assert response.status_code == 201, response.text
    return sample_id


async def _pair(client, metadata: dict, platform: str, r1: bytes, r2: bytes) -> str:
    sample_id = f"T468-{uuid.uuid4().hex[:8]}"
    metadata = {k: v for k, v in metadata.items() if k != "fastq_r1_uri"}
    metadata |= {"sample_id": sample_id, "sequencing_platform": platform}
    response = await client.post(
        "/api/v1/ingest/upload",
        data={"metadata": json.dumps(metadata)},
        files={
            "fastq_r1": (f"{sample_id}_R1.fastq.gz", r1),
            "fastq_r2": (f"{sample_id}_R2.fastq.gz", r2),
        },
    )
    assert response.status_code == 201, response.text
    return sample_id


async def test_long_reads_need_both_aligners_in_the_log(
    client, valid_human_sample, stub_nextflow, catalog
):
    """minimap2 alone leaves short human reads in a long-read file."""
    sample_id = await _single(client, valid_human_sample, "Oxford_Nanopore")
    run_id = await _launch(client, sample_id, pipeline_id=catalog("scrubber"), stub_runs=1)

    run = await _drive(client, run_id)

    assert run["status"] == "FAILED"
    assert "expected minimap2+bowtie2" in run["log_tail"]
    assert (await _sample(client, sample_id))["scrub_status"] == "PENDING"


async def _assert_scrub_refused(client, catalog, sample_id: str, reason: str) -> None:
    before = await _sample(client, sample_id)
    run_id = await _launch(client, sample_id, pipeline_id=catalog("scrubber"))

    run = await _drive(client, run_id)

    assert run["status"] == "FAILED"
    assert reason in run["log_tail"]
    assert await _sample(client, sample_id) == before
    assert before["scrub_status"] == "PENDING"


@pytest.mark.parametrize(
    "platform, content, reason",
    [
        ("Illumina", LONG_READS, "a read of 5000 bases"),
        ("Illumina", _fastq(*[150] * 50, 5000), "a read of 5000 bases"),
        ("Oxford_Nanopore", SHORT_READS, "no read is longer than 150 bases"),
    ],
    ids=[
        "long-declared-short",
        "one-long-among-short",
        "short-declared-long",
    ],
)
async def test_reads_that_contradict_the_platform_are_refused(
    client, valid_human_sample, stub_nextflow, catalog, platform, content, reason
):
    """The platform is the submitter's claim; it must not choose the aligner unchecked."""
    sample_id = await _single(client, valid_human_sample, platform, content)

    await _assert_scrub_refused(client, catalog, sample_id, reason)


@pytest.mark.parametrize(
    "platform, content, reason",
    [
        ("Oxford_Nanopore", LONG_READS, "a pair of long reads"),
        ("PacBio", SHORT_READS, "a pair of long reads"),
        ("Illumina", LONG_READS, "a read of 5000 bases"),
        ("Other", LONG_READS, "a read of 5000 bases"),
    ],
    ids=["ont-long", "pacbio-short-content", "long-declared-illumina", "long-declared-other"],
)
async def test_a_pair_of_long_reads_is_refused(
    client, valid_human_sample, stub_nextflow, catalog, platform, content, reason
):
    """A pair goes to bowtie2, which is not for long reads."""
    sample_id = await _pair(client, valid_human_sample, platform, SHORT_READS, content)

    await _assert_scrub_refused(client, catalog, sample_id, reason)


async def test_a_fastq_with_wrapped_lines_is_refused(
    client, valid_human_sample, stub_nextflow, catalog
):
    """Wrapping hides how long a read is. A registered file has not been through the
    upload's own format check."""
    sample_id = await _single(client, valid_human_sample, "Illumina")
    [file] = (await _sample(client, sample_id))["files"]
    Path(file["uri"].removeprefix("file://")).write_bytes(
        gzip.compress(b"@r\nACGT\nACGT\n+\nIIII\nIIII\n")
    )

    await _assert_scrub_refused(client, catalog, sample_id, "record 1:")


async def test_a_short_pair_from_another_platform_is_still_scrubbed(
    client, valid_human_sample, stub_nextflow, catalog
):
    sample_id = await _pair(client, valid_human_sample, "Other", SHORT_READS, SHORT_READS)
    run_id = await _launch(client, sample_id, pipeline_id=catalog("scrubber"))

    assert (await _drive(client, run_id))["status"] == "COMPLETED"


@pytest.mark.parametrize("paired", [True, False])
async def test_a_read_file_the_run_did_not_read_refuses_the_scrub(
    client, valid_human_sample, stub_nextflow, catalog, paired
):
    """Overwriting the column would leave unscrubbed reads that erasure cannot find."""
    if paired:
        sample_id = await _upload(client, valid_human_sample)
    else:
        sample_id = await _single(client, valid_human_sample, "Illumina")
    other = f"file:///srv/elsewhere/{sample_id}_R2.fastq.gz"
    execute_write(
        "UPDATE samples SET fastq_r2_uri = :u WHERE id = :id", {"u": other, "id": _pk(sample_id)}
    )

    await _assert_scrub_refused(client, catalog, sample_id, "the run did not read")


@pytest.mark.parametrize(
    "platform, read_type, aligners",
    [
        ("Oxford_Nanopore", "long_read", "minimap2+bowtie2"),
        ("PacBio", "long_read", "minimap2+bowtie2"),
        ("Illumina", "short_read", "bowtie2"),
    ],
)
async def test_a_single_file_sample_is_scrubbed(
    client, valid_human_sample, stub_nextflow, catalog, platform, read_type, aligners
):
    sample_id = await _single(client, valid_human_sample, platform)
    run_id = await _launch(client, sample_id, pipeline_id=catalog("scrubber"))

    run = await _drive(client, run_id)

    assert run["status"] == "COMPLETED", run["log_tail"]
    [row] = _received(run)["samples"]
    assert (row["fastq_2"], row["read_type"]) == ("", read_type)
    sample = await _sample(client, sample_id)
    clean = f"file://{Path(run['result_uri']).resolve()}/scrub/{sample_id}.single.clean.fastq.gz"
    assert sample["scrub_status"] == "COMPLETE"
    assert (sample["fastq_r1_uri"], sample["fastq_r2_uri"]) == (clean, None)
    [file] = sample["files"]
    assert (file["uri"], file["scrub_status"]) == (clean, "COMPLETE")
    [result] = (await _results(client, run_id))["samples"]
    assert result["metrics"]["scrub"] == {
        "reads_in": 20,
        "reads_out": 14,
        "reads_removed": 6,
        "tool": "hostile",
        "tool_version": "2.0.2",
        "aligner": aligners,
        "reference": INDEX,
    }

    # Loading again changes nothing, and erasure reaches the cleaned file.
    assert (await client.post(f"/api/v1/pipelines/{run_id}/load")).status_code == 200
    assert await _sample(client, sample_id) == sample
    pk = _pk(sample_id)
    await _tombstone(client, pk)
    response = await client.post(
        f"/api/v1/samples/{pk}/vacuum-now", json={"justification": "erasure"}
    )
    assert response.status_code == 200, response.text
    assert not Path(clean.removeprefix("file://")).exists()
    report = (await client.get(f"/api/v1/samples/{pk}/deletion-report")).json()["data"]
    assert report["run_outputs_not_found"] == []


async def test_a_single_file_of_unknown_read_length_is_refused(
    client, valid_human_sample, stub_nextflow, catalog
):
    """The wrong aligner would leave human reads behind and still say COMPLETE."""
    sample_id = await _single(client, valid_human_sample, "Other")
    run_id = await _launch(client, sample_id, pipeline_id=catalog("scrubber"))

    run = await _drive(client, run_id)

    assert run["status"] == "FAILED"
    assert "sequencing_platform" in run["log_tail"]
    assert (await _sample(client, sample_id))["scrub_status"] == "PENDING"


async def test_reads_beyond_the_pair_refuse_the_scrub(
    client, valid_human_sample, stub_nextflow, catalog
):
    """A hybrid sample's long reads would otherwise sit beside the cleaned pair."""
    sample_id = await _upload(client, valid_human_sample)
    execute_write(
        "INSERT INTO sample_files (sample_id_fk, uri, filename, file_type, read_direction) "
        "VALUES (:s, :u, 'long.fastq.gz', 'FASTQ', 'UNPAIRED')",
        {"s": _pk(sample_id), "u": f"file:///srv/long/{sample_id}.fastq.gz"},
    )
    run_id = await _launch(client, sample_id, pipeline_id=catalog("scrubber"))

    run = await _drive(client, run_id)

    assert run["status"] == "FAILED"
    assert "3 read files" in run["log_tail"]
    assert (await _sample(client, sample_id))["scrub_status"] == "PENDING"


async def test_other_pipelines_still_need_a_pair(
    client, valid_human_sample, stub_nextflow, catalog
):
    sample_id = await _single(client, valid_human_sample, "Oxford_Nanopore")
    run_id = await _launch(client, sample_id, pipeline_id=catalog("plumbing"))

    run = await _drive(client, run_id)

    assert run["status"] == "FAILED"
    assert "exactly one R" in run["log_tail"]


async def test_a_promoted_file_is_still_scrubbed(
    client, valid_human_sample, stub_nextflow, catalog, tmp_path
):
    """Promotion moves ``sample_files.uri`` and keeps the old one on the row, while the
    sample's own column goes on naming it: erasure can still find it there."""
    sample_id = await _upload(client, valid_human_sample)
    row = execute_query(
        "SELECT id, uri FROM sample_files WHERE sample_id_fk = :s AND read_direction = 'R1'",
        {"s": _pk(sample_id)},
    )[0]
    moved = tmp_path / "promoted_R1.fastq.gz"
    shutil.copy(row["uri"].removeprefix("file://"), moved)
    execute_write(
        "UPDATE sample_files SET uri = :new, original_uri = :old WHERE id = :id",
        {"new": f"file://{moved.resolve()}", "old": row["uri"], "id": row["id"]},
    )
    run_id = await _launch(client, sample_id, pipeline_id=catalog("scrubber"))

    run = await _drive(client, run_id)

    assert run["status"] == "COMPLETED", run["log_tail"]


def _stored_object(key: str) -> tuple[str, Callable[[], bool]]:
    """Put an object in the local bucket store; ``(gs:// URI, does it still exist)``."""
    backend = get_storage_backend(JackpotBucket.SEQUENCES)
    backend.upload(key, io.BytesIO(SHORT_READS))
    uri = f"gs://{get_bucket_name(JackpotBucket.SEQUENCES)}/{key}"
    return uri, lambda: backend.exists(key)


@pytest.mark.parametrize("shared", [False, True])
async def test_vacuum_erases_every_location_of_the_original_reads(
    client, valid_human_sample, stub_nextflow, catalog, shared
):
    """A promoted and deduplicated file keeps its other locations on its row; the scrub
    archives that row, and erasure has to reach all of them."""
    sample_id = await _upload(client, valid_human_sample)
    pk = _pk(sample_id)
    source, source_exists = _stored_object(f"incoming/{sample_id}_R1.fastq.gz")
    alias, alias_exists = _stored_object(f"mirror/{sample_id}_R1.fastq.gz")
    # As promotion to MANAGED leaves it: the row's uri has moved, the sample's
    # column and the row's original_uri still name the source.
    execute_write("UPDATE samples SET fastq_r1_uri = :u WHERE id = :id", {"u": source, "id": pk})
    execute_write(
        "UPDATE sample_files SET original_uri = :u, alternate_uris = ARRAY[CAST(:a AS TEXT)] "
        "WHERE sample_id_fk = :id AND read_direction = 'R1'",
        {"u": source, "a": alias, "id": pk},
    )
    if shared:
        other = await _upload(client, valid_human_sample)
        execute_write(
            "UPDATE sample_files SET original_uri = :u "
            "WHERE sample_id_fk = :id AND read_direction = 'R1'",
            {"u": source, "id": _pk(other)},
        )
    run = await _drive(client, await _launch(client, sample_id, pipeline_id=catalog("scrubber")))
    assert run["status"] == "COMPLETED", run["log_tail"]

    await _tombstone(client, pk)
    response = await client.post(
        f"/api/v1/samples/{pk}/vacuum-now", json={"justification": "erasure"}
    )

    assert response.status_code == 200, response.text
    assert (source_exists(), alias_exists()) == (shared, False)


def _long_read_row(sample_pk: int, uri: str) -> dict:
    return execute_write(
        "INSERT INTO sample_files (sample_id_fk, uri, filename, file_type, read_direction) "
        "VALUES (:s, :u, 'long.fastq.gz', 'FASTQ', 'LONG_READ') "
        "RETURNING id, uri, alternate_uris, sample_id_fk",
        {"s": sample_pk, "u": uri},
    )[0]


def _merge_by_content_hash(merged: dict, survivor: dict) -> None:
    """What the hash job does when two rows hold the same bytes."""
    with get_db() as db:
        assert jobs._reconcile_collision(merged, "f" * 64, survivor, db)


def _hard_delete_record(pk: int) -> dict:
    [audit] = execute_query(
        "SELECT metadata FROM audit_log WHERE action = 'HARD_DELETE_SAMPLE' "
        "AND resource_type = 'sample' AND resource_id = :id",
        {"id": str(pk)},
    )
    return audit["metadata"]


async def _vacuum(client, sample_pk: int) -> dict:
    """Erase the sample and return its deletion report."""
    await _tombstone(client, sample_pk)
    response = await client.post(
        f"/api/v1/samples/{sample_pk}/vacuum-now", json={"justification": "erasure"}
    )
    assert response.status_code == 200, response.text
    report = await client.get(f"/api/v1/samples/{sample_pk}/deletion-report")
    assert report.status_code == 200, report.text
    return report.json()["data"]


async def test_vacuum_leaves_a_location_merged_in_from_another_sample(
    client, valid_human_sample, stub_nextflow
):
    """The hash merge puts another sample's location on the survivor's row and keeps
    no record of whose it was. Deleting it would destroy that sample's reads."""
    mine, theirs = [await _upload(client, valid_human_sample) for _ in range(2)]
    pk = _pk(mine)
    my_uri, my_exists = _stored_object(f"long/{mine}.fastq.gz")
    my_original, original_exists = _stored_object(f"incoming/{mine}.fastq.gz")
    their_uri, their_exists = _stored_object(f"long/{theirs}.fastq.gz")
    survivor = _long_read_row(pk, my_uri)
    execute_write(
        "UPDATE sample_files SET original_uri = :u WHERE id = :id",
        {"u": my_original, "id": survivor["id"]},
    )
    _merge_by_content_hash(_long_read_row(_pk(theirs), their_uri), survivor)

    report = await _vacuum(client, pk)

    assert (my_exists(), original_exists(), their_exists()) == (False, False, True)
    assert (report["storage_not_proven_count"], report["content_erased"]) == (1, False)
    # The location may be another sample's, so only the audit trail names it.
    assert their_uri not in json.dumps(report)
    assert _hard_delete_record(pk)["storage_not_proven"] == [their_uri]


async def test_a_column_does_not_prove_a_merged_in_location_is_the_samples_own(
    client, valid_human_sample, stub_nextflow
):
    """A column can be written by the client, and its spelling need not match."""
    mine, theirs = [await _upload(client, valid_human_sample) for _ in range(2)]
    pk = _pk(mine)
    their_uri, their_exists = _stored_object(f"long/{theirs}.fastq.gz")
    survivor = _long_read_row(pk, _stored_object(f"long/{mine}.fastq.gz")[0])
    _merge_by_content_hash(_long_read_row(_pk(theirs), their_uri), survivor)
    execute_write(
        "UPDATE samples SET raw_fastq_uri = :u WHERE id = :id",
        {"u": their_uri.replace("gs://", "s3://"), "id": pk},
    )

    report = await _vacuum(client, pk)

    assert their_exists()
    assert report["content_erased"] is False


async def test_a_client_cannot_aim_vacuum_at_another_samples_object(
    client, valid_human_sample, stub_nextflow
):
    theirs = await _upload(client, valid_human_sample)
    their_uri, their_exists = _stored_object(f"long/{theirs}.fastq.gz")
    _long_read_row(_pk(theirs), their_uri)
    supplied = {"raw_fastq_uri": their_uri, "consensus_fasta_uri": their_uri}
    mine = await _upload(client, valid_human_sample | supplied)
    pk = _pk(mine)
    [row] = execute_query(
        "SELECT raw_fastq_uri, consensus_fasta_uri FROM samples WHERE id = :id", {"id": pk}
    )
    assert row == {"raw_fastq_uri": None, "consensus_fasta_uri": None}
    # A column written before ingest stopped taking it.
    execute_write(
        "UPDATE samples SET raw_fastq_uri = :u WHERE id = :id", {"u": their_uri, "id": pk}
    )

    report = await _vacuum(client, pk)

    assert their_exists()
    assert (report["storage_kept_shared_count"], report["content_erased"]) == (1, False)
    assert their_uri not in json.dumps(report)


async def test_bytes_still_there_are_never_attested_erased(
    client, valid_human_sample, stub_nextflow, monkeypatch
):
    """A failed delete leaves them; so does a retry that finds them shared by then."""
    sample_id = await _upload(client, valid_human_sample)
    pk = _pk(sample_id)
    uri, exists = _stored_object(f"long/{sample_id}.fastq.gz")
    _long_read_row(pk, uri)

    def refuse(bucket, key):
        raise StorageError("unavailable")

    with monkeypatch.context() as broken:
        broken.setattr(deletion, "delete_file", refuse)
        report = await _vacuum(client, pk)
    assert (report["storage_delete_retry_pending"], report["content_erased"]) == (True, False)

    other = await _upload(client, valid_human_sample)
    _long_read_row(_pk(other), uri.replace("gs://", "s3://"))
    with get_db() as db:
        assert deletion.retry_failed_storage_deletes(db) >= 1
    report = (await client.get(f"/api/v1/samples/{pk}/deletion-report")).json()["data"]

    assert exists()
    assert report["storage_delete_retry_pending"] is False
    assert (report["storage_kept_shared_count"], report["content_erased"]) == (1, False)


async def test_a_sample_whose_row_was_merged_away_is_not_attested_erased(
    client, valid_human_sample, stub_nextflow
):
    """The merge took the row that recorded where the sample's reads are."""
    mine, theirs = [await _upload(client, valid_human_sample) for _ in range(2)]
    pk = _pk(mine)
    my_uri, my_exists = _stored_object(f"long/{mine}.fastq.gz")
    survivor = _long_read_row(_pk(theirs), _stored_object(f"long/{theirs}.fastq.gz")[0])
    _merge_by_content_hash(_long_read_row(pk, my_uri), survivor)

    report = await _vacuum(client, pk)

    assert my_exists()
    assert (report["storage_merged_away_count"], report["content_erased"]) == (1, False)


def _drop_audit_keys(action: str, resource_id: str, *keys: str) -> None:
    """Make an audit row look as it did before those keys were recorded."""
    execute_write(
        "UPDATE audit_log SET metadata = metadata - CAST(:keys AS TEXT[]) "
        "WHERE action = :a AND resource_id = :r",
        {"keys": list(keys), "a": action, "r": resource_id},
    )


async def test_a_merge_that_recorded_no_owner_could_have_taken_this_samples_row(
    client, valid_human_sample, stub_nextflow
):
    """Unrecorded is not none. A merge made before the sample existed cannot be its."""
    earlier, theirs = [await _upload(client, valid_human_sample) for _ in range(2)]

    def legacy_merge() -> None:
        survivor = _long_read_row(_pk(theirs), _stored_object(f"long/{uuid.uuid4()}")[0])
        merged = _long_read_row(_pk(earlier), _stored_object(f"long/{uuid.uuid4()}")[0])
        _merge_by_content_hash(merged, survivor)
        _drop_audit_keys(
            "RECONCILE_SAMPLE_FILES_HASH_COLLISION", str(survivor["id"]), "merged_sample_id"
        )

    legacy_merge()
    older, newer = earlier, await _upload(client, valid_human_sample)
    before = await _vacuum(client, _pk(newer))
    after = await _vacuum(client, _pk(older))

    assert before["storage_merged_unattributed_count"] == 0
    assert after["storage_merged_unattributed_count"] >= 1
    assert after["content_erased"] is False


@pytest.mark.parametrize(
    "key", ["storage_kept_shared", "storage_skipped", "storage_unaccounted", "storage_retained"]
)
async def test_an_erasure_that_recorded_less_than_this_is_not_attested(
    client, valid_human_sample, stub_nextflow, key
):
    pk = _pk(await _upload(client, valid_human_sample))
    assert (await _vacuum(client, pk))["storage_unverified_delete_count"] == 0
    _drop_audit_keys("HARD_DELETE_SAMPLE", str(pk), key)

    report = (await client.get(f"/api/v1/samples/{pk}/deletion-report")).json()["data"]

    assert (report["storage_unverified_delete_count"], report["content_erased"]) == (1, False)


def _staged_file(key: str) -> tuple[str, Path]:
    """Put a file in managed local storage, as an upload does: ``(file:// URI, path)``."""
    backend = get_storage_backend(JackpotBucket.SEQUENCES)
    uri = backend.upload(key, io.BytesIO(SHORT_READS)).uri
    return uri, Path(uri.removeprefix("file://"))


async def test_vacuum_deletes_a_staged_local_file_and_records_what_it_cannot(
    client, valid_human_sample, stub_nextflow, tmp_path
):
    """#482. Skipped is not deleted."""
    sample_id = await _upload(client, valid_human_sample)
    pk = _pk(sample_id)
    staged_uri, staged = _staged_file(f"local/{sample_id}.fastq.gz")
    outside = tmp_path / "outside.fastq.gz"
    outside.write_bytes(SHORT_READS)
    escape = staged.with_name(f"{sample_id}-escape.fastq.gz")
    escape.symlink_to(outside)
    for uri in (staged_uri, f"file://{escape}", "https://example.org/reads.fastq.gz"):
        _long_read_row(pk, uri)

    report = await _vacuum(client, pk)

    assert (staged.exists(), outside.exists()) == (False, True)
    assert (report["storage_skipped_count"], report["content_erased"]) == (2, False)


@pytest.mark.parametrize("how", ["absent", "hardlinked"])
async def test_a_managed_file_vacuum_did_not_erase_is_not_attested_erased(
    client, valid_human_sample, stub_nextflow, tmp_path, how
):
    """#489. Something else moved it, or another name still holds its bytes."""
    pk = _pk(await _upload(client, valid_human_sample))
    uri, staged = _staged_file(f"local/{uuid.uuid4()}.fastq.gz")
    kept = tmp_path / "kept.fastq.gz"
    if how == "absent":
        staged.rename(kept)
    else:
        os.link(staged, kept)
    _long_read_row(pk, uri)

    report = await _vacuum(client, pk)

    assert (staged.exists(), kept.exists()) == (False, True)
    assert (report["storage_unaccounted_count"], report["content_erased"]) == (1, False)
    assert report["storage_delete_retry_pending"] is False
    record = _hard_delete_record(pk)
    assert record["storage_unaccounted"] == [uri]
    assert uri not in record["storage_deleted"]


async def test_a_bucket_object_already_absent_is_not_attested_erased(
    client, valid_human_sample, stub_nextflow
):
    """#489. Every bucket backend calls deleting a missing object a success."""
    pk = _pk(await _upload(client, valid_human_sample))
    uri, _ = _stored_object(f"long/{uuid.uuid4()}.fastq.gz")
    _long_read_row(pk, f"{uri}.never-written")

    report = await _vacuum(client, pk)

    assert (report["storage_unaccounted_count"], report["content_erased"]) == (1, False)


async def test_one_object_under_two_spellings_is_erased_once_and_attested(
    client, valid_human_sample, stub_nextflow
):
    """The second spelling is absent because this vacuum deleted the first."""
    pk = _pk(await _upload(client, valid_human_sample))
    uri, exists = _stored_object(f"long/{uuid.uuid4()}.fastq.gz")
    file_uri, staged = _staged_file(f"local/{uuid.uuid4()}.fastq.gz")
    spellings = {uri, uri.replace("gs://", "s3://"), file_uri, str(staged)}
    for spelling in spellings:
        _long_read_row(pk, spelling)

    report = await _vacuum(client, pk)

    assert (exists(), staged.exists()) == (False, False)
    assert (report["storage_unaccounted_count"], report["content_erased"]) == (0, True)
    assert spellings <= set(_hard_delete_record(pk)["storage_deleted"])


async def test_a_retry_that_finds_the_object_gone_does_not_attest_it_erased(
    client, valid_human_sample, stub_nextflow, monkeypatch
):
    pk = _pk(await _upload(client, valid_human_sample))
    uri, staged = _staged_file(f"local/{uuid.uuid4()}.fastq.gz")
    _long_read_row(pk, uri)
    with monkeypatch.context() as broken:
        broken.setattr(deletion, "_delete_storage_uri", lambda _: "failed")
        assert (await _vacuum(client, pk))["storage_delete_retry_pending"] is True
    staged.rename(staged.with_suffix(".moved"))

    with get_db() as db:
        deletion.retry_failed_storage_deletes(db)
    report = (await client.get(f"/api/v1/samples/{pk}/deletion-report")).json()["data"]

    assert report["storage_delete_retry_pending"] is False
    assert (report["storage_unaccounted_count"], report["content_erased"]) == (1, False)


def _backend_that_may_delete_but_not_look(kind: str) -> tuple[StorageBackend, MagicMock]:
    """A real bucket backend whose service answers 403 to the look: ``(backend, its delete)``."""
    if kind == "s3":
        s3 = S3StorageBackend("jackpot-sequences", "us-east-1", "key", "secret")
        s3._client = MagicMock()
        s3._client.head_object.side_effect = ClientError({"Error": {"Code": "403"}}, "HeadObject")
        return s3, s3._client.delete_object
    gcs = GCSStorageBackend("jackpot-sequences", "project", api_endpoint="http://127.0.0.1:1")
    gcs._bucket = MagicMock()
    gcs._client = MagicMock()
    blob = gcs._bucket.blob.return_value
    blob.exists.side_effect = Forbidden("no storage.objects.get")
    return gcs, blob.delete


@pytest.mark.parametrize("kind", ["s3", "gcs"])
async def test_a_denied_existence_check_does_not_stop_the_delete(
    client, valid_human_sample, stub_nextflow, monkeypatch, kind
):
    """Credentials may allow the delete and not the look. Erase, and claim nothing."""
    pk = _pk(await _upload(client, valid_human_sample))
    _long_read_row(pk, "gs://jackpot-sequences/long/denied.fastq.gz")
    backend, delete = _backend_that_may_delete_but_not_look(kind)
    monkeypatch.setattr("backend.storage._backend_for_bucket", lambda bucket: backend)

    report = await _vacuum(client, pk)

    delete.assert_called_once()
    assert report["storage_delete_retry_pending"] is False
    assert (report["storage_unaccounted_count"], report["content_erased"]) == (1, False)


@pytest.mark.parametrize("found", ["present", "already absent"])
async def test_an_object_its_bucket_still_keeps_is_not_attested_erased(
    client, valid_human_sample, stub_nextflow, monkeypatch, found
):
    """#503. Versioning and soft delete keep the bytes of a deleted object."""
    pk = _pk(await _upload(client, valid_human_sample))
    uri, exists = _stored_object(f"long/{uuid.uuid4()}.fastq.gz")
    if found == "already absent":
        uri += ".deleted-earlier"
    _long_read_row(pk, uri)
    monkeypatch.setattr(LocalFSStorageBackend, "is_recoverable", lambda self, key: True)

    report = await _vacuum(client, pk)

    assert exists() is (found == "already absent")
    assert report["content_erased"] is False
    assert (report["storage_retained_count"], report["storage_unaccounted_count"]) == (1, 0)
    assert report["storage_delete_retry_pending"] is False
    assert uri not in json.dumps(report)
    assert _hard_delete_record(pk)["storage_retained"] == [uri]


async def test_an_object_whose_versions_cannot_be_listed_is_not_attested_erased(
    client, valid_human_sample, stub_nextflow, monkeypatch
):
    pk = _pk(await _upload(client, valid_human_sample))
    uri, exists = _stored_object(f"long/{uuid.uuid4()}.fastq.gz")
    _long_read_row(pk, uri)

    def refuse(self, key):
        raise StorageError("no permission to list versions")

    monkeypatch.setattr(LocalFSStorageBackend, "is_recoverable", refuse)

    report = await _vacuum(client, pk)

    assert not exists()
    assert (report["storage_unaccounted_count"], report["content_erased"]) == (1, False)


async def test_a_retry_reports_an_object_its_bucket_still_keeps(
    client, valid_human_sample, stub_nextflow, monkeypatch
):
    pk = _pk(await _upload(client, valid_human_sample))
    uri, _ = _stored_object(f"long/{uuid.uuid4()}.fastq.gz")
    _long_read_row(pk, uri)
    with monkeypatch.context() as broken:
        broken.setattr(deletion, "_delete_storage_uri", lambda _: "failed")
        await _vacuum(client, pk)
    monkeypatch.setattr(LocalFSStorageBackend, "is_recoverable", lambda self, key: True)

    with get_db() as db:
        deletion.retry_failed_storage_deletes(db)
    report = (await client.get(f"/api/v1/samples/{pk}/deletion-report")).json()["data"]

    assert report["content_erased"] is False
    assert report["storage_retained_count"] == 1


@pytest.mark.parametrize("how", ["symlinked", "hardlinked"])
async def test_a_linked_run_output_no_row_names_is_not_attested_erased(
    client, valid_human_sample, stub_nextflow, catalog, tmp_path, how
):
    """#489. Only the run knows this file, so only the run can report it."""
    sample_id = await _upload(client, valid_human_sample)
    run = await _drive(client, await _launch(client, sample_id, pipeline_id=catalog("scrubber")))
    assert run["status"] == "COMPLETED", run["log_tail"]
    output = Path(run["result_uri"]) / "scrub" / f"{sample_id}.scrub.json"
    kept = tmp_path / "kept.json"
    if how == "hardlinked":
        os.link(output, kept)
    else:
        output.rename(kept)
        output.symlink_to(kept)

    report = await _vacuum(client, _pk(sample_id))

    assert (output.is_symlink() or output.exists(), kept.is_file()) == (False, True)
    assert report["run_outputs_not_found"] == [run["run_id"]]
    assert report["content_erased"] is False


@pytest.mark.parametrize("how", ["symlinked", "hardlinked", "moved"])
async def test_a_cleaned_read_in_managed_storage_that_left_its_bytes_is_not_attested(
    client, valid_human_sample, stub_nextflow, catalog, tmp_path, monkeypatch, how
):
    """#489. Inside managed storage, the storage delete meets the name vacuum just removed."""
    pk, clean = await _scrubbed(client, valid_human_sample, catalog)
    monkeypatch.setattr(get_settings(), "local_storage_root", str(tmp_path))
    kept = tmp_path / "kept.fastq.gz"
    if how == "hardlinked":
        os.link(clean[0], kept)
    else:
        clean[0].rename(kept)
        if how == "symlinked":
            clean[0].symlink_to(kept)

    report = await _vacuum(client, pk)

    assert kept.is_file()
    assert report["content_erased"] is False
    assert f"file://{clean[0]}" in _hard_delete_record(pk)["storage_unaccounted"]


async def test_vacuum_keeps_a_local_file_another_sample_names_differently(
    client, valid_human_sample, stub_nextflow
):
    mine, theirs = [await _upload(client, valid_human_sample) for _ in range(2)]
    uri, staged = _staged_file(f"local/{mine}.fastq.gz")
    alias = staged.with_name(f"{theirs}-alias.fastq.gz")
    alias.symlink_to(staged)
    _long_read_row(_pk(mine), uri)
    _long_read_row(_pk(theirs), str(alias))

    report = await _vacuum(client, _pk(mine))

    assert staged.exists()
    assert (report["storage_kept_shared_count"], report["content_erased"]) == (1, False)


async def test_a_column_naming_a_merged_in_location_refuses_the_scrub(
    client, valid_human_sample, stub_nextflow, catalog
):
    """Vacuum will not delete it, so the scrub must not drop the last pointer to it."""
    mine, theirs = [await _upload(client, valid_human_sample) for _ in range(2)]
    their_uri, _ = _stored_object(f"long/{theirs}.fastq.gz")
    survivor = execute_query(
        "SELECT id, uri, alternate_uris FROM sample_files "
        "WHERE sample_id_fk = :s AND read_direction = 'R2'",
        {"s": _pk(mine)},
    )[0]
    _merge_by_content_hash(_long_read_row(_pk(theirs), their_uri), survivor)
    execute_write(
        "UPDATE samples SET fastq_r2_uri = :u WHERE id = :id", {"u": their_uri, "id": _pk(mine)}
    )

    await _assert_scrub_refused(client, catalog, mine, "the run did not read")


@pytest.mark.parametrize(
    "limit, value, content, reason",
    [
        ("MAX_UPLOAD_DECOMPRESSED_BYTES", "1000", SHORT_READS, "more than 1000 bytes"),
        ("MAX_UPLOAD_READS", "5", SHORT_READS, "more than 5 reads"),
        # One record with no end, far past what a read can be.
        (
            "MAX_UPLOAD_COMPRESSION_RATIO",
            "30",
            gzip.compress(b"A" * 40_000_000, mtime=0),
            "expands",
        ),
    ],
    ids=["too-many-bytes", "too-many-reads", "bomb"],
)
async def test_the_read_check_is_bounded(
    client, valid_human_sample, stub_nextflow, catalog, monkeypatch, limit, value, content, reason
):
    """A registered file has passed no upload limit, and the runner reads all of it."""
    sample_id = await _single(client, valid_human_sample, "Illumina")
    [file] = (await _sample(client, sample_id))["files"]
    Path(file["uri"].removeprefix("file://")).write_bytes(content)
    monkeypatch.setenv(limit, value)
    get_settings.cache_clear()

    await _assert_scrub_refused(client, catalog, sample_id, reason)


async def test_reading_the_files_blocks_neither_the_queue_nor_shutdown(
    client, valid_human_sample, stub_nextflow, catalog, monkeypatch
):
    sample_id = await _single(client, valid_human_sample, "Illumina")
    real = local_runner.check_sequence_file
    held = []

    def check(*args, **kwargs):
        held.append(local_runner._mutex.locked())
        if not held[-1]:
            local_runner.shutdown()  # would deadlock if the mutex were held
        return real(*args, **kwargs)

    monkeypatch.setattr(local_runner, "check_sequence_file", check)
    run_id = await _launch(client, sample_id, pipeline_id=catalog("scrubber"))

    run = await _drive(client, run_id)

    assert held == [False]
    assert run["status"] == "FAILED"
    assert "shut down" in run["log_tail"]
    assert (await _sample(client, sample_id))["scrub_status"] == "PENDING"


def _human_spike(mate: int) -> bytes:
    """One mate of the spike as gzipped FASTQ, kept under ``work/`` between runs."""
    cached = REPO_ROOT / "work" / "fixtures" / f"ERR4279204_50k_R{mate}.fastq.gz"
    if not cached.is_file():
        url = SPIKE_URL.format(mate)
        with (
            urllib.request.urlopen(url, timeout=120) as response,  # noqa: S310
            gzip.open(response, "rt") as handle,
        ):
            lines = list(itertools.islice(handle, 4 * SPIKE_PAIRS))
        lines[0::4] = [f"@HUMANSPIKE_{n}/{mate}\n" for n in range(1, SPIKE_PAIRS + 1)]
        lines[2::4] = ["+\n"] * SPIKE_PAIRS
        cached.parent.mkdir(parents=True, exist_ok=True)
        cached.write_bytes(gzip.compress("".join(lines).encode()))
    content = cached.read_bytes()
    assert hashlib.sha256(gzip.decompress(content)).hexdigest() == SPIKE_SHA256[mate]
    return content


def _names(path: str | Path) -> list[str]:
    """Read names of a gzipped FASTQ, without any mate suffix."""
    with gzip.open(path, "rt") as handle:
        return [line[1:].split()[0].split("/")[0] for i, line in enumerate(handle) if i % 4 == 0]


@pytest.mark.real_nextflow
async def test_real_scrubber_removes_the_human_spike(
    client, valid_human_sample, catalog, monkeypatch
):
    """1000 E. coli pairs plus 50,000 human ones: the human go, the E. coli stay."""
    reference = Path(
        os.environ.get("JACKPOT_REFERENCE_DATA_DIR", "~/.jackpot/refdata")
    ).expanduser()
    if not jackpot_refdata.is_installed(INDEX, reference):
        pytest.skip(f"run `jackpot refdata fetch {INDEX}` first")
    # Colima shares only $HOME with its containers, so tmp_path will not do.
    root = Path(tempfile.mkdtemp(prefix=".e2e-", dir=REPO_ROOT))
    try:
        _use_local_dirs(monkeypatch, root)
        monkeypatch.setenv("JACKPOT_REFERENCE_DATA_DIR", str(reference))
        get_settings.cache_clear()
        sample_id = f"SPIKE-{uuid.uuid4().hex[:8]}"
        metadata = {k: v for k, v in valid_human_sample.items() if k != "fastq_r1_uri"}
        mixed = {
            "fastq_r1": (R1, (FIXTURE / R1).read_bytes() + _human_spike(1)),
            "fastq_r2": (R2, (FIXTURE / R2).read_bytes() + _human_spike(2)),
        }
        response = await client.post(
            "/api/v1/ingest/upload",
            data={"metadata": json.dumps(metadata | {"sample_id": sample_id})},
            files=mixed,
        )
        assert response.status_code == 201, response.text
        pipeline_id = catalog("scrubber", required_databases=[INDEX])
        started = time.monotonic()
        run_id = await _launch(client, sample_id, pipeline_id=pipeline_id)

        run = await _drive(client, run_id, timeout=3600)

        print(f"scrubber run took {time.monotonic() - started:.0f}s")
        assert run["status"] == "COMPLETED", run["log_tail"]
        sample = await _sample(client, sample_id)
        assert sample["scrub_status"] == "COMPLETE"
        [result] = (await _results(client, run_id))["samples"]
        counts = result["metrics"]["scrub"]
        print(counts)
        for direction, carrier in (("R1", R1), ("R2", R2)):
            clean = Path(run["result_uri"]) / "scrub" / f"{sample_id}_{direction}.clean.fastq.gz"
            kept = _names(clean)
            human = {n for n in kept if n.startswith("HUMANSPIKE_")}
            ecoli = set(kept) - human
            print(f"{direction}: {len(human)} human pairs left, {1000 - len(ecoli)} E. coli lost")
            # Real reads: a few do not align to the reference at all.
            assert len(human) <= SPIKE_PAIRS // 200
            # And the rest of the sample survives: removing everything would not
            # pass. A short chance match can take a pair with it.
            assert ecoli <= set(_names(FIXTURE / carrier))
            assert len(ecoli) >= 990
            assert counts["read_pairs_out"] == len(kept) == len(human) + len(ecoli)
        assert counts["read_pairs_in"] == SPIKE_PAIRS + 1000
        assert counts["read_pairs_removed"] == counts["read_pairs_in"] - counts["read_pairs_out"]
    finally:
        clear_cache()
        shutil.rmtree(root, ignore_errors=True)


def _long_reads(reference: Path) -> bytes:
    """50 human and 50 bacterial reads of 5 kb with 3% substitutions, as gzipped FASTQ.

    Simulated from the human reference itself and the S. aureus contigs of the
    screening fixtures: an end-to-end check of the long-read path, not a measure
    of how much human sequence real long reads leave behind.
    """
    rng = random.Random(468)  # noqa: S311
    size, count = 5000, 50
    with gzip.open(reference, "rt") as handle:
        next(handle)
        # 10 Mb into the first chromosome, past the telomeric repeats.
        lines = itertools.islice(handle, 10_000_000 // 80, None)
        human = "".join(line.strip() for line in itertools.islice(lines, 2 * size * count // 40))
    with gzip.open(REPO_ROOT / "tests" / "fixtures" / "commec" / "contigs.fa.gz", "rt") as handle:
        contigs = ["".join(c.split("\n")[1:]) for c in handle.read().split(">")[1:]]
    bacterial = "".join(c for c in contigs if len(c) >= size)
    records = []
    for label, genome in (("HUMANSPIKE", human), ("BACT", bacterial)):
        for n in range(count):
            start = rng.randrange(len(genome) - size)
            read = "".join(
                rng.choice("ACGT") if rng.random() < 0.03 else base
                for base in genome[start : start + size].upper()
            )
            records.append(f"@{label}_{n}\n{read}\n+\n{'5' * size}\n")
    return gzip.compress("".join(records).encode())


@pytest.mark.real_nextflow
async def test_real_scrubber_takes_long_and_single_end_reads(
    client, valid_human_sample, catalog, monkeypatch
):
    reference = Path(
        os.environ.get("JACKPOT_REFERENCE_DATA_DIR", "~/.jackpot/refdata")
    ).expanduser()
    if not jackpot_refdata.is_installed(INDEX, reference):
        pytest.skip(f"run `jackpot refdata fetch {INDEX}` first")
    root = Path(tempfile.mkdtemp(prefix=".e2e-", dir=REPO_ROOT))
    try:
        _use_local_dirs(monkeypatch, root)
        monkeypatch.setenv("JACKPOT_REFERENCE_DATA_DIR", str(reference))
        get_settings.cache_clear()
        reads = {
            # Short human reads among the long ones: minimap2 misses some of these.
            "Oxford_Nanopore": _long_reads(reference / INDEX / f"{INDEX}.fa.gz")
            + gzip.compress(
                b"".join(gzip.decompress(_human_spike(1)).splitlines(keepends=True)[: 4 * 500])
            ),
            "Illumina": (FIXTURE / R1).read_bytes() + _human_spike(1),
        }
        ids = {}
        for platform, content in reads.items():
            sample_id = f"SINGLE-{uuid.uuid4().hex[:8]}"
            metadata = {k: v for k, v in valid_human_sample.items() if k != "fastq_r1_uri"}
            metadata |= {"sample_id": sample_id, "sequencing_platform": platform}
            response = await client.post(
                "/api/v1/ingest/upload",
                data={"metadata": json.dumps(metadata)},
                files={"fastq_r1": (f"{sample_id}.fastq.gz", content)},
            )
            assert response.status_code == 201, response.text
            ids[platform] = sample_id
        pipeline_id = catalog("scrubber", required_databases=[INDEX])
        started = time.monotonic()
        run_id = await _launch(client, *ids.values(), pipeline_id=pipeline_id)

        # The first long read on a machine also builds the minimap2 index.
        run = await _drive(client, run_id, timeout=3600)

        print(f"scrubber run took {time.monotonic() - started:.0f}s")
        assert run["status"] == "COMPLETED", run["log_tail"]
        results = (await _results(client, run_id))["samples"]
        counts = {r["sample_id"]: r["metrics"]["scrub"] for r in results}
        for platform, sample_id in ids.items():
            assert (await _sample(client, sample_id))["scrub_status"] == "COMPLETE"
            kept = _names(Path(run["result_uri"]) / "scrub" / f"{sample_id}.single.clean.fastq.gz")
            human = [n for n in kept if n.startswith("HUMANSPIKE_")]
            print(platform, counts[sample_id], f"{len(human)} human reads left")
            assert counts[sample_id]["reads_out"] == len(kept)
        assert counts[ids["Oxford_Nanopore"]]["aligner"] == "minimap2+bowtie2"
        assert counts[ids["Oxford_Nanopore"]]["reads_in"] == 600
        # The 50 bacterial reads, and the few short human ones bowtie2 also misses.
        assert 50 <= counts[ids["Oxford_Nanopore"]]["reads_out"] <= 55
        assert counts[ids["Illumina"]]["aligner"] == "bowtie2"
        assert counts[ids["Illumina"]]["reads_in"] == SPIKE_PAIRS + 1000
        assert counts[ids["Illumina"]]["reads_removed"] >= SPIKE_PAIRS * 99 // 100
    finally:
        clear_cache()
        shutil.rmtree(root, ignore_errors=True)


async def _scrubbed(client, metadata, catalog) -> tuple[int, list[Path]]:
    """A sample scrubbed here: ``(pk, the two cleaned files its rows now name)``."""
    sample_id = await _upload(client, metadata)
    run = await _drive(client, await _launch(client, sample_id, pipeline_id=catalog("scrubber")))
    assert run["status"] == "COMPLETED", run["log_tail"]
    scrub = Path(run["result_uri"]).resolve() / "scrub"
    return _pk(sample_id), [scrub / f"{sample_id}_R{n}.clean.fastq.gz" for n in (1, 2)]


async def test_cleaned_reads_that_vacuum_removed_from_the_run_are_attested_erased(
    client, valid_human_sample, stub_nextflow, catalog
):
    """They are outside managed storage; removing the run's outputs is what erased them."""
    pk, clean = await _scrubbed(client, valid_human_sample, catalog)

    report = await _vacuum(client, pk)

    assert not any(f.exists() for f in clean)
    assert (report["storage_skipped_count"], report["content_erased"]) == (0, True)
    assert {f"file://{f}" for f in clean} <= set(_hard_delete_record(pk)["storage_deleted"])


@pytest.mark.parametrize("how", ["symlinked", "hardlinked", "moved"])
async def test_a_cleaned_read_vacuum_did_not_see_go_is_not_attested_erased(
    client, valid_human_sample, stub_nextflow, catalog, tmp_path, how
):
    """The bytes are elsewhere: unlinking a link, or nothing, erases none of them."""
    pk, clean = await _scrubbed(client, valid_human_sample, catalog)
    kept = tmp_path / "kept.fastq.gz"
    if how == "hardlinked":
        os.link(clean[0], kept)
    else:
        clean[0].rename(kept)
        if how == "symlinked":
            clean[0].symlink_to(kept)
    _long_read_row(pk, f"file://{kept}")  # where the bytes are, if a link led there

    report = await _vacuum(client, pk)

    assert kept.is_file()
    assert report["content_erased"] is False
    # The other cleaned file did go; this one and where its bytes are did not.
    assert sorted(_hard_delete_record(pk)["storage_skipped"]) == sorted(
        [f"file://{clean[0]}", f"file://{kept}"]
    )


async def test_only_a_removed_run_output_is_deleted_beyond_managed_storage(
    client, valid_human_sample, stub_nextflow, catalog, tmp_path
):
    """Differential: what storage deletes alone would skip stays skipped, save the outputs."""
    pk, clean = await _scrubbed(client, valid_human_sample, catalog)
    outside = tmp_path / "outside.fastq.gz"
    outside.write_bytes(SHORT_READS)
    alias = tmp_path / "alias.fastq.gz"
    alias.symlink_to(clean[0])  # a second name for a removed file: its bytes are gone
    unproven = [
        f"file://{outside}",
        "https://example.org/reads.fastq.gz",
        f"file://{clean[0]}?v=1",
        f"file://elsewhere{clean[0]}",
        f"file://{clean[0]}.bak",
        f"file://{clean[0].parent}/never-written.fastq.gz",
    ]
    for uri in [*unproven, str(alias)]:
        _long_read_row(pk, uri)

    report = await _vacuum(client, pk)

    record = _hard_delete_record(pk)
    assert outside.is_file()
    assert sorted(record["storage_skipped"]) == sorted(unproven)
    assert (report["storage_skipped_count"], report["content_erased"]) == (len(unproven), False)
    # The oracle is what decided before: the storage delete, on the same disk state.
    before = deletion._delete_storage_uri
    widened = {u for u in record["storage_deleted"] if before(u) == "skipped"}
    assert widened == {str(alias), *(f"file://{f}" for f in clean)}
    assert {before(u) for u in record["storage_skipped"]} == {"skipped"}


async def test_a_removed_run_output_another_sample_names_is_still_not_attested(
    client, valid_human_sample, stub_nextflow, catalog
):
    pk, clean = await _scrubbed(client, valid_human_sample, catalog)
    other = await _upload(client, valid_human_sample)
    _long_read_row(_pk(other), str(clean[0]))  # the same file, spelled as a path

    report = await _vacuum(client, pk)

    assert (report["storage_kept_shared_count"], report["content_erased"]) == (1, False)
