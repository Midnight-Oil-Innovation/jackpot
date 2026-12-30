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

ponytail: the child is tracked in module state, so this assumes one API
process. A database-backed claim with a heartbeat would be the upgrade.
"""

from __future__ import annotations

import csv
import json
import logging
import os
import re
import subprocess  # nosec B404 — fixed-argv nextflow invocation, no shell
from pathlib import Path
from typing import Any

from backend.config import get_settings
from backend.database import execute_query, execute_write
from backend.result_loading import load_run
from backend.services.launchers import LaunchSpec
from backend.services.launchers.nextflow_launcher import launcher

logger = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parents[2]
PIPELINES_DIR = REPO_ROOT / "pipelines"

LOG_TAIL_BYTES = 4096

_ENGINE_CONFIG = {
    "DOCKER": "docker.enabled = true\n",
    "APPTAINER": "apptainer.enabled = true\napptainer.autoMounts = true\n",
    "SINGULARITY": "singularity.enabled = true\nsingularity.autoMounts = true\n",
}

# The sample name ends up in file names and shell text inside pipelines.
_SAFE_SAMPLE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")

# (run_id, child process, run directory) of the run in progress.
_child: tuple[str, subprocess.Popen, Path] | None = None


def _resolve_pipeline(pipeline_uri: str | None) -> Path | None:
    """The in-repo pipeline directory ``pipeline_uri`` names, else None."""
    if not pipeline_uri:
        return None
    path = (REPO_ROOT / pipeline_uri).resolve()
    if path.is_relative_to(PIPELINES_DIR) and (path / "main.nf").is_file():
        return path
    return None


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
    global _child
    if _child is not None:
        run_id, process, run_dir = _child
        code = process.poll()
        if code is None:
            return
        if code == 0:
            load_run(run_id)  # completes the run only if its results load
        else:
            _finish(run_id, "FAILED", f"nextflow exited with code {code}\n{_log_tail(run_dir)}")
        _child = None

    run = _claim_next()
    if run is None:
        return
    try:
        _child = (run["run_id"], _start(run), Path(run["work_dir"]).parent)
    except Exception as exc:  # noqa: BLE001 — a claimed run must not stay RUNNING
        logger.exception("local_runner: could not start run %s", run["run_id"])
        _finish(run["run_id"], "FAILED", f"Could not start the run: {exc}")


def _claim_next() -> dict | None:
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
        """
    )
    return rows[0] if rows else None


def _start(run: dict) -> subprocess.Popen:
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
    _write_samplesheet(samplesheet, run["sample_ids"])
    params = run_dir / "params.json"
    # input and outdir go last: a launch parameter must not redirect either.
    params.write_text(
        json.dumps(
            (run["parameters"] or {}) | {"input": str(samplesheet), "outdir": run["result_uri"]}
        )
    )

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
        )


def _write_samplesheet(path: Path, sample_pks: list[int]) -> None:
    """One ``sample,fastq_1,fastq_2`` row per sample, from its file references."""
    rows = execute_query(
        """
        SELECT s.sample_id, f.uri, f.read_direction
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
        writer.writerow(["sample", "fastq_1", "fastq_2"])
        for sample_id, files in samples.items():
            if not _SAFE_SAMPLE_ID.fullmatch(sample_id):
                raise ValueError(
                    f"sample id {sample_id!r} may only contain letters, digits, '.', '_' and '-'"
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
            writer.writerow([sample_id, *reads])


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


def _finish(run_id: str, status: str, log_tail: str | None = None) -> None:
    execute_write(
        """
        UPDATE pipeline_runs
        SET status = :status, completed_at = NOW(), log_tail = :log_tail
        WHERE run_id = :run_id AND status = 'RUNNING'
        """,
        {"run_id": run_id, "status": status, "log_tail": log_tail},
    )
