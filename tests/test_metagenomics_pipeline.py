"""Ticket #466 — a sample's composition and its detection inputs are loaded and served.

Seam: the HTTP API, with the stub ``nextflow`` of ``test_local_pipeline_runner``
writing real Kraken2 and Bracken output (a mock community, 250,000 pairs). The
last test is opt-in: real Nextflow, Kraken2 and Bracken on the mock community
that ``pipelines/nextflow/metagenomics/fixture/fetch.sh mock`` fetches, which needs
the Kraken2 database installed by ``jackpot refdata fetch kraken2-standard-8gb``:

    uv run pytest -m real_nextflow tests/test_metagenomics_pipeline.py --no-cov -s
"""

# ruff: noqa: F811 — the fixtures imported below are used as arguments
from __future__ import annotations

import gzip
import json
import shutil
import tempfile
import time
import uuid
from pathlib import Path

import jackpot_refdata
import pytest
from test_local_pipeline_runner import (  # noqa: F401
    REPO_ROOT,
    _clean_local_runs,
    _drive,
    _launch,
    _received,
    _upload,
    _use_local_dirs,
    local_dirs,
    stub_nextflow,
)
from test_run_results import (
    _as_reader_of,
    _deletion_report,
    _pk,
    _results,
    _retry,
    _tombstone,
    _vacuum,
)

from backend.config import get_settings
from backend.database import execute_query
from backend.result_loading import parse_kraken2_report, read_name_fields
from backend.storage.factory import clear_cache

FIXTURE = REPO_ROOT / "pipelines" / "nextflow" / "metagenomics" / "fixture"
DATABASE = "kraken2-standard-8gb"

# The mock community's Bracken table, by eye: what the run is about.
SALMONELLA = {"taxon_id": "28901", "read_count": 40722, "abundance_percent": 18.836}
# Kraken2's report for the same pairs: 31,709 unclassified, 216,601 under root.
TOTAL_PAIRS = 31709 + 216601
UNCLASSIFIED = 0.1277

SITE_METADATA = {"wwtp_name": "plant-a", "sequencing_instrument": "NovaSeq 6000"}


@pytest.fixture
def reference_data(local_dirs, monkeypatch):
    """A reference data directory that holds the Kraken2 database (empty files)."""
    root = local_dirs / "refdata"
    for name in jackpot_refdata.CATALOG[DATABASE].files:
        path = root / DATABASE / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    monkeypatch.setenv(jackpot_refdata.DIR_ENV_VAR, str(root))
    get_settings.cache_clear()
    yield root
    get_settings.cache_clear()


def _without_row_identity(typed: dict) -> dict:
    """The rows, minus what a reload may legitimately renumber or restamp."""
    return {
        table: sorted(
            ({k: v for k, v in r.items() if k not in ("id", "created_at")} for r in rows),
            key=lambda r: json.dumps(r, sort_keys=True),
        )
        for table, rows in typed.items()
    }


def _metagenomics() -> int:
    return execute_query(
        "SELECT id FROM pipeline_catalog WHERE pipeline_name = 'jackpot-metagenomics'"
    )[0]["id"]


async def _completed_run(
    client, metadata, samples: int = 1, **parameters
) -> tuple[str, dict, list[str]]:
    ids = [await _upload(client, metadata | SITE_METADATA) for _ in range(samples)]
    run_id = await _launch(client, *ids, pipeline_id=_metagenomics(), **parameters)
    run = await _drive(client, run_id)
    assert run["status"] == "COMPLETED", run["log_tail"]
    return run_id, run, ids


async def test_composition_is_one_row_per_sample_and_taxon_with_site_and_date(
    client, valid_human_sample, stub_nextflow, reference_data
):
    run_id, _, [sample_id] = await _completed_run(client, valid_human_sample)

    results = await _results(client, run_id)
    rows = results["typed"]["taxonomic_profile"]

    assert {f["path"]: f["file_type"] for f in results["files"] if f["path"].endswith("tsv")} == {
        f"bracken/{sample_id}_{DATABASE}.bracken.tsv": "abundance_report"
    }
    assert len(rows) == 25  # the 25 species lines of the Bracken table
    assert len({r["taxon_id"] for r in rows}) == len(rows)
    assert {r["sample_id"] for r in rows} == {sample_id}
    assert {(r["collection_site_key"], r["collection_date"]) for r in rows} == {
        ("plant-a", "2026-01-15")
    }
    [salmonella] = [r for r in rows if r["taxon_id"] == SALMONELLA["taxon_id"]]
    assert salmonella["taxon_name"] == "Salmonella enterica"
    assert salmonella["rank"] == "species"
    assert salmonella["read_count"] == SALMONELLA["read_count"]
    assert salmonella["abundance_percent"] == SALMONELLA["abundance_percent"]
    assert (salmonella["tool_name"], salmonella["tool_version"]) == ("bracken", "Bracken v3.0.1")
    assert salmonella["reference_database"] == DATABASE


