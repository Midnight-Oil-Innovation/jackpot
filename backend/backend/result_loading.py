"""Load a finished local run's outputs, then complete the run (ticket #456).

The rows and the status change share one transaction, so a run is COMPLETED
only if its results are readable. A failure leaves no rows behind, marks the
run FAILED with a reason starting ``LOAD_FAILED``, and can be retried against
the kept output directory. Loading twice writes the same rows (Rule 22).

The parsers are written here because the backend may not import from
``pipelines/`` (Rules 46 and 54). Every local pipeline reports its reads through
MultiQC; the isolate pipeline adds, per sample, a QUAST report, an ``mlst`` call
and the raw AMRFinderPlus table. The last is read directly: hAMRonization drops
the virulence genes and the ``INTERNAL_STOP`` rows this loader exists to keep.
"""

from __future__ import annotations

import csv
import json
import logging
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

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

_MLST_ALLELE = re.compile(r"^(?P<locus>[^()\s]+)\((?P<allele>.*)\)$")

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


def parse_mlst(path: Path) -> dict:
    """``{scheme, sequence_type, allele_calls}`` from one ``mlst`` line.

    ``mlst`` writes ``file, scheme, ST, locus(allele)...`` with no header, and
    ``-`` where it has no scheme or no ST. An allele it is unsure of keeps its
    marker, as in ``adk(~10)``.
    """
    lines = [line.split("\t") for line in path.read_text().splitlines() if line.strip()]
    if len(lines) != 1 or len(lines[0]) < 3:
        raise ValueError(f"{path.name} should hold one mlst line of 3 or more columns")
    _, scheme, sequence_type, *loci = lines[0]
    calls = {m["locus"]: m["allele"] for cell in loci if (m := _MLST_ALLELE.match(cell.strip()))}
    return {
        "scheme": scheme,
        "sequence_type": None if sequence_type == "-" else sequence_type,
        "allele_calls": calls or None,
    }


def parse_amrfinder(path: Path) -> list[dict]:
    """One ``amr_results`` row per line of an AMRFinderPlus ``--plus`` table.

    Columns are read by header name. ``NA`` is no value.
    """

    def cell(row: dict, name: str, kind: Callable[[str], Any] = str):
        value = (row[name] or "").strip()
        return None if value in ("", "NA") else kind(value)

    with path.open(newline="") as handle:
        rows = list(csv.DictReader(handle, delimiter="\t"))
    return [
        {
            "gene_symbol": row["Element symbol"],
            "gene_name": cell(row, "Element name"),
            "element_type": cell(row, "Type"),
            "method": cell(row, "Method"),
            "drug_class": cell(row, "Class"),
            "drug": cell(row, "Subclass"),
            "coverage_percent": cell(row, "% Coverage of reference", float),
            "identity_percent": cell(row, "% Identity to reference", float),
            "reference_accession": cell(row, "Closest reference accession"),
            "contig_id": cell(row, "Contig id"),
            "start_pos": cell(row, "Start", int),
            "end_pos": cell(row, "Stop", int),
            "strand": cell(row, "Strand"),
        }
        for row in rows
    ]


def _tool_output(run: dict, tool: str, sample_id: str) -> tuple[Path, dict]:
    """A tool's table for one sample and the versions the pipeline recorded beside it."""
    found = []
    for relative in (f"{tool}/{sample_id}.tsv", f"{tool}/{sample_id}.versions.json"):
        file = output_file(run, relative)
        if file is None:
            raise FileNotFoundError(f"{relative} is missing from the output directory")
        found.append(file)
    versions = json.loads(found[1].read_text())
    if missing := [k for k in ("tool_version", "database_version") if not versions.get(k)]:
        raise ValueError(f"{found[1].name} has no {', '.join(missing)}")
    return found[0], versions


def _upsert(table: str, run_id: str, row: dict, key: tuple[str, ...], db) -> None:
    """Write ``row`` under the table's unique ``key``, so loading twice writes the same rows."""
    row = RESULT_SCHEMAS[table].model_validate(row).model_dump(exclude_none=True)
    columns = ["run_id", *row]
    values = [":run_id"] + [
        f"CAST(:{c} AS JSONB)" if isinstance(row[c], dict) else f":{c}" for c in row
    ]
    execute_write(
        f"INSERT INTO {table} ({', '.join(columns)}) "  # noqa: S608 — schema field names
        f"VALUES ({', '.join(values)}) "
        f"ON CONFLICT (run_id, {', '.join(key)}) DO UPDATE SET "
        + ", ".join(f"{c} = EXCLUDED.{c}" for c in row),
        {"run_id": run_id}
        | {c: json.dumps(v) if isinstance(v, dict) else v for c, v in row.items()},
        conn=db,
    )


def _load_typing(run: dict, sample_id: str, db) -> None:
    """The sample's ``mlst`` call, with the tool's and the scheme database's versions."""
    report, versions = _tool_output(run, "mlst", sample_id)
    _upsert(
        "typing_results",
        run["run_id"],
        {
            "sample_id": sample_id,
            "tool_name": "mlst",
            "tool_version": versions["tool_version"],
            "scheme_version": versions["database_version"],
            **parse_mlst(report),
        },
        ("sample_id", "scheme"),
        db,
    )


def _load_genes(run: dict, sample_id: str, db) -> None:
    """The sample's AMRFinderPlus calls: resistance, virulence and stress genes."""
    report, versions = _tool_output(run, "amrfinderplus", sample_id)
    for gene in parse_amrfinder(report):
        _upsert(
            "amr_results",
            run["run_id"],
            {
                "sample_id": sample_id,
                "tool_name": "amrfinderplus",
                "tool_version": versions["tool_version"],
                "reference_database": f"AMRFinderPlus {versions['database_version']}",
                **gene,
            },
            ("sample_id", "gene_symbol", "contig_id", "start_pos"),
            db,
        )


def _load_assembly(run: dict, sample_id: str, db) -> None:
    relative = f"assembly/{sample_id}/quast/report.tsv"
    report = output_file(run, relative)
    if report is None:
        raise FileNotFoundError(f"{relative} is missing from the output directory")
    # tool_version stays empty: the report does not say which QUAST wrote it.
    _upsert(
        "assembly_qc",
        run["run_id"],
        {
            "sample_id": sample_id,
            "tool_name": "QUAST",
            "assembly_method": "shovill",
            **parse_quast(report),
        },
        ("sample_id",),
        db,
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
            _load_typing(run, sample_id, db)
            _load_genes(run, sample_id, db)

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
