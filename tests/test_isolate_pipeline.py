"""Tickets #463, #464 and #465 — the isolate pipeline's results are loaded and served.

#463 is the assembly metrics, #464 the species call and contamination estimate,
#465 the MLST type and the AMRFinderPlus calls.

Seam: the HTTP API, with the stub ``nextflow`` of ``test_local_pipeline_runner``
writing a real QUAST report. The last test is opt-in: real Nextflow and tools on
the fixture that ``pipelines/nextflow/isolate/fixture/fetch.sh`` fetches, with the
databases installed by ``jackpot refdata``.

    uv run pytest -m real_nextflow tests/test_isolate_pipeline.py --no-cov -s

It needs the kraken2-standard-8gb, mlst and amrfinderplus databases, from
``jackpot refdata fetch`` in the directory ``JACKPOT_REFERENCE_DATA_DIR`` names
(default ``~/.jackpot/refdata``). It launches with ``screening=false``: commec takes
about a day per bacterial genome (``test_commec_screening.py`` has the real screen).
"""

# ruff: noqa: F811 — the fixtures imported below are used as arguments
from __future__ import annotations

import collections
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
from backend.storage.factory import clear_cache

FIXTURE = REPO_ROOT / "pipelines" / "nextflow" / "isolate" / "fixture"


@pytest.fixture(autouse=True)
def installed_reference_data(request, tmp_path, monkeypatch):
    """Every database the isolate pipeline needs, present as far as the launch check can tell.

    Not for the real run, which reads the databases `jackpot refdata` installed.
    """
    if request.node.get_closest_marker("real_nextflow"):
        yield None
        return
    root = tmp_path / "refdata"
    for name, entry in jackpot_refdata.CATALOG.items():
        for file in entry.files:
            path = root / name / file
            path.mkdir(parents=True) if file.endswith("/") else (
                path.parent.mkdir(parents=True, exist_ok=True),
                path.touch(),
            )
    monkeypatch.setenv(jackpot_refdata.DIR_ENV_VAR, str(root))
    get_settings.cache_clear()
    yield root


def install_commec(root: Path) -> None:
    """A reference data directory in which ``commec`` counts as installed.

    The isolate pipeline screens its contigs, so a launch is refused until the
    databases are there; only the real_nextflow test uses the real ones.
    """
    for name in jackpot_refdata.CATALOG["commec"].files:
        path = root / "commec" / name
        if name.endswith("/"):
            path.mkdir(parents=True, exist_ok=True)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"")
    get_settings.cache_clear()


def _isolate() -> int:
    return execute_query("SELECT id FROM pipeline_catalog WHERE pipeline_name = 'jackpot-isolate'")[
        0
    ]["id"]


async def _completed_run(client, metadata, samples: int = 1) -> tuple[str, dict, list[str]]:
    ids = [await _upload(client, metadata) for _ in range(samples)]
    run_id = await _launch(client, *ids, pipeline_id=_isolate())
    run = await _drive(client, run_id)
    assert run["status"] == "COMPLETED", run["log_tail"]
    return run_id, run, ids


async def test_results_give_genome_size_contigs_n50_and_gc(
    client, valid_human_sample, stub_nextflow
):
    run_id, _, [sample_id] = await _completed_run(client, valid_human_sample)

    [row] = (await _results(client, run_id))["typed"]["assembly_qc"]

    # The numbers in the report file, read by eye.
    assert row["sample_id"] == sample_id
    assert row["total_length"] == 2873414
    assert row["num_contigs"] == 20
    assert row["largest_contig"] == 1241252
    assert row["n50"] == 605839
    assert row["l50"] == 2
    assert row["gc_percent"] == 32.63
    assert (row["tool_name"], row["assembly_method"]) == ("QUAST", "shovill")
    # QUAST reports N's per 100 kbp, a rate; it is not a count of N bases.
    assert row["n_count"] is None


