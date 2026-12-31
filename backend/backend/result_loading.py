"""Load a finished local run's outputs, then complete the run (ticket #456).

The rows and the status change share one transaction, so a run is COMPLETED
only if its results are readable. A failure leaves no rows behind, marks the
run FAILED with a reason starting ``LOAD_FAILED``, and can be retried against
the kept output directory. Loading twice writes the same rows (Rule 22).

The parsers are written here because the backend may not import from
``pipelines/`` (Rules 46 and 54). Every local pipeline reports its reads through
MultiQC; the isolate pipeline adds, per sample, a QUAST report and the Kraken2
and Bracken reports.
"""

from __future__ import annotations

import json
import logging
from itertools import takewhile
from pathlib import Path

import jackpot_refdata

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

# The database the isolate pipeline classifies with.
_KRAKEN2_DATABASE = "kraken2-standard-8gb"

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


def parse_kraken_report(path: Path) -> list[dict]:
    """The rows of a report as Kraken2 writes it, and Bracken after it.

    ``depth`` is the indentation of the name, which is how the report draws the
    taxonomy tree.
    """
    rows = []
    for line in path.read_text().splitlines():
        if not line:
            continue
        percent, reads, _, rank, taxid, name = line.split("\t")
        rows.append(
            {
                "percent": float(percent),
                "reads": int(reads),
                "rank": rank.strip(),
                "taxid": taxid.strip(),
                "name": name.strip(),
                "depth": len(name) - len(name.lstrip()),
            }
        )
    return rows


def top_genus_and_species(rows: list[dict]) -> tuple[dict, dict]:
    """The genus with the most reads, and the species with the most reads in it.

    ponytail: a dominant organism with no genus in the NCBI taxonomy is passed
    over, and close genera (Escherichia and Shigella) count against each other.
    """
    genera = [i for i, row in enumerate(rows) if row["rank"] == "G"]
    if not genera:
        raise ValueError("the Bracken report names no genus")
    at = max(genera, key=lambda i: rows[i]["reads"])
    genus = rows[at]
    inside = takewhile(lambda row: row["depth"] > genus["depth"], rows[at + 1 :])
    species = [row for row in inside if row["rank"] == "S"]
    if not species:
        raise ValueError(f"the Bracken report names no species of {genus['name']}")
    return genus, max(species, key=lambda row: row["reads"])


def _required_output(run: dict, relative: str) -> Path:
    path = output_file(run, relative)
    if path is None:
        raise FileNotFoundError(f"{relative} is missing from the output directory")
    return path


def _upsert(table: str, run_id: str, row: dict, key: tuple[str, ...], db) -> None:
    """Write one typed result row; ``row``'s names are the schema's fields."""
    row = RESULT_SCHEMAS[table].model_validate(row).model_dump(exclude_none=True)
    columns = ["run_id", *row]
    execute_write(
        f"INSERT INTO {table} ({', '.join(columns)}) "  # noqa: S608 — schema field names
        f"VALUES ({', '.join(f':{c}' for c in columns)}) "
        f"ON CONFLICT ({', '.join(key)}) DO UPDATE SET "
        + ", ".join(f"{c} = EXCLUDED.{c}" for c in row),
        {"run_id": run_id, **row},
        conn=db,
    )


def _load_species(run: dict, sample_id: str, db) -> None:
    """Species call and contamination estimate from the read classification.

    Contamination is the share of Bracken's reads outside the top genus. The raw
    Kraken2 report cannot give it: most reads of a pure isolate stop above
    species, many above genus. Bracken redistributes them.
    """
    kraken = parse_kraken_report(_required_output(run, f"kraken2/{sample_id}_report.txt"))
    bracken = parse_kraken_report(_required_output(run, f"bracken/{sample_id}_report.txt"))
    database = f"{_KRAKEN2_DATABASE} {jackpot_refdata.CATALOG[_KRAKEN2_DATABASE].version}"
    genus, species = top_genus_and_species(bracken)
    for taxon in (genus, species):
        # tool_version stays empty: the report does not say which Bracken wrote it.
        _upsert(
            "taxonomic_profile",
            run["run_id"],
            {
                "sample_id": sample_id,
                "taxon_id": taxon["taxid"],
                "taxon_name": taxon["name"],
                "rank": taxon["rank"],
                "abundance_percent": taxon["percent"],
                "read_count": taxon["reads"],
                "reference_database": database,
                "tool_name": "bracken",
            },
            ("run_id", "sample_id", "taxon_id", "tool_name"),
            db,
        )
    estimate = {
        "contamination_percent": round(100 - genus["percent"], 2),
        # Kraken2 writes no "U" row when every read is classified.
        "unclassified_percent": next((r["percent"] for r in kraken if r["rank"] == "U"), 0.0),
    }
    execute_write(
        "UPDATE pipeline_results SET metrics = metrics || CAST(:m AS JSONB) "
        "WHERE run_id = :run_id AND sample_id = :sample_id",
        {"run_id": run["run_id"], "sample_id": sample_id, "m": json.dumps(estimate)},
        conn=db,
    )


def _load_assembly(run: dict, sample_id: str, db) -> None:
    report = _required_output(run, f"assembly/{sample_id}/quast/report.tsv")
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
        ("run_id", "sample_id"),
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
            _load_species(run, sample_id, db)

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
