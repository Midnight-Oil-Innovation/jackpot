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
the isolate pipeline adds, per sample, a QUAST report, the Kraken2 and Bracken
reports, an ``mlst`` call and the raw AMRFinderPlus table, the metagenomics
pipeline a Kraken2 report and a Bracken table, and the scrubber writes read-pair
counts of its own. The AMRFinderPlus table is read directly:
hAMRonization drops the virulence genes and the ``INTERNAL_STOP`` rows this loader
exists to keep.
"""

from __future__ import annotations

import csv
import gzip
import json
import logging
import re
from collections.abc import Callable
from itertools import takewhile
from pathlib import Path
from typing import Any

import jackpot_refdata
from sqlalchemy import text

from backend import detection_provenance, screening
from backend.audit import AuditActions, log_audit
from backend.database import execute_query, execute_write, get_db
from backend.deletion import lock_live_samples
from backend.file_fingerprint import canonical_uri
from backend.ingest_files import VALID_ROLES, register_file
from backend.pipeline_results_loader import _infer_file_type
from backend.pipeline_schemas import RESULT_SCHEMAS
from backend.pipeline_schemas.detection_inputs import KMER_DIMENSIONS, KMER_K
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

_MLST_ALLELE = re.compile(r"^(?P<locus>[^()\s]+)\((?P<allele>.*)\)$")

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


def parse_scrub_counts(path: Path, paired: bool, long_read: bool) -> dict:
    """One sample's counts from Hostile's logs, refused unless they add up.

    Hostile counts reads; a pair is two of them, and is counted as one pair here.
    Long reads go through minimap2 and then bowtie2, one log each: minimap2 alone
    leaves short human reads, so both must be there.
    """
    reports = json.loads(path.read_text())
    expected = ["minimap2", "bowtie2"] if long_read else ["bowtie2"]
    aligners = [str(r["aligner"]) for r in reports]
    if aligners != expected:
        raise ValueError(
            f"{path.name} logs {'+'.join(aligners) or 'nothing'}; expected {'+'.join(expected)}"
        )
    keys = ("reads_in", "reads_out", "reads_removed")
    per_count = 2 if paired else 1
    passed_on = reports[0]["reads_in"]
    for report in reports:
        reads = [report[key] for key in keys]
        if not all(type(n) is int and n >= 0 and n % per_count == 0 for n in reads) or (
            reads[0] != reads[1] + reads[2] or reads[0] != passed_on
        ):
            raise ValueError(f"{path.name} has inconsistent read counts: {reads}")
        passed_on = reads[1]
    if paired:
        keys = ("read_pairs_in", "read_pairs_out", "read_pairs_removed")
    first_in = reports[0]["reads_in"]
    reads = [first_in, passed_on, first_in - passed_on]
    counts = {key: n // per_count for key, n in zip(keys, reads, strict=True)}
    return counts | {
        "tool": "hostile",
        "tool_version": str(reports[0]["version"]),
        "aligner": "+".join(aligners),
    }


def _samplesheet_rows(run: dict) -> dict[str, dict]:
    """``{sample: row}`` of the samplesheet the run was given."""
    with (Path(run["work_dir"]).parent / "samplesheet.csv").open(newline="") as handle:
        return {row["sample"]: row for row in csv.DictReader(handle)}


def _adopt_scrubbed_reads(run: dict, sample_pk: int, taken_row: dict, db) -> None:
    """Make the run's cleaned reads the sample's reads, and mark it scrubbed.

    The originals are archived, not deleted. Refused if the sample's files are
    no longer the ones the run read: those reads have not been through it.
    """
    sample_id = taken_row["sample"]
    paired = bool(taken_row["fastq_2"])
    clean = {}
    for mate, suffix in (("R1", "_R1"), ("R2", "_R2")) if paired else (("R1", ".single"),):
        found = output_file(run, f"scrub/{sample_id}{suffix}.clean.fastq.gz")
        if found is None:
            raise FileNotFoundError(f"no scrubbed {mate} reads for sample {sample_id}")
        clean[mate] = f"file://{found}"

    current = execute_query(
        "SELECT * FROM sample_files WHERE sample_id_fk = :id AND NOT is_archived FOR UPDATE",
        {"id": sample_pk},
        conn=db,
    )
    held = {f["uri"].removeprefix("file://") for f in current}
    before = execute_query(
        "SELECT scrub_status, fastq_r1_uri, fastq_r2_uri FROM samples WHERE id = :id FOR UPDATE",
        {"id": sample_pk},
        conn=db,
    )[0]
    if held != {uri.removeprefix("file://") for uri in clean.values()}:  # not loaded before
        if held != {taken_row["fastq_1"], taken_row["fastq_2"]} - {""}:
            raise ValueError(
                f"sample {sample_id}'s files have changed since the run read them; "
                "run the scrubber again"
            )
        # Both columns are overwritten below. Reads that only a column names would
        # stay on disk unscrubbed, where erasure no longer finds them.
        named = {canonical_uri(u) for u in (before["fastq_r1_uri"], before["fastq_r2_uri"]) if u}
        known = {
            canonical_uri(uri)
            for f in current
            # a promoted or deduplicated file keeps its other locations on the row
            for uri in (f["uri"], f["original_uri"], *(f["alternate_uris"] or []))
            if uri
        }
        if named - known:
            raise ValueError(
                f"sample {sample_id} names a read file the run did not read; "
                "it cannot be marked scrubbed"
            )
        execute_write(
            "UPDATE sample_files SET is_archived = TRUE "
            "WHERE sample_id_fk = :id AND NOT is_archived",
            {"id": sample_pk},
            conn=db,
        )
        for mate, uri in clean.items():
            role, layout = mate, None
            if not paired:  # the one file stays what it was
                was = current[0]["read_direction"]
                long_read = taken_row["read_type"] == "long_read"
                role = was if was in VALID_ROLES else ("LONG_READ" if long_read else "R1")
                layout = current[0]["library_layout"]
            file_id, _ = register_file(
                uri,
                "MANAGED",  # derived data is JACKPOT's (Rule 57)
                sample_pk,
                role,
                conn=db,
                ingest_method=current[0]["ingest_method"],
                library_layout=layout,
            )
            execute_write(
                "UPDATE sample_files SET scrub_status = 'COMPLETE' WHERE id = :id",
                {"id": file_id},
                conn=db,
            )

    after = {
        "scrub_status": "COMPLETE",
        "fastq_r1_uri": clean["R1"],
        "fastq_r2_uri": clean.get("R2"),
    }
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


def _required_output(run: dict, relative: str) -> Path:
    path = output_file(run, relative)
    if path is None:
        raise FileNotFoundError(f"{relative} is missing from the output directory")
    return path


def _upsert(table: str, run_id: str, row: dict, key: tuple[str, ...], db) -> None:
    """Write one typed result row; ``row``'s names are the schema's fields."""
    row = RESULT_SCHEMAS[table].model_validate(row).model_dump(exclude_none=True)
    columns = ["run_id", *row]
    values = [":run_id"] + [
        f"CAST(:{c} AS JSONB)" if isinstance(row[c], dict) else f":{c}" for c in row
    ]
    execute_write(
        f"INSERT INTO {table} ({', '.join(columns)}) "  # noqa: S608 — schema field names
        f"VALUES ({', '.join(values)}) "
        f"ON CONFLICT ({', '.join(key)}) DO UPDATE SET "
        + ", ".join(f"{c} = EXCLUDED.{c}" for c in row),
        {"run_id": run_id}
        | {c: json.dumps(v) if isinstance(v, dict) else v for c, v in row.items()},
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


def _kmer_vector(run: dict, sample_pk: int, sample_id: str) -> list[float] | None:
    """The sample's k-mer vector, if its reads were host-depleted, else None.

    A vector built from reads that still hold human sequence would carry that
    sequence into a stored feature, so an unscrubbed sample gets none, whatever
    the pipeline wrote. The pipeline is told which samples are scrubbed (the
    samplesheet) and must have written one for each of them.
    """
    if not detection_provenance.reads_were_scrubbed(run, sample_pk):
        return None
    data = json.loads(_required_output(run, f"kmer/{sample_id}.kmer.json").read_text())
    if data["k"] != KMER_K:
        raise ValueError(f"kmer/{sample_id}.kmer.json is k={data['k']}, not k={KMER_K}")
    return data["vector"]


def _host_counts(sample_id: str, db) -> dict:
    """Read pairs the scrubber removed from the sample and kept, from its latest run."""
    found = execute_query(
        """
        SELECT r.metrics -> 'scrub' AS scrub
        FROM pipeline_results r
        JOIN pipeline_runs p ON p.run_id = r.run_id
        WHERE r.sample_id = :sample_id AND p.status = 'COMPLETED'
          AND r.metrics -> 'scrub' IS NOT NULL AND NOT r.tombstoned
        ORDER BY p.completed_at DESC, p.id DESC
        LIMIT 1
        """,
        {"sample_id": sample_id},
        conn=db,
    )
    if not found:
        return {}
    scrub = found[0]["scrub"]
    return {
        "host_reads_removed": scrub["read_pairs_removed"],
        "host_depleted_reads": scrub["read_pairs_out"],
    }


def _assembly_figures(run: dict, sample_id: str) -> tuple[dict, dict]:
    """``(detection_inputs fields, tool versions)`` of MEGAHIT's assembly, if the run made one."""
    found = output_file(run, f"megahit/{sample_id}.assembly.json")
    if found is None:
        return {}, {}
    data = json.loads(found.read_text())
    reads = data["reads"]
    return (
        {
            "contig_n50": data["n50"],
            "fraction_assembled": data["reads_in_contigs"] / reads if reads else 0.0,
        },
        {"megahit": str(data["tool_version"])},
    )


