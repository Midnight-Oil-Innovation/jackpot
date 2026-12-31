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
the isolate pipeline adds a QUAST report per sample, the metagenomics pipeline a
Kraken2 report and a Bracken table, and the scrubber writes read-pair counts of
its own.
"""

from __future__ import annotations

import csv
import gzip
import json
import logging
import re
from pathlib import Path

import jackpot_refdata
from sqlalchemy import text

from backend.audit import AuditActions, log_audit
from backend.database import execute_query, execute_write, get_db
from backend.deletion import lock_live_samples
from backend.ingest_files import register_file
from backend.pipeline_results_loader import _infer_file_type
from backend.pipeline_schemas import RESULT_SCHEMAS
from backend.result_reads import (
    KRAKEN2_DATABASE,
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

# Bracken's taxonomy_lvl codes, as the taxprofiler parser names them.
_BRACKEN_RANKS = {
    "D": "domain",
    "P": "phylum",
    "C": "class",
    "O": "order",
    "F": "family",
    "G": "genus",
    "S": "species",
}
_BRACKEN_COLUMNS = {"name", "taxonomy_id", "taxonomy_lvl", "new_est_reads", "fraction_total_reads"}
# detection_inputs columns that hold JSON.
_JSONB = {"tool_versions", "database_versions", "kmer_vector"}
# An Illumina read name: instrument:run:flowcell:lane:tile:x:y, then for
# CASAVA 1.8 and later " 1:N:0:<index>".
_READ_BATCH = re.compile(r"(?:^|[\s@])([^\s:@]+:\d+:[^\s:]+):\d+:\d+:\d+:\d+")
_READ_INDEX = re.compile(r"\s[12]:[YN]:\d+:([ACGTN+]+)\b")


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


def _required(run: dict, relative: str) -> Path:
    found = output_file(run, relative)
    if found is None:
        raise FileNotFoundError(f"{relative} is missing from the output directory")
    return found


def _load_assembly(run: dict, sample_id: str, db) -> None:
    report = _required(run, f"assembly/{sample_id}/quast/report.tsv")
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


def parse_kraken2_report(path: Path) -> tuple[int, float]:
    """``(read pairs classified or not, share left unclassified)`` of a Kraken2 report.

    The report counts a pair once. No unclassified line means none were.
    """
    unclassified = classified = 0
    for line in path.read_text().splitlines():
        fields = line.split("\t")
        if len(fields) < 6:
            continue
        if fields[3] == "U":
            unclassified = int(fields[1])
        elif fields[3] == "R":
            classified = int(fields[1])
    total = unclassified + classified
    if not total:
        raise ValueError(f"{path.name} reports no reads")
    return total, unclassified / total


def parse_bracken(path: Path) -> list[dict]:
    """``taxonomic_profile`` fields of each taxon of a Bracken table."""
    with path.open(newline="") as handle:
        reader = csv.DictReader(handle, delimiter="\t")
        if missing := _BRACKEN_COLUMNS - set(reader.fieldnames or ()):
            raise ValueError(f"{path.name} has no column {', '.join(sorted(missing))}")
        return [
            {
                "taxon_id": row["taxonomy_id"],
                "taxon_name": row["name"],
                "rank": _BRACKEN_RANKS.get(row["taxonomy_lvl"], row["taxonomy_lvl"]),
                "abundance_percent": round(float(row["fraction_total_reads"]) * 100, 4),
                "read_count": int(float(row["new_est_reads"])),
            }
            for row in reader
        ]


def read_name_fields(reads: Path | None) -> tuple[str | None, str | None]:
    """``(batch, library index)`` from the first read name of a FASTQ, else Nones.

    The batch is instrument:run:flowcell. Reads that were renamed on their way
    into a public archive may carry neither.
    """
    if reads is None:
        return None, None
    try:
        with gzip.open(reads, "rt") as handle:
            name = handle.readline()
    except (OSError, EOFError, UnicodeDecodeError):
        return None, None
    batch, index = _READ_BATCH.search(name), _READ_INDEX.search(name)
    return (batch.group(1) if batch else None), (index.group(1) if index else None)


def _load_composition(run: dict, sample_id: str, db) -> None:
    stem = f"{sample_id}_{KRAKEN2_DATABASE}"
    report = _required(run, f"kraken2/{stem}.kraken2.report.txt")
    table = _required(run, f"bracken/{stem}.bracken.tsv")
    versions = {
        tool: _required(run, f"{tool}/{sample_id}.{tool}.version").read_text().strip()
        for tool in ("kraken2", "bracken")
    }
    total, unclassified = parse_kraken2_report(report)
    [sample] = execute_query(
        "SELECT wwtp_name, date_collected, sequencing_instrument, sequencing_platform "
        "FROM samples WHERE sample_id = :sample_id",
        {"sample_id": sample_id},
        conn=db,
    )
    site = {"collection_site_key": sample["wwtp_name"], "collection_date": sample["date_collected"]}

    taxa = [
        RESULT_SCHEMAS["taxonomic_profile"]
        .model_validate(
            {
                **taxon,
                **site,
                "sample_id": sample_id,
                "reference_database": KRAKEN2_DATABASE,
                "tool_name": "bracken",
                "tool_version": versions["bracken"],
            }
        )
        .model_dump()
        for taxon in parse_bracken(table)
    ]
    # Delete first: a taxon the table no longer lists must not survive a reload.
    execute_write(
        "DELETE FROM taxonomic_profile "
        "WHERE run_id = :run_id AND sample_id = :sample_id AND tool_name = 'bracken'",
        {"run_id": run["run_id"], "sample_id": sample_id},
        conn=db,
    )
    if taxa:
        columns = ["run_id", *taxa[0]]
        db.execute(
            text(
                f"INSERT INTO taxonomic_profile ({', '.join(columns)}) "  # noqa: S608 — schema field names
                f"VALUES ({', '.join(f':{c}' for c in columns)})"
            ),
            [{"run_id": run["run_id"], **taxon} for taxon in taxa],
        )

    batch, index = read_name_fields(output_file(run, f"fastp/{sample_id}_R1.trimmed.fastq.gz"))
    inputs = (
        RESULT_SCHEMAS["detection_inputs"]
        .model_validate(
            {
                **site,
                "sample_id": sample_id,
                "total_reads": total,
                "unclassified_fraction": unclassified,
                "platform": sample["sequencing_instrument"] or sample["sequencing_platform"],
                "batch": batch,
                "library_index": index,
                "tool_versions": versions,
                "database_versions": {
                    KRAKEN2_DATABASE: jackpot_refdata.CATALOG[KRAKEN2_DATABASE].version
                },
            }
        )
        .model_dump()
    )
    columns = ["run_id", *inputs]
    values = [f"CAST(:{c} AS JSONB)" if c in _JSONB else f":{c}" for c in columns]
    execute_write(
        f"INSERT INTO detection_inputs ({', '.join(columns)}) "  # noqa: S608 — schema field names
        f"VALUES ({', '.join(values)}) "
        "ON CONFLICT (run_id, sample_id) DO UPDATE SET "
        + ", ".join(f"{c} = EXCLUDED.{c}" for c in inputs),
        {
            "run_id": run["run_id"],
            **{k: json.dumps(v) if k in _JSONB and v is not None else v for k, v in inputs.items()},
        },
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
        elif run["pipeline_name"] == "jackpot-metagenomics":
            _load_composition(run, sample_id, db)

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