async def test_results_give_the_sequence_type_and_the_versions_that_made_it(
    client, valid_human_sample, stub_nextflow
):
    run_id, _, [sample_id] = await _completed_run(client, valid_human_sample)

    [row] = (await _results(client, run_id))["typed"]["typing_results"]

    # `mlst` on NCBI's assembly of SRR7706409: the USA300 lineage.
    assert row["sample_id"] == sample_id
    assert (row["scheme"], row["sequence_type"]) == ("saureus", "8")
    assert row["allele_calls"] == {
        "arcC": "3", "aroE": "3", "glpF": "1", "gmk": "1", "pta": "4", "tpi": "4", "yqiL": "3"
    }  # fmt: skip
    # The tool's and the database's own versions, not the pipeline's 1.0.0.
    assert (row["tool_name"], row["tool_version"]) == ("mlst", "2.35.0")
    assert row["scheme_version"] == "2025-12-29"


async def test_results_list_resistance_virulence_and_stress_genes(
    client, valid_human_sample, stub_nextflow
):
    run_id, _, _ = await _completed_run(client, valid_human_sample)

    genes = (await _results(client, run_id))["typed"]["amr_results"]

    # `amrfinder --plus` on NCBI's assembly of SRR7706409, counted by eye from its report.
    assert collections.Counter(g["element_type"] for g in genes) == {
        "AMR": 13,
        "STRESS": 2,
        "VIRULENCE": 19,
    }
    by_symbol = {g["gene_symbol"]: g for g in genes}
    mec_a = by_symbol["mecA"]
    assert (mec_a["drug_class"], mec_a["drug"]) == ("BETA-LACTAM", "METHICILLIN")
    assert (mec_a["identity_percent"], mec_a["coverage_percent"]) == (100.0, 100.0)
    assert (mec_a["contig_id"], mec_a["start_pos"], mec_a["end_pos"], mec_a["strand"]) == (
        "RIXP01000001.1", 11544, 13547, "+"
    )  # fmt: skip
    assert mec_a["method"] == "EXACTX"
    assert by_symbol["lukF-PV"]["element_type"] == "VIRULENCE"
    assert by_symbol["cadD"]["element_type"] == "STRESS"
    # A gene with an internal stop is reported, and says so.
    assert by_symbol["ant(6)-Ia"]["method"] == "INTERNAL_STOP"
    # Neither the pipeline's version nor an empty one.
    assert {(g["tool_name"], g["tool_version"]) for g in genes} == {("amrfinderplus", "4.2.7")}
    assert {g["reference_database"] for g in genes} == {"AMRFinderPlus 2026-10-29.1"}


@pytest.mark.parametrize("tool", ["mlst", "amrfinderplus"])
async def test_a_sample_without_a_typing_or_amr_report_fails_the_load(
    client, valid_human_sample, stub_nextflow, tool
):
    first = await _upload(client, valid_human_sample)
    second = await _upload(client, valid_human_sample)
    run_id = await _launch(
        client, first, second, pipeline_id=_isolate(), **{f"stub_drop_{tool}": 1}
    )

    run = await _drive(client, run_id)

    assert run["status"] == "FAILED"
    assert f"{tool}/" in run["log_tail"]
    assert "is missing" in run["log_tail"]
    assert not (await _results(client, run_id))["typed"]


async def test_a_blank_tool_version_fails_the_load(client, valid_human_sample, stub_nextflow):
    # A version the tool could not report must not load as if it were known.
    sample = await _upload(client, valid_human_sample)
    run_id = await _launch(client, sample, pipeline_id=_isolate(), stub_blank_versions=1)

    run = await _drive(client, run_id)

    assert run["status"] == "FAILED"
    assert "tool_version" in run["log_tail"]
    assert not (await _results(client, run_id))["typed"]


async def test_loading_again_does_not_duplicate_the_calls(
    client, valid_human_sample, stub_nextflow
):
    run_id, _, _ = await _completed_run(client, valid_human_sample)
    before = (await _results(client, run_id))["typed"]
    assert len(before["amr_results"]) == 34

    assert (await _retry(client, run_id)).status_code == 200

    assert (await _results(client, run_id))["typed"] == before


