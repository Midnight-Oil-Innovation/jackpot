"""Run in-repo pipelines with Nextflow on this machine (spec #451, ticket #454).

A launch whose execution profile is LOCAL and whose pipeline lives under
``pipelines/`` is stored with ``launcher_type = 'local'``. The scheduler job
``run_local_queue`` owns those runs from QUEUED to a terminal state: it claims
the oldest one when none is running, writes the samplesheet, and starts
``nextflow run`` as a child process it checks on each tick. The weblog, the
log poller and the batch submitter are not involved.

::

    POST /launch -- QUEUED row + <run_dir>/jackpot_run.config
                         |
    run_local_queue -----+-> RUNNING: samplesheet.csv, params.json, nextflow
                                 | exit 0              | anything else
                    load results -> COMPLETED     FAILED + log_tail

Only pipelines shipped in the repo are run. A catalog row can also be
registered through the API, and Nextflow executes whatever it is pointed at
with this process's permissions.

Launch parameters, sample ids and file paths reach Nextflow through
``-params-file`` and the samplesheet, never through config or shell text.

One run at a time is enforced in the database, so it holds across processes.

A run's process is identified by an ``flock`` on ``<run_dir>/child.lock``, not
by a PID, which the kernel can hand to a stranger. The API takes the lock
before the run is marked RUNNING, passes the open file to the Nextflow child,
and closes its own copy only once the outcome is recorded. The kernel drops it
when the last holder dies, so a RUNNING run whose lock can be taken has nobody
left to finish it, and is failed.

ponytail: the lock is per host, so every API process running local runs must
share one machine. A heartbeat column is the upgrade for more than one.
"""

from __future__ import annotations

import csv
import fcntl
import json
import logging
import os
import signal
import subprocess  # nosec B404 — fixed-argv nextflow invocation, no shell
import threading
from pathlib import Path
from typing import IO, Any

import jackpot_refdata

from backend.config import get_settings
from backend.database import execute_query, execute_write, get_db
from backend.file_detector import SAMPLE_ID_RULE, is_gzip_name, is_safe_sample_id
from backend.pipeline_config.reference_data import reference_root
from backend.result_loading import load_run
from backend.sequence_content import check_sequence_file, deadline_in
from backend.services.launchers import LaunchSpec
from backend.services.launchers.nextflow_launcher import launcher

logger = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parents[2]
PIPELINES_DIR = REPO_ROOT / "pipelines"

LOG_TAIL_BYTES = 4096
SHUTDOWN_GRACE_SECONDS = 10

_ENGINE_CONFIG = {
    "DOCKER": "docker.enabled = true\n",
    "APPTAINER": "apptainer.enabled = true\napptainer.autoMounts = true\n",
    "SINGULARITY": "singularity.enabled = true\nsingularity.autoMounts = true\n",
}

# (run_id, child process, run directory) of the run in progress.
_child: tuple[str, subprocess.Popen, Path] | None = None
_child_lock: IO[bytes] | None = None
# The tick runs in a worker thread and shutdown on the event loop.
_mutex = threading.Lock()
_shutdowns = 0  # so a run being started when the API stops does not outlive it


def _resolve_pipeline(pipeline_uri: str | None) -> Path | None:
    """The in-repo pipeline directory ``pipeline_uri`` names, else None."""
    if not pipeline_uri:
        return None
    path = (REPO_ROOT / pipeline_uri).resolve()
    if path.is_relative_to(PIPELINES_DIR) and (path / "main.nf").is_file():
        return path
    return None


def pipeline_of(catalog_id: int | None, conn=None) -> str | None:
    """Which in-repo pipeline a catalog entry runs: its directory's name."""
    rows = execute_query(
        "SELECT pipeline_uri FROM pipeline_catalog WHERE id = :id", {"id": catalog_id}, conn=conn
    )
    path = _resolve_pipeline(rows[0]["pipeline_uri"]) if rows else None
    return path.name if path else None


def launcher_type(catalog: dict, profile: Any) -> str:
    """``'local'`` if this runner will run the launch, else ``'native'``."""
    executor = profile.executor_type if profile else get_settings().pipeline_executor
    if executor.upper() == "LOCAL" and _resolve_pipeline(catalog.get("pipeline_uri")):
        return "local"
    return "native"


def prepare_run(run_id: str, profile: Any) -> tuple[str, str, str]:
    """Create the run directory and its Nextflow config.

    Returns ``(work_dir, result_uri, config_path)``.
    """
    base = (profile and profile.work_dir) or get_settings().work_dir
    run_dir = Path(base.removeprefix("file://")).expanduser().resolve() / "runs" / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    engine = profile.container_engine if profile else "DOCKER"
    config = run_dir / "jackpot_run.config"
    config.write_text("process.executor = 'local'\n" + _ENGINE_CONFIG.get(engine, ""))
    return str(run_dir / "work"), str(run_dir / "results"), str(config)


