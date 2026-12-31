"""Ticket #454 — launching an in-repo pipeline runs Nextflow on this machine.

Seam: the HTTP API plus the scheduler job that the lifespan registers
(``run_local_queue``; ASGITransport runs no lifespan, so the tests call it).
The ``nextflow`` executable is a stub on PATH that writes a canned output
directory. The last test is opt-in and runs the real one:

    uv run pytest -m real_nextflow tests/test_local_pipeline_runner.py --no-cov
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path

import pytest
from apscheduler.schedulers.asyncio import AsyncIOScheduler

import backend.main
from backend import local_runner
from backend.config import get_settings
from backend.database import execute_query, execute_write
from backend.log_poller import poll_cluster_run_logs
from backend.storage.factory import clear_cache

REPO_ROOT = Path(__file__).resolve().parents[1]
FIXTURE = REPO_ROOT / "pipelines" / "nextflow" / "plumbing" / "fixture"
R1 = "SRR2584863_R1.fastq.gz"
R2 = "SRR2584863_R2.fastq.gz"
# A real QUAST report, shared with the parser tests in pipelines/.
QUAST_REPORT = REPO_ROOT / "pipelines/tests/fixtures/bactopia/assembly/AZ-BACT-001/quast/report.tsv"
# Contigs and the commec result for them, from one real run (see fixtures/commec/README.md).
COMMEC_FIXTURES = REPO_ROOT / "tests" / "fixtures" / "commec"

# Real Kraken2 and Bracken reports on 20,000 read pairs of the isolate fixture.
ISOLATE_REPORTS = REPO_ROOT / "tests" / "fixtures" / "isolate"
KRAKEN2_REPORT = ISOLATE_REPORTS / "SRR7706409.kraken2.report.txt"
BRACKEN_REPORT = ISOLATE_REPORTS / "SRR7706409.bracken.report.txt"
# `mlst` 2.35.0 (scheme database 2025-12-29) and `amrfinder --plus` 4.2.7 (database
# 2026-10-29.1) run unmodified on NCBI's assembly GCA_003721195.1 of BioSample
# SAMN09847863, the isolate of pipelines/nextflow/isolate/fixture/fetch.sh.
ISOLATE_FIXTURES = REPO_ROOT / "tests/fixtures/isolate"

# Real Kraken2 and Bracken output for 250,000 pairs of a mock community
# (pipelines/nextflow/metagenomics/fixture, series "mock"), and the versions that
# printed.
METAGENOMICS = REPO_ROOT / "pipelines/tests/fixtures/metagenomics"

# Writes what it was handed into the output directory, so a test can read it
# back through the run's result_uri.
STUB_NEXTFLOW = f"""#!{sys.executable}
import csv, gzip, json, os, signal, sys, time
from pathlib import Path

args = sys.argv[1:]
value = lambda flag: args[args.index(flag) + 1]
params = json.loads(Path(value("-params-file")).read_text())
if params.get("stub_ignore_sigterm"):
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
print("N E X T F L O W (stub)", flush=True)
Path("stub.pid").write_text(str(os.getpid()))  # cwd is the run directory
while params.get("stub_wait_for") and not Path(params["stub_wait_for"]).exists():
    Path(".nextflow.log").write_text(
        "INFO nextflow.Session - Workflow completed\\n"
    )
    time.sleep(0.05)
if params.get("stub_fail"):
    print("ERROR ~ stub process blew up", file=sys.stderr)
    sys.exit(3)
outdir = Path(params["outdir"])
with open(params["input"], newline="") as handle:
    rows = list(csv.DictReader(handle))
(outdir / "multiqc" / "multiqc_data").mkdir(parents=True)
(outdir / "multiqc" / "multiqc_report.html").write_text(
    "<!doctype html><html><head></head><body>stub report</body></html>"
)
(outdir / "fastp").mkdir()
for row in rows:
    (outdir / "fastp" / (row["sample"] + ".fastp.json")).write_text("{{}}")
    for direction in ("R1", "R2"):
        name = row["sample"] + "_" + direction + ".trimmed.fastq.gz"
        (outdir / "fastp" / name).write_bytes(b"")