async def test_detection_inputs_carry_what_the_run_measured(
    client, valid_human_sample, stub_nextflow, reference_data
):
    run_id, _, [sample_id] = await _completed_run(client, valid_human_sample)

    [row] = (await _results(client, run_id))["typed"]["detection_inputs"]

    assert row["sample_id"] == sample_id
    assert (row["collection_site_key"], row["collection_date"]) == ("plant-a", "2026-01-15")
    assert row["total_reads"] == TOTAL_PAIRS
    assert row["unclassified_fraction"] == pytest.approx(UNCLASSIFIED, abs=1e-4)
    assert row["platform"] == "NovaSeq 6000"
    # From the first read name: instrument:run:flowcell, and the library index.
    assert (row["batch"], row["library_index"]) == ("A00850:354:H33MVDSXC", "ATCACG")
    assert row["tool_versions"] == {"kraken2": "Kraken version 2.17.2", "bracken": "Bracken v3.0.1"}
    assert row["database_versions"] == {DATABASE: jackpot_refdata.CATALOG[DATABASE].version}
    # Filled in by the pipelines that own them.
    for later in (
        "contig_n50",
        "fraction_assembled",
        "host_reads_removed",
        "host_depleted_reads",
        "kmer_vector",
    ):
        assert row[later] is None


def test_a_report_with_no_unclassified_line_has_none_unclassified(tmp_path):
    report = tmp_path / "report.txt"
    report.write_text("100.00\t500\t10\tR\t1\troot\n")

    assert parse_kraken2_report(report) == (500, 0.0)


def test_a_report_without_reads_is_refused(tmp_path):
    report = tmp_path / "report.txt"
    report.write_text("")

    with pytest.raises(ValueError, match="reports no reads"):
        parse_kraken2_report(report)


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        # CASAVA 1.8 and later: the library index follows the read.
        (
            "@r1 A00850:354:H33MVDSXC:4:1101:2808:1000 1:N:0:ATCACG+GGTTAA",
            ("A00850:354:H33MVDSXC", "ATCACG+GGTTAA"),
        ),
        # An older name: a suffix, no index.
        ("@ERR1.1 NB502092:36:H2JHLAFXY:1:11101:19636:1057/1", ("NB502092:36:H2JHLAFXY", None)),
        # A name an archive rewrote carries nothing.
        ("@SRR1.1 1 length=150", (None, None)),
    ],
)
def test_batch_and_index_come_from_the_first_read_name(tmp_path, name, expected):
    reads = tmp_path / "R1.fastq.gz"
    with gzip.open(reads, "wt") as handle:
        handle.write(f"{name}\nACGT\n+\nFFFF\n")

    assert read_name_fields(reads) == expected


def test_a_file_that_is_not_gzip_gives_no_batch(tmp_path):
    reads = tmp_path / "R1.fastq.gz"
    reads.write_bytes(b"")

    assert read_name_fields(reads) == (None, None)
    assert read_name_fields(None) == (None, None)


async def test_a_sample_without_a_bracken_table_fails_the_load(
    client, valid_human_sample, stub_nextflow, reference_data
):
    first = await _upload(client, valid_human_sample | SITE_METADATA)
    second = await _upload(client, valid_human_sample | SITE_METADATA)
    run_id = await _launch(
        client, first, second, pipeline_id=_metagenomics(), stub_drop_bracken=True
    )

    run = await _drive(client, run_id)

    assert run["status"] == "FAILED"
    assert ".bracken.tsv is missing" in run["log_tail"]
    typed = (await _results(client, run_id))["typed"]
    assert "taxonomic_profile" not in typed and "detection_inputs" not in typed


async def test_loading_again_does_not_duplicate_the_rows(
    client, valid_human_sample, stub_nextflow, reference_data
):
    run_id, _, _ = await _completed_run(client, valid_human_sample)
    before = _without_row_identity((await _results(client, run_id))["typed"])

    assert (await _retry(client, run_id)).status_code == 200

    assert _without_row_identity((await _results(client, run_id))["typed"]) == before


@pytest.fixture
def empty_reference_data(local_dirs, monkeypatch):
    monkeypatch.setenv(jackpot_refdata.DIR_ENV_VAR, str(local_dirs / "empty"))
    get_settings.cache_clear()
    yield local_dirs / "empty"
    get_settings.cache_clear()


async def test_launch_is_refused_until_the_database_is_installed(
    client, valid_human_sample, stub_nextflow, empty_reference_data
):
    sample_id = await _upload(client, valid_human_sample)

    response = await client.post(
        "/api/v1/pipelines/launch",
        json={
            "pipeline_id": _metagenomics(),
            "sample_ids": [sample_id],
            "project_id": 1,
            "parameters": {},
        },
    )

    assert response.status_code == 400
    error = response.json()["error"]
    assert error["code"] == "REFERENCE_DATA_MISSING"
    assert f"jackpot refdata --dir {empty_reference_data} fetch {DATABASE}" in error["message"]