def _load_composition(run: dict, sample_id: str, db) -> None:
    stem = f"{sample_id}_{KRAKEN2_DATABASE}"
    report = _required_output(run, f"kraken2/{stem}.kraken2.report.txt")
    table = _required_output(run, f"bracken/{stem}.bracken.tsv")
    versions = {
        tool: _required_output(run, f"{tool}/{sample_id}.{tool}.version").read_text().strip()
        for tool in ("kraken2", "bracken")
    }
    total, unclassified = parse_kraken2_report(report)
    [sample] = execute_query(
        "SELECT id, sequencing_instrument, sequencing_platform "
        "FROM samples WHERE sample_id = :sample_id",
        {"sample_id": sample_id},
        conn=db,
    )
    site = detection_provenance.sample_site(sample_id, db)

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
    kmer_vector = _kmer_vector(run, sample["id"], sample_id)
    host = {}
    if kmer_vector is not None:
        versions["kmer_vector"] = f"k={KMER_K}, canonical, {KMER_DIMENSIONS} dimensions"
        host = _host_counts(sample_id, db)
    assembly, assembler = _assembly_figures(run, sample_id)
    versions |= assembler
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
                "kmer_vector": kmer_vector,
                **host,
                **assembly,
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


def _tool_output(run: dict, tool: str, sample_id: str) -> tuple[Path, dict]:
    """A tool's table for one sample and the versions the pipeline recorded beside it."""
    table = _required_output(run, f"{tool}/{sample_id}.tsv")
    record = _required_output(run, f"{tool}/{sample_id}.versions.json")
    versions = json.loads(record.read_text())
    if missing := [k for k in ("tool_version", "database_version") if not versions.get(k)]:
        raise ValueError(f"{record.name} has no {', '.join(missing)}")
    return table, versions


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
        ("run_id", "sample_id", "scheme"),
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
            ("run_id", "sample_id", "gene_symbol", "contig_id", "start_pos"),
            db,
        )