async def test_the_pipeline_is_told_where_the_reference_data_is(
    client, valid_human_sample, stub_nextflow, installed_reference_data
):
    # A launch parameter must not point the pipeline at another directory.
    sample = await _upload(client, valid_human_sample)
    run_id = await _launch(client, sample, pipeline_id=_isolate(), refdata="/etc")

    run = await _drive(client, run_id)

    received = json.loads((Path(run["result_uri"]) / "received.json").read_text())
    assert received["params"]["refdata"] == str(installed_reference_data.resolve())


async def test_launch_is_refused_until_mlst_and_amrfinderplus_are_installed(
    client, valid_human_sample, stub_nextflow, installed_reference_data
):
    sample = await _upload(client, valid_human_sample)
    shutil.rmtree(installed_reference_data / "mlst")

    response = await client.post(
        "/api/v1/pipelines/launch",
        json={
            "pipeline_id": _isolate(),
            "sample_ids": [sample],
            "project_id": 1,
            "parameters": {},
        },
    )

    assert response.status_code == 400
    assert response.json()["error"]["detail"]["missing"] == ["mlst"]


async def test_a_sample_without_a_quast_report_fails_the_load(
    client, valid_human_sample, stub_nextflow
):
    first = await _upload(client, valid_human_sample)
    second = await _upload(client, valid_human_sample)
    run_id = await _launch(client, first, second, pipeline_id=_isolate(), stub_drop_quast=True)

    run = await _drive(client, run_id)

    assert run["status"] == "FAILED"
    assert "quast/report.tsv is missing" in run["log_tail"]
    assert "assembly_qc" not in (await _results(client, run_id))["typed"]


async def test_loading_again_does_not_duplicate_the_metrics(
    client, valid_human_sample, stub_nextflow
):
    run_id, _, _ = await _completed_run(client, valid_human_sample)
    before = (await _results(client, run_id))["typed"]

    assert (await _retry(client, run_id)).status_code == 200

    assert (await _results(client, run_id))["typed"] == before


async def test_contigs_are_sequence_data_owned_by_their_sample(
    client, valid_human_sample, stub_nextflow, monkeypatch
):
    run_id, _, (mine, theirs) = await _completed_run(client, valid_human_sample, samples=2)
    contigs = f"/api/v1/pipelines/{run_id}/outputs/assembly/{{0}}/shovill/{{0}}.contigs.fa"

    _as_reader_of(client, monkeypatch, mine)
    assert (await client.get(contigs.format(mine))).status_code == 403

    _as_reader_of(client, monkeypatch, mine, reads=("sample:read_unscrubbed",))
    assert (await client.get(contigs.format(mine))).status_code == 200
    assert (await client.get(contigs.format(theirs))).status_code == 403
    assert theirs not in json.dumps(await _results(client, run_id))


@pytest.mark.parametrize("pipeline", ["jackpot-plumbing", "jackpot-isolate"])
async def test_erasing_a_sample_removes_its_assembly(
    client, valid_human_sample, stub_nextflow, pipeline
):
    sample = await _upload(client, valid_human_sample)
    pipeline_id = execute_query(
        "SELECT id FROM pipeline_catalog WHERE pipeline_name = :n", {"n": pipeline}
    )[0]["id"]
    run_id = await _launch(client, sample, pipeline_id=pipeline_id)
    run = await _drive(client, run_id)
    pk = _pk(sample)

    await _tombstone(client, pk)
    assert (await _vacuum(client, pk)).status_code == 200

    outputs = Path(run["result_uri"])
    assert not [p for p in outputs.rglob(f"{sample}*") if p.is_file()]
    assert not list(outputs.glob("assembly/*/quast/report.tsv"))
    assert not list(outputs.glob("mlst/*")) + list(outputs.glob("amrfinderplus/*"))
    assert not execute_query("SELECT 1 FROM assembly_qc WHERE sample_id = :s", {"s": sample})
    report = await _deletion_report(client, pk)
    assert (report["content_erased"], report["run_outputs_not_found"]) == (True, [])


