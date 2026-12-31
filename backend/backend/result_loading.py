"""Load a finished local run's outputs, then complete the run (ticket #456).

The rows and the status change share one transaction, so a run is COMPLETED
only if its results are readable. A failure leaves no rows behind, marks the
run FAILED with a reason starting ``LOAD_FAILED``, and can be retried against
the kept output directory. Loading twice writes the same rows (Rule 22).

The parsers are written here because the backend may not import from
``pipelines/`` (Rules 46 and 54). Every local pipeline reports its reads through
MultiQC; the isolate pipeline adds a QUAST report per sample.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

from backend import screening
from backend.database import execute_query, execute_write, get_db
from backend.deletion import lock_live_samples
from backend.pipeline_results_loader import _infer_file_type
from backend.pipeline_schemas import RESULT_SCHEMAS
from backend.result_reads import (
    MULTIQC_REPORT,
    output_dir,
    output_file,
    output_files,
    output_owners,
)

logger = logging.getLogger(__name__)

# The retry route and the UI tell a load failure from a pipeline failure by this.
LOAD_FAILED = "Loading results failed: "

MULTIQC_DATA = "multiqc/multiqc_data/multiqc_data.json"

# Row label in QUAST's report.tsv -> assembly_qc column. "# N's per 100 kbp" is
# left out on purpose: it is a rate, and n_count is a number of bases.
_QUAST_COLUMNS = {
    "Total length": "total_length",
    "# contigs": "num_contigs",
    "Largest contig": "largest_contig",
    "N50": "n50",
    "L50": "l50",
    "GC (%)": "gc_percent",
}


def parse_multiqc(path: Path) -> dict[str, dict]:
    """``{sample: {metric: value}}`` from the general statistics of a MultiQC report."""
    # NaN is not valid JSON to Postgres.
    data = json.loads(path.read_text(), parse_constant=lambda _: None)
    samples: dict[str, dict] = {}
    for module in data["report_general_stats_data"].values():
        for sample, metrics in module.items():
            samples.setdefault(sample, {}).update(metrics)
    return samples


def parse_quast(path: Path) -> dict[str, str]:
    """``{assembly_qc column: value}`` from a one-assembly QUAST ``report.tsv``."""
    rows = dict(line.split("\t", 1) for line in path.read_text().splitlines() if "\t" in line)
    if missing := [label for label in _QUAST_COLUMNS if label not in rows]:
        raise ValueError(f"{path.name} has no row for {', '.join(missing)}")
    return {column: rows[label] for label, column in _QUAST_COLUMNS.items()}


def _load_assembly(run: dict, sample_id: str, db) -> None:
    relative = f"assembly/{sample_id}/quast/report.tsv"
    report = output_file(run, relative)
    if report is None:
        raise FileNotFoundError(f"{relative} is missing from the output directory")
    # tool_version stays empty: the report does not say which QUAST wrote it.
    row = (
        RESULT_SCHEMAS["assembly_qc"]
        .model_validate(
            {
                "sample_id": sample_id,
                "tool_name": "QUAST",
                "assembly_method": "shovill",
                **parse_quast(report),
            }
        )
        .model_dump(exclude_none=True)
    )
    columns = ["run_id", *row]
    execute_write(
        f"INSERT INTO assembly_qc ({', '.join(columns)}) "  # noqa: S608 — schema field names
        f"VALUES ({', '.join(f':{c}' for c in columns)}) "
        "ON CONFLICT (run_id, sample_id) DO UPDATE SET "
        + ", ".join(f"{c} = EXCLUDED.{c}" for c in row),
        {"run_id": run["run_id"], **row},
        conn=db,
    )


_SCREENING_JSON = ("stages", "flags", "database_revisions")


def _load_screening(run: dict, sample_id: str, db) -> None:
    """Store what commec made of the contigs. Never raises: screening informs, it does not
    gate, so a missing or unreadable result is stored as an incomplete screen and the run
    completes with everything else it produced."""
    row = screening.row(
        sample_id,
        screening.read(
            output_file(run, f"screening/{sample_id}/{sample_id}.commec.json"),
            output_file(run, f"assembly/{sample_id}/shovill/{sample_id}.contigs.fa"),
        ),
    )
    row = {k: (json.dumps(v) if k in _SCREENING_JSON else v) for k, v in row.items()}
    columns = ["run_id", *row]
    placeholders = [f"CAST(:{c} AS JSONB)" if c in _SCREENING_JSON else f":{c}" for c in columns]
    execute_write(
        f"INSERT INTO screening_results ({', '.join(columns)}) "  # noqa: S608 — schema field names
        f"VALUES ({', '.join(placeholders)}) "
        "ON CONFLICT (run_id, sample_id) DO UPDATE SET "
        + ", ".join(f"{c} = EXCLUDED.{c}" for c in row),
        {"run_id": run["run_id"], **row},
        conn=db,
    )


def load_run(run_id: str, status: str = "RUNNING") -> str | None:
    """Load the run's outputs and complete it. Returns the reason if that fails.

    Does nothing unless the run is still in ``status``: a run the runner has
    since failed (API shutdown) must stay failed.
    """
    try:
        with get_db() as db:
            _load(run_id, status, db)
    except Exception as exc:  # noqa: BLE001 — any failure here is the run's failure reason
        logger.exception("result_loading: run %s", run_id)
        reason = (LOAD_FAILED + str(exc)).replace("\x00", "")[:4096]
        # A completed run that fails to reload keeps the results it has.
        execute_write(
            """
            UPDATE pipeline_runs
            SET status = 'FAILED', completed_at = NOW(), log_tail = :reason
            WHERE run_id = :run_id AND status = :status AND status <> 'COMPLETED'
            """,
            {"run_id": run_id, "status": status, "reason": reason},
        )
        return reason
    return None


def _load(run_id: str, status: str, db) -> None:
    found = execute_query(
        "SELECT sample_ids FROM pipeline_runs WHERE run_id = :run_id",
        {"run_id": run_id},
        conn=db,
    )
    if not found:
        return
    # Samples before the run, the order a tombstone takes them, so the two cannot
    # deadlock. A deleted sample is not in the list: nothing is written for it.
    samples = sorted(row["sample_id"] for row in lock_live_samples(found[0]["sample_ids"], db))
    # Locked until commit, so the status cannot change under the load.
    locked = execute_query(
        "SELECT * FROM pipeline_runs WHERE run_id = :run_id AND status = :status FOR UPDATE",
        {"run_id": run_id, "status": status},
        conn=db,
    )
    if not locked:
        return
    [run] = locked
    root = output_dir(run)
    if root is None:
        raise ValueError("this run has no output directory on this machine")
    if not output_file(run, MULTIQC_REPORT):
        raise FileNotFoundError(f"{MULTIQC_REPORT} is missing from the output directory")

    owners = output_owners(samples)
    for relative in output_files(run):
        owner = owners.get(relative)
        execute_write(
            """
            INSERT INTO pipeline_files (run_id, sample_id, file_uri, file_type, scope)
            VALUES (:run_id, :sample_id, :uri, :file_type, :scope)
            ON CONFLICT (run_id, file_uri) DO NOTHING
            """,
            {
                "run_id": run_id,
                "sample_id": owner,
                "uri": f"{run['result_uri']}/{relative}",
                "file_type": _infer_file_type(relative),
                "scope": "sample" if owner else "global",
            },
            conn=db,
        )

    metrics = parse_multiqc(root / MULTIQC_DATA)
    for sample_id in samples:
        if sample_id not in metrics:
            raise ValueError(f"the MultiQC report has no data for sample {sample_id}")
        execute_write(
            """
            INSERT INTO pipeline_results
                (run_id, sample_id, pipeline_name, pipeline_version, metrics)
            VALUES
                (:run_id, :sample_id, :name, :version, CAST(:metrics AS JSONB))
            ON CONFLICT (run_id, sample_id) DO UPDATE SET
                metrics = pipeline_results.metrics || EXCLUDED.metrics
            """,
            {
                "run_id": run_id,
                "sample_id": sample_id,
                "name": run["pipeline_name"],
                "version": run["pipeline_version"],
                "metrics": json.dumps({"multiqc": metrics[sample_id]}),
            },
            conn=db,
        )
        if run["pipeline_name"] == "jackpot-isolate":
            _load_assembly(run, sample_id, db)
            _load_screening(run, sample_id, db)

    execute_write(
        """
        UPDATE pipeline_runs
        SET status = 'COMPLETED', log_tail = NULL, multiqc_report_uri = :report,
            completed_at = CASE WHEN status = 'COMPLETED' THEN completed_at ELSE NOW() END
        WHERE run_id = :run_id
        """,
        {"run_id": run_id, "report": f"{run['result_uri']}/{MULTIQC_REPORT}"},
        conn=db,
    )