def run_local_queue() -> None:
    """Scheduler job: finish the run in progress, then start the next one."""
    global _child, _child_lock
    with _mutex:
        claimed = _tick()
        seen = _shutdowns
    if claimed is None:
        return
    # Starting a run reads all of its read files, so it holds no mutex. The run
    # is RUNNING and locked, so nothing else claims or fails it meanwhile.
    run, lock = claimed
    try:
        process = _start(run, lock.fileno())
    except Exception as exc:  # noqa: BLE001 — a claimed run must not stay RUNNING
        logger.exception("local_runner: could not start run %s", run["run_id"])
        _fail(run["run_id"], f"Could not start the run: {exc}")
        lock.close()
        return
    with _mutex:
        _child = (run["run_id"], process, Path(run["work_dir"]).parent)
        _child_lock = lock
        if seen != _shutdowns:
            _end_child()


def shutdown() -> None:
    """The API is stopping: stop the run in progress and record it as failed.

    Left running it could never complete, because only the process that started
    it sees its exit status, and it would hold up the queue until it ended.
    """
    global _shutdowns
    with _mutex:
        _shutdowns += 1
        _end_child()


def _end_child() -> None:
    """Stop the run in progress and record it as failed. The caller holds ``_mutex``."""
    if _child is None:
        return
    run_id, process, run_dir = _child
    if process.poll() is None:
        _stop(process)
        _fail(run_id, f"The API shut down while this run was in progress.\n{_log_tail(run_dir)}")
    _tick(claim=False)  # records an exit that beat us, and releases the lock


def _stop(process: subprocess.Popen) -> None:
    process.terminate()  # Nextflow stops its own tasks on SIGTERM
    try:
        process.wait(SHUTDOWN_GRACE_SECONDS)
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL)  # the tasks too
        process.wait()


def _tick(claim: bool = True) -> tuple[dict, IO[bytes]] | None:
    """Record a finished run; return the next one claimed, for the caller to start."""
    global _child, _child_lock
    if _child is not None:
        run_id, process, run_dir = _child
        code = process.poll()
        if code is None:
            return None
        if code == 0:
            load_run(run_id)  # completes the run only if its results load
        else:
            _fail(run_id, f"nextflow exited with code {code}\n{_log_tail(run_dir)}")
        _child = None
        if _child_lock is not None:
            _child_lock.close()  # only now: the outcome is recorded

    _fail_abandoned()
    return _claim_next() if claim else None


def _lock(run_dir: Path) -> IO[bytes]:
    """Lock the run's lock file; BlockingIOError if a live process holds it."""
    handle = (run_dir / "child.lock").open("ab")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        raise
    return handle


def _fail_abandoned() -> None:
    """Fail RUNNING runs whose process is gone. Running it twice changes nothing."""
    running = execute_query(
        "SELECT run_id, work_dir FROM pipeline_runs "
        "WHERE launcher_type = 'local' AND status = 'RUNNING'"
    )
    for run in running:
        run_dir = Path(run["work_dir"]).parent
        try:
            lock = _lock(run_dir)
        except BlockingIOError:
            continue  # alive
        except FileNotFoundError:
            lock = None  # no run directory, so no process either
        message = (
            "The run's process is gone and left no result: the API stopped "
            "while it was in progress."
        )
        if (run_dir / "console.log").exists():
            message += "\n" + _log_tail(run_dir)
        _fail(run["run_id"], message)
        if lock is not None:
            lock.close()


def _claim_next() -> tuple[dict, IO[bytes]] | None:
    """Mark the oldest queued run RUNNING and return it with its lock held.

    ``NOT EXISTS`` alone does not serialise two claimers, since neither sees the
    other's uncommitted row. The advisory lock makes the second wait for the
    first to commit, and its UPDATE then sees the RUNNING row (READ COMMITTED).
    """
    with get_db() as db:
        execute_query("SELECT pg_advisory_xact_lock(hashtext('jackpot.local_runner'))", conn=db)
        rows = execute_write(
            """
            UPDATE pipeline_runs SET status = 'RUNNING'
            WHERE id = (
                SELECT id FROM pipeline_runs
                WHERE launcher_type = 'local' AND status = 'QUEUED'
                  AND NOT EXISTS (
                      SELECT 1 FROM pipeline_runs
                      WHERE launcher_type = 'local' AND status = 'RUNNING'
                  )
                ORDER BY launched_at, id
                LIMIT 1
                FOR UPDATE SKIP LOCKED
            )
            RETURNING *
            """,
            conn=db,
        )
        if not rows:
            return None
        run = rows[0]
        try:
            # Before the commit, so RUNNING is never visible without the lock held.
            return run, _lock(Path(run["work_dir"]).parent)
        except OSError as exc:
            _fail(run["run_id"], f"Could not start the run: {exc}", conn=db)
            return None