# The last sample is left out of the report when the test asks for it.
reported = rows[:-1] if params.get("stub_drop_last") else rows
(outdir / "multiqc" / "multiqc_data" / "multiqc_data.json").write_text(json.dumps(
    {{"report_general_stats_data": {{"fastp": {{
        row["sample"]: {{"before_filtering_total_reads": 2000.0, "pct_surviving": 83.1}}
        for row in reported
    }}}}}}
))
if Path(value("run")).name == "isolate":
    report = Path({str(QUAST_REPORT)!r}).read_text()
    # stub_commec names a canned commec result; its contigs are the ones it screened.
    canned = params.get("stub_commec")
    contigs = (
        Path({str(COMMEC_FIXTURES)!r}) / "contigs.fa.gz" if canned else None
    )
    fasta = gzip.open(contigs, "rt").read() if canned else ">contig00001\\nACGT\\n"
    for row in rows[:-1] if params.get("stub_drop_quast") else rows:
        sample = row["sample"]
        for tool, name, text in (
            ("shovill", sample + ".contigs.fa", fasta),
            ("quast", "report.tsv", report),
        ):
            (outdir / "assembly" / sample / tool).mkdir(parents=True)
            (outdir / "assembly" / sample / tool / name).write_text(text)
        if canned:
            (outdir / "screening" / sample).mkdir(parents=True)
            (outdir / "screening" / sample / (sample + ".commec.json")).write_text(
                Path(canned).read_text()
            )
    # Real tool output for NCBI's assembly of the fixture isolate.
    tools = (("mlst", "2.35.0", "2025-12-29"), ("amrfinderplus", "4.2.7", "2026-10-29.1"))
    for tool, version, database in tools:
        (outdir / tool).mkdir()
        for row in rows[:-1] if params.get("stub_drop_" + tool) else rows:
            sample = row["sample"]
            source = Path({str(ISOLATE_FIXTURES)!r}) / ("SAMN09847863." + tool + ".tsv")
            (outdir / tool / (sample + ".tsv")).write_text(source.read_text())
            (outdir / tool / (sample + ".versions.json")).write_text(json.dumps(
                {{"tool_version": "" if params.get("stub_blank_versions") else version,
                 "database_version": database}}
            ))
if Path(value("run")).name == "isolate":
    reports = {{
        "kraken2": Path({str(KRAKEN2_REPORT)!r}).read_text(),
        "bracken": params.get("stub_bracken_report")
        or Path({str(BRACKEN_REPORT)!r}).read_text(),
    }}
    for tool, text in reports.items():
        (outdir / tool).mkdir()
        for row in rows:
            if not params.get("stub_drop_" + tool):
                (outdir / tool / (row["sample"] + "_report.txt")).write_text(text)
if Path(value("run")).name == "metagenomics":
    import gzip
    fixture = Path({str(METAGENOMICS)!r})
    db = "kraken2-standard-8gb"
    for row in rows:
        sample = row["sample"]
        for tool, name, source in (
            ("kraken2", sample + "_" + db + ".kraken2.report.txt", "mock.kraken2.report.txt"),
            ("kraken2", sample + ".kraken2.version", "kraken2.version"),
            ("bracken", sample + "_" + db + ".bracken.tsv", "mock.bracken.tsv"),
            ("bracken", sample + ".bracken.version", "bracken.version"),
        ):
            if params.get("stub_drop_bracken") and row is rows[-1] and tool == "bracken":
                continue
            (outdir / tool).mkdir(exist_ok=True)
            (outdir / tool / name).write_text((fixture / source).read_text())
        # An Illumina read name, with the sample's library index at the end.
        with gzip.open(outdir / "fastp" / (sample + "_R1.trimmed.fastq.gz"), "wt") as handle:
            name = "@SRR1.1 A00850:354:H33MVDSXC:4:1101:2808:1000 1:N:0:ATCACG"
            handle.write(name + "\\nACGT\\n+\\nFFFF\\n")