async def test_the_run_is_pointed_at_the_installed_database_whatever_the_launch_says(
    client, valid_human_sample, stub_nextflow, reference_data
):
    run_id, run, _ = await _completed_run(
        client, valid_human_sample, refdata="/somewhere/else", read_length=100
    )

    received = _received(run)["params"]

    assert received["refdata"] == str(reference_data.resolve())
    assert received["read_length"] == 100  # an ordinary launch parameter still passes


async def test_composition_is_the_samples_own_and_its_reports_are_read_data(
    client, valid_human_sample, stub_nextflow, reference_data, monkeypatch
):
    run_id, _, (mine, theirs) = await _completed_run(client, valid_human_sample, samples=2)
    report = f"/api/v1/pipelines/{run_id}/outputs/kraken2/{{0}}_{DATABASE}.kraken2.report.txt"

    _as_reader_of(client, monkeypatch, mine)
    typed = (await _results(client, run_id))["typed"]
    assert {r["sample_id"] for r in typed["taxonomic_profile"]} == {mine}
    assert {r["sample_id"] for r in typed["detection_inputs"]} == {mine}
    assert (await client.get(report.format(mine))).status_code == 403

    _as_reader_of(client, monkeypatch, mine, reads=("sample:read_unscrubbed",))
    assert (await client.get(report.format(mine))).status_code == 200
    assert (await client.get(report.format(theirs))).status_code == 403


async def test_erasing_a_sample_removes_its_composition(
    client, valid_human_sample, stub_nextflow, reference_data
):
    run_id, run, [sample_id] = await _completed_run(client, valid_human_sample)
    pk = _pk(sample_id)

    await _tombstone(client, pk)
    assert (await _vacuum(client, pk)).status_code == 200

    outputs = Path(run["result_uri"])
    assert not [p for p in outputs.rglob(f"{sample_id}*") if p.is_file()]
    for table in ("taxonomic_profile", "detection_inputs"):
        assert not execute_query(f"SELECT 1 FROM {table} WHERE sample_id = :s", {"s": sample_id})
    report = await _deletion_report(client, pk)
    assert (report["content_erased"], report["run_outputs_not_found"]) == (True, [])


@pytest.mark.real_nextflow
async def test_real_nextflow_profiles_the_mock_community(client, valid_human_sample, monkeypatch):
    reads = [FIXTURE / "mock" / f"ERR2984773_R{mate}.fastq.gz" for mate in (1, 2)]
    missing = [r.name for r in reads if not r.is_file()]
    assert not missing, f"fetch the fixture first: {FIXTURE / 'fetch.sh'} mock"
    # Colima shares only $HOME with its containers, so tmp_path will not do.
    root = Path(tempfile.mkdtemp(prefix=".e2e-", dir=REPO_ROOT))
    try:
        _use_local_dirs(monkeypatch, root)
        # The installed database, wherever `jackpot refdata` put it.
        installed = get_settings().reference_data_dir
        assert jackpot_refdata.is_installed(DATABASE, Path(installed).expanduser()), (
            f"install the database first: jackpot refdata fetch {DATABASE}"
        )
        sample_id = f"MOCK-{uuid.uuid4().hex[:8]}"
        metadata = {k: v for k, v in valid_human_sample.items() if k != "fastq_r1_uri"}
        response = await client.post(
            "/api/v1/ingest/upload",
            data={
                "metadata": json.dumps(
                    metadata
                    | SITE_METADATA
                    | {"sequencing_instrument": "Illumina MiSeq", "sample_id": sample_id}
                )
            },
            files={
                f"fastq_r{mate}": (path.name, path.read_bytes())
                for mate, path in enumerate(reads, 1)
            },
        )
        assert response.status_code == 201, response.text
        started = time.monotonic()
        run_id = await _launch(client, sample_id, pipeline_id=_metagenomics())

        run = await _drive(client, run_id, timeout=3600)

        elapsed = time.monotonic() - started
        assert run["status"] == "COMPLETED", run["log_tail"]
        typed = (await _results(client, run_id))["typed"]
        found = {r["taxon_name"]: r["abundance_percent"] for r in typed["taxonomic_profile"]}
        # The eight bacteria of the ZymoBIOMICS even community: each near 12% of the DNA.
        # Bracken puts them at 8 to 19% (the capped database skews Kraken2's own counts).
        expected = {
            "Salmonella enterica",
            "Pseudomonas aeruginosa",
            "Bacillus spizizenii",
            "Enterococcus faecalis",
            "Listeria monocytogenes",
            "Limosilactobacillus fermentum",
            "Staphylococcus aureus",
            "Escherichia coli",
        }
        assert expected <= set(found)
        assert all(5 < found[name] < 25 for name in expected), found
        [inputs] = typed["detection_inputs"]
        print(f"metagenomics run took {elapsed:.0f}s: {inputs}")
        # Kraken2 measured 12.8% unclassified when the fixture was cut; allow for the database.
        assert 0.05 < inputs["unclassified_fraction"] < 0.25
        assert inputs["batch"] == "M00779:261:000000000-BBYBB"  # the MiSeq run, from the read name
        assert inputs["library_index"] is None  # ENA's read names carry none
    finally:
        clear_cache()
        shutil.rmtree(root, ignore_errors=True)