def _load_species(run: dict, sample_id: str, db) -> None:
    """Species call and contamination estimate from the read classification.

    Contamination is the share of Bracken's reads outside the top genus. The raw
    Kraken2 report cannot give it: most reads of a pure isolate stop above
    species, many above genus. Bracken redistributes them.
    """
    kraken = parse_kraken_report(_required_output(run, f"kraken2/{sample_id}_report.txt"))
    bracken = parse_kraken_report(_required_output(run, f"bracken/{sample_id}_report.txt"))
    database = f"{KRAKEN2_DATABASE} {jackpot_refdata.CATALOG[KRAKEN2_DATABASE].version}"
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


_SCREENING_JSON = ("stages", "flags", "database_revisions")


def _load_screening(run: dict, sample_id: str, db) -> None:
    """Store what commec made of the contigs. Never raises: screening informs, it does not
    gate, so a missing or unreadable result is stored as an incomplete screen and the run
    completes with everything else it produced."""
    result = output_file(run, f"screening/{sample_id}/{sample_id}.commec.json")
    if result is None and not screening.enabled(run["parameters"]):
        # A row, not an absence: no row is what a pipeline that never screened looks like.
        # Only without a result: one that exists is what was found, whatever the parameter
        # says now, and is never replaced by "not screened".
        fields = screening.not_screened(screening.SWITCHED_OFF)
    else:
        fields = screening.read(
            result, output_file(run, f"assembly/{sample_id}/shovill/{sample_id}.contigs.fa")
        )
    row = screening.row(sample_id, fields)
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
    taken = _samplesheet_rows(run) if scrubbing else {}
    for sample_id in samples:
        if scrubbing:
            row = taken[sample_id]
            counts = parse_scrub_counts(
                root / f"scrub/{sample_id}.scrub.json",
                paired=bool(row["fastq_2"]),
                long_read=not row["fastq_2"] and row["read_type"] == "long_read",
            )
            metrics = {"scrub": counts | {"reference": jackpot_refdata.HOSTILE_INDEX}}
            _adopt_scrubbed_reads(run, live[sample_id], row, db)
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
            _load_typing(run, sample_id, db)
            _load_genes(run, sample_id, db)
            _load_screening(run, sample_id, db)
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