(outdir / "received.json").write_text(json.dumps(
    {{"argv": args, "params": params, "samples": rows,
      "config": Path(value("-c")).read_text()}}
))
"""


@pytest.fixture(autouse=True)
def _clean_local_runs():
    def reset():
        if local_runner._child is not None:
            local_runner._child[1].kill()
            local_runner._child[1].wait()
            local_runner._child = None
        execute_write("DELETE FROM pipeline_runs WHERE launcher_type = 'local'")

    reset()
    yield
    reset()


def _use_local_dirs(monkeypatch, root: Path) -> None:
    monkeypatch.setenv("STORAGE_BACKEND", "local")
    monkeypatch.setenv("LOCAL_STORAGE_ROOT", str(root / "storage"))
    monkeypatch.setenv("JACKPOT_CRED_LOCAL_STORAGE_PRESIGN_SECRET", "p" * 32)
    monkeypatch.setenv("JACKPOT_WORK_DIR", str(root / "work"))
    get_settings.cache_clear()
    clear_cache()


@pytest.fixture
def local_dirs(monkeypatch, tmp_path):
    _use_local_dirs(monkeypatch, tmp_path)
    yield tmp_path
    clear_cache()


@pytest.fixture
def stub_nextflow(local_dirs, monkeypatch):
    bin_dir = local_dirs / "bin"
    bin_dir.mkdir()
    stub = bin_dir / "nextflow"
    stub.write_text(STUB_NEXTFLOW)
    stub.chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_dir), prepend=":")


async def _upload(client, metadata: dict, sample_id: str | None = None) -> str:
    sample_id = sample_id or f"PLUMB-{uuid.uuid4().hex[:8]}"
    metadata = {k: v for k, v in metadata.items() if k != "fastq_r1_uri"}
    response = await client.post(
        "/api/v1/ingest/upload",
        data={"metadata": json.dumps(metadata | {"sample_id": sample_id})},
        files={
            "fastq_r1": (R1, (FIXTURE / R1).read_bytes()),
            "fastq_r2": (R2, (FIXTURE / R2).read_bytes()),
        },
    )
    assert response.status_code == 201, response.text
    return sample_id


async def _launch(client, *sample_ids: str, pipeline_id: int | None = None, **parameters) -> str:
    if pipeline_id is None:
        pipeline_id = execute_query(
            "SELECT id FROM pipeline_catalog WHERE pipeline_name = 'jackpot-plumbing'"
        )[0]["id"]
    response = await client.post(
        "/api/v1/pipelines/launch",
        json={
            "pipeline_id": pipeline_id,
            "sample_ids": list(sample_ids),
            "project_id": 1,
            "parameters": parameters,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()["data"]["run_id"]


async def _run(client, run_id: str) -> dict:
    response = await client.get(f"/api/v1/pipelines/{run_id}")
    assert response.status_code == 200, response.text
    return response.json()["data"]


async def _drive(client, run_id: str, timeout: float = 30) -> dict:
    """Tick the scheduler job until the run is terminal."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        local_runner.run_local_queue()
        run = await _run(client, run_id)
        if run["status"] in ("COMPLETED", "FAILED"):
            return run
        time.sleep(0.1)
    raise AssertionError(f"run {run_id} never finished")


def _tick_in_a_process_that_exits(prelude: str = "") -> subprocess.Popen:
    """One scheduler tick in a separate process, which then dies without cleanup.

    That is an API that started a run and crashed: whatever it held is gone, and
    the run's child outlives it.
    """
    code = (
        "import os\nfrom backend import local_runner\n"
        f"{prelude}\nlocal_runner.run_local_queue()\nos._exit(0)"
    )
    env = os.environ | {"PYTHONPATH": os.pathsep.join(sys.path)}
    return subprocess.Popen([sys.executable, "-c", code], env=env)


async def _stub_pid(client, run_id: str) -> int:
    pid_file = Path((await _run(client, run_id))["work_dir"]).parent / "stub.pid"
    deadline = time.monotonic() + 10
    while not (pid_file.exists() and pid_file.read_text()):
        assert time.monotonic() < deadline
        time.sleep(0.05)
    return int(pid_file.read_text())


@pytest.fixture
def release(local_dirs):
    """Touch to let a waiting stub finish; touched on teardown so none lingers."""
    path = local_dirs / "release"
    yield path
    path.touch()


def _received(run: dict) -> dict:
    return json.loads((Path(run["result_uri"]) / "received.json").read_text())