def _start(run: dict, lock_fd: int) -> subprocess.Popen:
    work_dir = Path(run["work_dir"])
    run_dir = work_dir.parent
    catalog = execute_query(
        "SELECT pipeline_uri FROM pipeline_catalog WHERE id = :id",
        {"id": run["pipeline_catalog_id"]},
    )
    pipeline = _resolve_pipeline(catalog[0]["pipeline_uri"] if catalog else None)
    if pipeline is None:
        raise ValueError("the catalog entry no longer names a pipeline in this repo")

    samplesheet = run_dir / "samplesheet.csv"
    scrubbed = _write_samplesheet(
        samplesheet, run["sample_ids"], single_ok=pipeline.name == "scrubber"
    )
    # Access to the outputs is decided on what the pipeline read, not on what the
    # sample says later.
    execute_write(
        "UPDATE pipeline_runs SET input_scrub_status = CAST(:s AS JSONB) WHERE id = :id",
        {"s": json.dumps(scrubbed), "id": run["id"]},
    )
    params = run_dir / "params.json"
    # The runner's own values go last: a launch parameter must not redirect the
    # input or output, or name what reads are screened against.
    fixed = {
        "input": str(samplesheet),
        "outdir": run["result_uri"],
        "refdata": str(reference_root()),
        "hostile_index": str(
            jackpot_refdata.directory(jackpot_refdata.HOSTILE_INDEX, reference_root())
        ),
    }
    params.write_text(json.dumps((run["parameters"] or {}) | fixed))

    command = launcher.build_command(
        LaunchSpec(
            pipeline_uri=str(pipeline),
            work_dir=str(work_dir),
            config_path=str(run_dir / "jackpot_run.config"),
            params_file=str(params),
            resume=False,
        )
    )
    command[1:1] = ["-log", str(run_dir / "nextflow.log")]
    # A pipeline has no use for the API's secrets.
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("JACKPOT_CRED_") and key not in ("DATABASE_URL", "STORAGE_SECRET_KEY")
    }
    with (run_dir / "console.log").open("wb") as console:
        return subprocess.Popen(  # noqa: S603  # nosec B603
            [*command, "-ansi-log", "false"],
            cwd=run_dir,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=console,
            stderr=subprocess.STDOUT,
            pass_fds=(lock_fd,),
            start_new_session=True,  # so shutdown, not the terminal, stops it
        )


# What the sequencing platform says about read length. "Other" says nothing.
_READ_TYPES = {
    "Illumina": "short_read",
    "Ion_Torrent": "short_read",
    "Oxford_Nanopore": "long_read",
    "PacBio": "long_read",
}


# No short-read platform reaches this, merged mates included.
_LONGEST_SHORT_READ = 1000
# 2x300 is the longest Illumina read. A file with nothing longer is not long-read data.
_LONGEST_ILLUMINA_READ = 301


def _longest_read(path: str) -> int:
    """The longest read of a FASTQ, read in full under the upload limits.

    In full because the first records could be arranged to say anything, and
    bounded because a registered file has passed no upload check.
    """
    settings = get_settings()
    stats = check_sequence_file(
        Path(path),
        "FASTQ",
        compressed=is_gzip_name(path),
        max_decompressed_bytes=settings.max_upload_decompressed_bytes,
        max_compression_ratio=settings.max_upload_compression_ratio,
        max_reads=settings.max_upload_reads,
        deadline=deadline_in(settings.upload_check_timeout_seconds),
    )
    return stats.longest if stats else 0  # a FASTQ always has them


def _check_read_type(sample_id: str, read_type: str, paths: list[str]) -> None:
    """Refuse reads that are not what their aligner takes.

    ``read_type`` comes from the platform the submitter declared, and the wrong
    aligner leaves human reads in a sample that is then marked COMPLETE.
    """
    if read_type == "long_read" and len(paths) > 1:
        raise ValueError(
            f"sample {sample_id} is a pair of long reads by its sequencing_platform; "
            "the scrubber takes long reads as one file"
        )
    for path in paths:
        longest = _longest_read(path)
        if read_type == "long_read" and longest <= _LONGEST_ILLUMINA_READ:
            raise ValueError(
                f"sample {sample_id} is long reads by its sequencing_platform, but no read "
                f"is longer than {longest} bases"
            )
        if read_type != "long_read" and longest > _LONGEST_SHORT_READ:
            raise ValueError(
                f"sample {sample_id} has a read of {longest} bases, which is not short-read data; "
                "check its sequencing_platform"
            )


