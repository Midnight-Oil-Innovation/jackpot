"""Tickets #463 and #465 — the isolate pipeline's results are loaded and served.

#463 is the assembly metrics, #465 the MLST type and the AMRFinderPlus calls.

Seam: the HTTP API, with the stub ``nextflow`` of ``test_local_pipeline_runner``
writing a real QUAST report. The last test is opt-in: real Nextflow, Shovill and
QUAST on the fixture that ``pipelines/nextflow/isolate/fixture/fetch.sh`` fetches.

    uv run pytest -m real_nextflow tests/test_isolate_pipeline.py --no-cov -s

It needs the mlst and amrfinderplus databases, from ``jackpot refdata fetch`` in
the directory ``JACKPOT_REFERENCE_DATA_DIR`` names (default ``~/.jackpot/refdata``).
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
    run_id = await _launch(client, sample, pipeline_id=_isolate(), refdata_dir="/etc")

    run = await _drive(client, run_id)

    received = json.loads((Path(run["result_uri"]) / "received.json").read_text())
    assert received["params"]["refdata_dir"] == str(installed_reference_data.resolve())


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
        run_id = await _launch(client, sample_id, pipeline_id=_isolate())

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

        # Typed and screened on this assembly, not on NCBI's: the ST is the same
        # and the genes that make this isolate MRSA must be found.
        results = (await _results(client, run_id))["typed"]
        [typing] = results["typing_results"]
        assert (typing["scheme"], typing["sequence_type"]) == ("saureus", "8")
        genes = {g["gene_symbol"]: g for g in results["amr_results"]}
        assert {"mecA", "blaZ"} <= genes.keys()
        assert {g["element_type"] for g in genes.values()} == {"AMR", "STRESS", "VIRULENCE"}
        print(
            "genes:",
            collections.Counter(g["element_type"] for g in genes.values()),
            typing["tool_version"],
            typing["scheme_version"],
        )
    finally:
        clear_cache()
        shutil.rmtree(root, ignore_errors=True)