async def test_launch_runs_nextflow_on_the_uploaded_reads(
    client, valid_human_sample, stub_nextflow
):
    sample_id = await _upload(client, valid_human_sample)
    run_id = await _launch(client, sample_id, min_length=40)
    assert (await _run(client, run_id))["status"] == "QUEUED"

    run = await _drive(client, run_id)

    assert run["status"] == "COMPLETED", run["log_tail"]
    assert run["completed_at"]
    received = _received(run)
    assert received["params"]["min_length"] == 40
    [row] = received["samples"]
    assert row["sample"] == sample_id
    assert Path(row["fastq_1"]).read_bytes() == (FIXTURE / R1).read_bytes()
    assert Path(row["fastq_2"]).read_bytes() == (FIXTURE / R2).read_bytes()


async def test_nonzero_exit_fails_the_run_and_keeps_the_log_tail(
    client, valid_human_sample, stub_nextflow
):
    sample_id = await _upload(client, valid_human_sample)
    run_id = await _launch(client, sample_id, stub_fail=True)

    run = await _drive(client, run_id)

    assert run["status"] == "FAILED"
    assert "exited with code 3" in run["log_tail"]
    assert "ERROR ~ stub process blew up" in run["log_tail"]


async def test_one_run_at_a_time_and_the_job_does_not_block(
    client, valid_human_sample, stub_nextflow, local_dirs
):
    release = local_dirs / "release"
    sample_id = await _upload(client, valid_human_sample)
    first = await _launch(client, sample_id, stub_wait_for=str(release))
    second = await _launch(client, sample_id)

    local_runner.run_local_queue()  # returns while the child is still running
    local_runner.run_local_queue()

    assert (await _run(client, first))["status"] == "RUNNING"
    assert (await _run(client, second))["status"] == "QUEUED"
    release.touch()
    assert (await _drive(client, first))["status"] == "COMPLETED"
    assert (await _drive(client, second))["status"] == "COMPLETED"


async def test_log_poller_leaves_local_runs_to_the_runner(
    client, valid_human_sample, stub_nextflow, local_dirs
):
    """The stub leaves a .nextflow.log saying the workflow completed."""
    release = local_dirs / "release"
    sample_id = await _upload(client, valid_human_sample)
    run_id = await _launch(client, sample_id, stub_wait_for=str(release))
    local_runner.run_local_queue()
    run_dir = Path((await _run(client, run_id))["work_dir"]).parent
    deadline = time.monotonic() + 10
    while not (run_dir / ".nextflow.log").exists():
        assert time.monotonic() < deadline
        time.sleep(0.05)

    poll_cluster_run_logs()

    assert (await _run(client, run_id))["status"] == "RUNNING"
    release.touch()
    await _drive(client, run_id)


async def test_parameters_are_data_and_cannot_redirect_input_or_output(
    client, valid_human_sample, stub_nextflow, local_dirs
):
    hostile = "'; touch pwned #\n}\nprocess.beforeScript = 'x'"
    sample_id = await _upload(client, valid_human_sample)
    run_id = await _launch(
        client, sample_id, title=hostile, outdir="/tmp/elsewhere", input="/etc/passwd"
    )

    run = await _drive(client, run_id)

    received = _received(run)  # found under the run's own result_uri
    assert received["params"]["title"] == hostile
    assert received["params"]["outdir"] == run["result_uri"]
    assert received["params"]["input"].endswith("samplesheet.csv")
    assert not any("pwned" in arg for arg in received["argv"])
    assert "pwned" not in received["config"]


@pytest.mark.parametrize("unsafe", ["x;$(id) {}", "_{}", "{}" + "x" * 256])
async def test_unsafe_sample_id_fails_the_run(client, valid_human_sample, stub_nextflow, unsafe):
    """Upload refuses such an id; a row written any other way still might carry one."""
    uploaded = await _upload(client, valid_human_sample)
    sample_id = unsafe.format(uploaded)
    execute_write(
        "UPDATE samples SET sample_id = :new WHERE sample_id = :old",
        {"new": sample_id, "old": uploaded},
    )
    run_id = await _launch(client, sample_id)

    run = await _drive(client, run_id)

    assert run["status"] == "FAILED"
    assert "may not start with '_' or '-'" in run["log_tail"]


async def test_missing_nextflow_fails_the_run(client, valid_human_sample, local_dirs, monkeypatch):
    monkeypatch.setenv("PATH", str(local_dirs))
    sample_id = await _upload(client, valid_human_sample)
    run_id = await _launch(client, sample_id)

    local_runner.run_local_queue()

    run = await _run(client, run_id)
    assert run["status"] == "FAILED"
    assert "nextflow" in run["log_tail"]


