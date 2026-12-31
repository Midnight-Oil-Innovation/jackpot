"""Load a finished local run's outputs, then complete the run (ticket #456).

The rows and the status change share one transaction, so a run is COMPLETED
only if its results are readable. A failure leaves no rows behind, marks the
run FAILED with a reason starting ``LOAD_FAILED``, and can be retried against
the kept output directory. Loading twice writes the same rows (Rule 22).

A successful scrubber run is also the one thing that sets a sample's
``scrub_status`` to ``COMPLETE``: the cleaned reads replace the sample's files
in the same transaction, so nothing reads the originals under that status.

The parsers are written here because the backend may not import from
``pipelines/`` (Rules 46 and 54). The read pipelines report through MultiQC,
the isolate pipeline adds a QUAST report and the Kraken2 and Bracken reports
per sample, and the scrubber writes read-pair counts of its own.
"""

from __future__ import annotations

import csv
import json
import logging
from itertools import takewhile
from pathlib import Path

import jackpot_refdata

from backend.audit import AuditActions, log_audit
from backend.database import execute_query, execute_write, get_db
from backend.deletion import lock_live_samples
from backend.ingest_files import register_file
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


_PAIR_COUNTS = ("read_pairs_in", "read_pairs_out", "read_pairs_removed")


def parse_scrub_counts(path: Path) -> dict:
    """The scrubber's read-pair counts for one sample, refused unless they add up."""
    data = json.loads(path.read_text())
    counts = {key: data[key] for key in _PAIR_COUNTS}
    if not all(type(n) is int and n >= 0 for n in counts.values()) or (
        counts["read_pairs_in"] != counts["read_pairs_out"] + counts["read_pairs_removed"]
    ):
        raise ValueError(f"{path.name} has inconsistent read counts: {counts}")
    return counts | {"tool": str(data["tool"]), "tool_version": str(data["tool_version"])}


def _adopt_scrubbed_reads(run: dict, sample_pk: int, sample_id: str, db) -> None:
    """Make the run's cleaned reads the sample's reads, and mark it scrubbed.

    The originals are archived, not deleted. Refused if the sample's files are
    no longer the ones the run read: those reads have not been through it.
    """
    clean = {}
    for direction in ("R1", "R2"):
        found = output_file(run, f"scrub/{sample_id}_{direction}.clean.fastq.gz")
        if found is None:
            raise FileNotFoundError(f"no scrubbed {direction} reads for sample {sample_id}")
        clean[direction] = f"file://{found}"

    current = execute_query(
        "SELECT * FROM sample_files WHERE sample_id_fk = :id AND NOT is_archived FOR UPDATE",
        {"id": sample_pk},
        conn=db,
    )
    held = {f["uri"].removeprefix("file://") for f in current}
    if held != {uri.removeprefix("file://") for uri in clean.values()}:  # not loaded before
        with (Path(run["work_dir"]).parent / "samplesheet.csv").open(newline="") as handle:
            taken = {
                row[column]
                for row in csv.DictReader(handle)
                if row["sample"] == sample_id
                for column in ("fastq_1", "fastq_2")
            }
        if held != taken:
            raise ValueError(
                f"sample {sample_id}'s files have changed since the run read them; "
                "run the scrubber again"
            )
        execute_write(
            "UPDATE sample_files SET is_archived = TRUE "
            "WHERE sample_id_fk = :id AND NOT is_archived",
            {"id": sample_pk},
            conn=db,
        )
        for direction, uri in clean.items():
            file_id, _ = register_file(
                uri,
                "MANAGED",  # derived data is JACKPOT's (Rule 57)
                sample_pk,
                direction,
                conn=db,
                ingest_method=current[0]["ingest_method"],
            )
            execute_write(
                "UPDATE sample_files SET scrub_status = 'COMPLETE' WHERE id = :id",
                {"id": file_id},
                conn=db,
            )

    before = execute_query(
        "SELECT scrub_status, fastq_r1_uri, fastq_r2_uri FROM samples WHERE id = :id FOR UPDATE",
        {"id": sample_pk},
        conn=db,
    )[0]
    after = {"scrub_status": "COMPLETE", "fastq_r1_uri": clean["R1"], "fastq_r2_uri": clean["R2"]}
    if before == after:
        return
    execute_write(
        "UPDATE samples SET scrub_status = :scrub_status, fastq_r1_uri = :fastq_r1_uri, "
        "fastq_r2_uri = :fastq_r2_uri WHERE id = :id",
        after | {"id": sample_pk},
        conn=db,
    )
    log_audit(
        action=AuditActions.UPDATE_SAMPLE,
        actor_id=run["launched_by_id"],
        resource_type="sample",
        resource_id=str(sample_pk),
        before=before,
        after=after,
        metadata={"source": "scrubber", "run_id": run["run_id"]},
        db_conn=db,
    )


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
    live = {r["sample_id"]: r["id"] for r in lock_live_samples(found[0]["sample_ids"], db)}
    samples = sorted(live)
    # Locked until commit, so the status cannot change under the load.
    locked = execute_query(
        "SELECT * FROM pipeline_runs WHERE run_id = :run_id AND status = :status FOR UPDATE",
        {"run_id": run_id, "status": status},
        conn=db,
    )
    if not locked:
        return
    [run] = locked
    # The runner imports this module.
    from backend import local_runner

    root = output_dir(run)
    if root is None:
        raise ValueError("this run has no output directory on this machine")
    # By the directory that ran, not the row's name: this decides who may say
    # that reads are clean.
    scrubbing = local_runner.pipeline_of(run["pipeline_catalog_id"], db) == "scrubber"
    if not scrubbing and not output_file(run, MULTIQC_REPORT):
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

    multiqc = {} if scrubbing else parse_multiqc(root / MULTIQC_DATA)
    reference = jackpot_refdata.CATALOG["human-chm13v2"].version
    for sample_id in samples:
        if scrubbing:
            counts = parse_scrub_counts(root / f"scrub/{sample_id}.scrub.json")
            metrics = {"scrub": counts | {"reference": reference}}
            _adopt_scrubbed_reads(run, live[sample_id], sample_id, db)
        elif sample_id in multiqc:
            metrics = {"multiqc": multiqc[sample_id]}
        else:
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
                "metrics": json.dumps(metrics),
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
        {
            "run_id": run_id,
            "report": None if scrubbing else f"{run['result_uri']}/{MULTIQC_REPORT}",
        },
        conn=db,
    )