async def test_launch_without_the_kraken2_database_is_refused_with_the_fetch_command(
    client, valid_human_sample, stub_nextflow, installed_reference_data
):
    shutil.rmtree(installed_reference_data / "kraken2-standard-8gb")
    sample = await _upload(client, valid_human_sample)

    response = await client.post(
        "/api/v1/pipelines/launch",
        json={"pipeline_id": _isolate(), "sample_ids": [sample], "project_id": 1},
    )

    assert response.status_code == 400, response.text
    failure = response.json()["error"]
    assert failure["code"] == "REFERENCE_DATA_MISSING"
    assert failure["detail"]["command"].endswith("fetch kraken2-standard-8gb")


async def test_results_give_the_species_and_a_clean_isolate_reads_as_clean(
    client, valid_human_sample, stub_nextflow
):
    run_id, _, [sample_id] = await _completed_run(client, valid_human_sample)

    results = await _results(client, run_id)

    by_rank = {row["rank"]: row for row in results["typed"]["taxonomic_profile"]}
    species = by_rank["S"]
    assert (species["sample_id"], species["taxon_name"]) == (sample_id, "Staphylococcus aureus")
    assert (species["taxon_id"], species["read_count"]) == ("1280", 18606)
    assert species["abundance_percent"] == 99.02
    assert by_rank["G"]["taxon_name"] == "Staphylococcus"
    assert species["reference_database"] == "kraken2-standard-8gb 2026-10-22"
    # Neither report says which version wrote it; the pipeline's is not it.
    assert (species["tool_name"], species["tool_version"]) == ("bracken", None)
    [sample] = results["samples"]
    # 99.33% of the reads are in the top genus. Only 10.04% are at species level
    # in the raw Kraken2 report, which is not 90% contamination.
    assert sample["metrics"]["contamination_percent"] == 0.67
    assert sample["metrics"]["unclassified_percent"] == 2.96


def _bracken(*rows: tuple[float, str, str, int]) -> str:
    """Rows of (percent, rank, name, depth) as Bracken's report writes them."""
    return "".join(
        f"{percent:6.2f}\t{int(percent * 100)}\t0\t{rank}\t{n}\t{'  ' * depth}{name}\n"
        for n, (percent, rank, name, depth) in enumerate(rows, start=1)
    )


async def test_the_species_is_the_one_inside_the_top_genus(
    client, valid_human_sample, stub_nextflow
):
    # A 60% genus split between two species, and a 40% contaminant that is one.
    mixed = _bracken(
        (100.0, "R", "root", 0),
        (60.0, "G", "Escherichia", 1),
        (35.0, "S", "Escherichia coli", 2),
        (25.0, "S", "Escherichia albertii", 2),
        (40.0, "G", "Klebsiella", 1),
        (40.0, "S", "Klebsiella pneumoniae", 2),
    )
    sample = await _upload(client, valid_human_sample)
    run_id = await _launch(client, sample, pipeline_id=_isolate(), stub_bracken_report=mixed)
    run = await _drive(client, run_id)
    assert run["status"] == "COMPLETED", run["log_tail"]

    results = await _results(client, run_id)

    assert [r["taxon_name"] for r in results["typed"]["taxonomic_profile"]] == [
        "Escherichia",
        "Escherichia coli",
    ]
    assert results["samples"][0]["metrics"]["contamination_percent"] == 40.0


@pytest.mark.parametrize("tool", ["kraken2", "bracken"])
async def test_a_sample_without_a_classification_report_fails_the_load(
    client, valid_human_sample, stub_nextflow, tool
):
    sample = await _upload(client, valid_human_sample)
    run_id = await _launch(client, sample, pipeline_id=_isolate(), **{f"stub_drop_{tool}": 1})

    run = await _drive(client, run_id)

    assert run["status"] == "FAILED"
    assert f"{tool}/{sample}_report.txt is missing" in run["log_tail"]
    assert not (await _results(client, run_id))["typed"]