async def test_a_pipeline_outside_the_repo_is_never_executed(
    client, valid_human_sample, stub_nextflow, local_dirs
):
    """A catalog row can be registered through the API with any URI."""
    (local_dirs / "main.nf").write_text("workflow {}")
    name = f"outside-{uuid.uuid4().hex[:8]}"
    pipeline_id = execute_write(
        "INSERT INTO pipeline_catalog (pipeline_name, pipeline_version, parser_version, "
        "pipeline_uri) VALUES (:n, '1', '1', :u) RETURNING id",
        {"n": name, "u": str(local_dirs)},
    )[0]["id"]
    sample_id = await _upload(client, valid_human_sample)
    run_id = await _launch(client, sample_id, pipeline_id=pipeline_id)

    local_runner.run_local_queue()

    assert (await _run(client, run_id))["status"] == "QUEUED"
    assert local_runner._child is None
    execute_write("DELETE FROM pipeline_runs WHERE run_id = :r", {"r": run_id})
    execute_write("DELETE FROM pipeline_catalog WHERE id = :id", {"id": pipeline_id})


async def test_a_local_run_cannot_be_resumed(client, valid_human_sample, stub_nextflow):
    """Resume goes to the batch submitter, which would leave it queued forever."""
    sample_id = await _upload(client, valid_human_sample)
    run_id = await _launch(client, sample_id, stub_fail=True)
    await _drive(client, run_id)

    response = await client.post(f"/api/v1/pipelines/{run_id}/resume", json={})

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "RESUME_NOT_SUPPORTED"


async def test_the_api_schedules_the_runner(monkeypatch):
    """Canary: every other test calls the job itself, so unregistered it would
    leave real runs QUEUED with this file still green."""
    monkeypatch.setenv("SCHEDULER_ENABLED", "true")
    get_settings.cache_clear()
    monkeypatch.setattr(backend.main, "scheduler", AsyncIOScheduler())

    async with backend.main.lifespan(backend.main.app):
        job = backend.main.scheduler.get_job("local_pipeline_runner")

    assert job is not None
    assert job.func is local_runner.run_local_queue


async def test_after_a_restart_a_run_whose_process_is_gone_is_failed(
    client, valid_human_sample, stub_nextflow, release
):
    sample_id = await _upload(client, valid_human_sample)
    first = await _launch(client, sample_id, stub_wait_for=str(release))
    second = await _launch(client, sample_id)
    assert _tick_in_a_process_that_exits().wait(30) == 0
    os.kill(await _stub_pid(client, first), signal.SIGKILL)

    run = await _drive(client, first)

    assert run["status"] == "FAILED"
    assert "process is gone" in run["log_tail"]
    assert run["completed_at"]
    assert (await _drive(client, second))["status"] == "COMPLETED"

    local_runner.run_local_queue()  # reaping again changes nothing
    assert await _run(client, first) == run


async def test_after_a_restart_a_run_still_in_progress_is_left_alone(
    client, valid_human_sample, stub_nextflow, release
):
    """The child outlived the API. Its exit status will be lost, so once it
    ends it is failed, and only then does the next run start."""
    sample_id = await _upload(client, valid_human_sample)
    first = await _launch(client, sample_id, stub_wait_for=str(release))
    second = await _launch(client, sample_id)
    assert _tick_in_a_process_that_exits().wait(30) == 0
    await _stub_pid(client, first)

    local_runner.run_local_queue()

    assert (await _run(client, first))["status"] == "RUNNING"
    assert (await _run(client, second))["status"] == "QUEUED"
    release.touch()
    assert (await _drive(client, first))["status"] == "FAILED"
    assert (await _drive(client, second))["status"] == "COMPLETED"


async def test_a_second_scheduler_does_not_fail_an_exit_not_yet_recorded(
    client, valid_human_sample, stub_nextflow
):
    """The child has exited and its owner has not ticked since: that run is
    finished, not abandoned."""
    sample_id = await _upload(client, valid_human_sample)
    run_id = await _launch(client, sample_id)
    local_runner.run_local_queue()
    assert local_runner._child is not None
    local_runner._child[1].wait(30)

    assert _tick_in_a_process_that_exits().wait(30) == 0

    assert (await _run(client, run_id))["status"] == "RUNNING"
    assert (await _drive(client, run_id))["status"] == "COMPLETED"