def _write_samplesheet(path: Path, sample_pks: list[int], single_ok: bool) -> dict[str, str]:
    """One ``sample,fastq_1,fastq_2,read_type,scrubbed`` row per sample, from its files.

    ``scrubbed`` is ``true`` when the scrubber has cleaned the reads in the row, and is
    how a pipeline knows it may keep something derived from them.

    A sample is one R1/R2 pair. With ``single_ok`` it may instead be one FASTQ of
    any direction, written with an empty ``fastq_2``; its platform must then say
    whether the reads are long, and no file may be left out of the row. The reads
    themselves must agree with the platform (:func:`_check_read_type`).

    Returns ``{sample pk: scrub_status}`` as the reads were taken.
    """
    rows = execute_query(
        """
        SELECT s.id, s.sample_id, s.scrub_status, s.sequencing_platform,
               f.uri, f.read_direction, f.file_type
        FROM samples s
        LEFT JOIN sample_files f
          ON f.sample_id_fk = s.id
         AND NOT f.is_archived
         AND f.storage_state <> 'BROKEN'
        WHERE s.id = ANY(:ids)
        ORDER BY s.sample_id, f.id
        """,
        {"ids": sample_pks},
    )
    samples: dict[str, list[dict]] = {}
    for row in rows:
        samples.setdefault(row["sample_id"], []).append(row)
    if len(samples) != len(set(sample_pks)):
        raise ValueError("a sample selected for this run no longer exists")

    with path.open("w", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["sample", "fastq_1", "fastq_2", "read_type", "scrubbed"])
        for sample_id, files in samples.items():
            if not is_safe_sample_id(sample_id):
                raise ValueError(f"unsafe sample id {sample_id!r}. {SAMPLE_ID_RULE}")
            read_type = _READ_TYPES.get(files[0]["sequencing_platform"], "")
            scrubbed = str(files[0]["scrub_status"] == "COMPLETE").lower()
            if single_ok and len(files) == 1 and files[0]["file_type"] == "FASTQ":
                if not read_type:
                    raise ValueError(
                        f"sample {sample_id} has one read file and its sequencing_platform "
                        "does not say whether the reads are long or short"
                    )
                only = _local_path(files[0]["uri"])
                _check_read_type(sample_id, read_type, [only])
                writer.writerow([sample_id, only, "", read_type, scrubbed])
                continue
            if single_ok and len(files) > 2:
                raise ValueError(
                    f"sample {sample_id} has {len(files)} read files; the scrubber takes "
                    "one R1/R2 pair or one file"
                )
            reads = []
            for direction in ("R1", "R2"):
                uris = [f["uri"] for f in files if f["read_direction"] == direction]
                # ponytail: one pair per sample; merge lanes here when needed.
                if len(uris) != 1:
                    raise ValueError(
                        f"sample {sample_id} needs exactly one {direction} file, found {len(uris)}"
                    )
                reads.append(_local_path(uris[0]))
            if single_ok:
                _check_read_type(sample_id, read_type, reads)
            writer.writerow([sample_id, *reads, read_type, scrubbed])
    return {str(row["id"]): row["scrub_status"] for row in rows}


def _local_path(uri: str) -> str:
    path = uri.removeprefix("file://")
    if "://" in path:
        raise ValueError(f"the local runner cannot read {uri}")
    return path


def _log_tail(run_dir: Path) -> str:
    with (run_dir / "console.log").open("rb") as handle:
        handle.seek(0, os.SEEK_END)
        handle.seek(max(handle.tell() - LOG_TAIL_BYTES, 0))
        # Postgres TEXT rejects NUL.
        return handle.read().decode("utf-8", errors="replace").replace("\x00", "")


def _fail(run_id: str, log_tail: str, conn=None) -> None:
    """Record a RUNNING run as failed. Completing one is load_run's job."""
    execute_write(
        """
        UPDATE pipeline_runs
        SET status = 'FAILED', completed_at = NOW(), log_tail = :log_tail
        WHERE run_id = :run_id AND status = 'RUNNING'
        """,
        {"run_id": run_id, "log_tail": log_tail},
        conn=conn,
    )