async def test_the_pipeline_is_told_where_the_reference_data_is(
    client, valid_human_sample, stub_nextflow, installed_reference_data
):
    # A launch parameter must not point the pipeline at another directory.
    sample = await _upload(client, valid_human_sample)
    run_id = await _launch(client, sample, pipeline_id=_isolate(), refdata="/etc")

    run = await _drive(client, run_id)

    received = json.loads((Path(run["result_uri"]) / "received.json").read_text())
    assert received["params"]["refdata"] == str(installed_reference_data.resolve())


@pytest.mark.real_nextflow
async def test_real_nextflow_assembles_and_types_the_isolate(
    client, valid_human_sample, monkeypatch
):
    reads = [FIXTURE / f"SRR7706409_R{mate}.fastq.gz" for mate in (1, 2)]
    missing = [r.name for r in reads if not r.is_file()]
    assert not missing, f"fetch the fixture first: {FIXTURE / 'fetch.sh'}"
    # Colima shares only $HOME with its containers, so tmp_path will not do.
    root = Path(tempfile.mkdtemp(prefix=".e2e-", dir=REPO_ROOT))
    try:
        _use_local_dirs(monkeypatch, root)
        sample_id = f"SA-{uuid.uuid4().hex[:8]}"
        metadata = {k: v for k, v in valid_human_sample.items() if k != "fastq_r1_uri"}
        response = await client.post(
            "/api/v1/ingest/upload",
            data={"metadata": json.dumps(metadata | {"sample_id": sample_id})},
            files={
                f"fastq_r{mate}": (path.name, path.read_bytes())
                for mate, path in enumerate(reads, 1)
            },
        )
        assert response.status_code == 201, response.text
        started = time.monotonic()
        run_id = await _launch(client, sample_id, pipeline_id=_isolate(), screening=False)

        run = await _drive(client, run_id, timeout=3600)

        elapsed = time.monotonic() - started
        assert run["status"] == "COMPLETED", run["log_tail"]
        [row] = (await _results(client, run_id))["typed"]["assembly_qc"]
        print(f"isolate run took {elapsed:.0f}s: {row}")
        # NCBI's assembly of the same isolate: 2.88 Mb, GC about 32.7%, N50 606 kb.
        assert 2_700_000 < row["total_length"] < 3_000_000
        assert 32 < row["gc_percent"] < 34
        assert row["num_contigs"] < 200
        assert row["n50"] > 50_000
        results = await _results(client, run_id)
        [sample] = results["samples"]
        print(f"species and contamination: {results['typed']['taxonomic_profile']}")
        print(sample["metrics"])
        [species] = [t for t in results["typed"]["taxonomic_profile"] if t["rank"] == "S"]
        assert species["taxon_name"] == "Staphylococcus aureus"
        # A pure isolate. 100 minus Kraken2's species share would be about 90.
        assert sample["metrics"]["contamination_percent"] < 5

        # Typed and screened on this assembly, not on NCBI's: the ST is the same
        # and the genes that make this isolate MRSA must be found.
        results = (await _results(client, run_id))["typed"]
        [typing] = results["typing_results"]
        assert (typing["scheme"], typing["sequence_type"]) == ("saureus", "8")
        genes = {g["gene_symbol"]: g for g in results["amr_results"]}
        assert {"mecA", "blaZ"} <= genes.keys()
        assert {g["element_type"] for g in genes.values()} == {"AMR", "STRESS", "VIRULENCE"}
        # Screening was switched off, and the run says so rather than saying nothing.
        [screen] = results["screening_results"]
        assert (screen["outcome"], screen["complete"]) == ("INCOMPLETE", False)
        assert "switched off" in screen["reason"]
        print(
            "genes:",
            collections.Counter(g["element_type"] for g in genes.values()),
            typing["tool_version"],
            typing["scheme_version"],
        )
    finally:
        clear_cache()
        shutil.rmtree(root, ignore_errors=True)