async def test_two_schedulers_racing_start_only_one_run(
    client, valid_human_sample, stub_nextflow, local_dirs, release
):
    """The other scheduler is held mid-claim, its row updated but not committed,
    while this one claims."""
    sample_id = await _upload(client, valid_human_sample)
    first = await _launch(client, sample_id, stub_wait_for=str(release))
    second = await _launch(client, sample_id, stub_wait_for=str(release))
    paused, go = local_dirs / "paused", local_dirs / "go"
    other = _tick_in_a_process_that_exits(
        "import time\nfrom pathlib import Path\nreal = local_runner._lock\n"
        "def held_up(run_dir):\n"
        f"    Path({str(paused)!r}).touch()\n"
        f"    while not Path({str(go)!r}).exists(): time.sleep(0.05)\n"
        "    return real(run_dir)\n"
        "local_runner._lock = held_up"
    )
    deadline = time.monotonic() + 30
    while not paused.exists():
        assert time.monotonic() < deadline and other.poll() is None
        time.sleep(0.05)
    let_go = threading.Timer(1.0, go.touch)
    let_go.start()

    local_runner.run_local_queue()

    let_go.join()
    assert other.wait(30) == 0
    assert (await _run(client, first))["status"] == "RUNNING"
    assert (await _run(client, second))["status"] == "QUEUED"


@pytest.mark.parametrize("ignores_sigterm", [False, True])
async def test_api_shutdown_stops_the_run_in_progress(
    client, valid_human_sample, stub_nextflow, release, monkeypatch, ignores_sigterm
):
    monkeypatch.setattr(local_runner, "SHUTDOWN_GRACE_SECONDS", 1)
    monkeypatch.setattr(backend.main, "scheduler", AsyncIOScheduler())
    sample_id = await _upload(client, valid_human_sample)
    run_id = await _launch(
        client, sample_id, stub_wait_for=str(release), stub_ignore_sigterm=ignores_sigterm
    )

    async with backend.main.lifespan(backend.main.app):
        local_runner.run_local_queue()
        pid = await _stub_pid(client, run_id)

    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)
    run = await _run(client, run_id)
    assert run["status"] == "FAILED"
    assert "shut down" in run["log_tail"]


@pytest.mark.real_nextflow
async def test_real_nextflow_runs_the_plumbing_pipeline(client, valid_human_sample, monkeypatch):
    """Upload to terminal state with real Nextflow and containers."""
    # Colima shares only $HOME with its containers, so tmp_path will not do.
    root = Path(tempfile.mkdtemp(prefix=".e2e-", dir=REPO_ROOT))
    try:
        _use_local_dirs(monkeypatch, root)
        # MultiQC's default name cleaning would cut this at ".sorted".
        sample_id = await _upload(
            client, valid_human_sample, f"PLUMB-{uuid.uuid4().hex[:8]}.sorted"
        )
        started = time.monotonic()
        run_id = await _launch(client, sample_id, min_length=40)

        run = await _drive(client, run_id, timeout=600)

        elapsed = time.monotonic() - started
        assert run["status"] == "COMPLETED", run["log_tail"]
        results = Path(run["result_uri"])
        report = json.loads((results / "fastp" / f"{sample_id}.fastp.json").read_text())
        assert report["summary"]["before_filtering"]["total_reads"] == 2000
        assert "--length_required 40" in report["command"]
        stats = (results / "multiqc" / "multiqc_data" / "multiqc_general_stats.txt").read_text()
        assert sample_id in stats
        assert (results / "multiqc" / "multiqc_report.html").is_file()
        loaded = (await client.get(f"/api/v1/pipelines/{run_id}/results")).json()["data"]
        [sample] = loaded["samples"]
        assert sample["sample_id"] == sample_id
        assert sample["metrics"]["multiqc"]["before_filtering_total_reads"] == 2000
        print(f"plumbing run took {elapsed:.0f}s")
        assert elapsed < 120
    finally:
        clear_cache()
        shutil.rmtree(root, ignore_errors=True)
