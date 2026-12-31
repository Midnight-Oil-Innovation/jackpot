"""Ticket #467: a collection site's samples are run and read over time.

Seam: the HTTP API, with a stub ``nextflow`` on PATH. It hands the scrubber's and
the isolate/metagenomics stubs of the earlier tickets the run they are for, and
adds what this ticket's pipeline writes: the k-mer vector, which is the real
``bin/kmer_vector.py`` run on real reads, and MEGAHIT's figures. The Kraken2 and
Bracken output is the real one the metagenomics tests use. The last test is
opt-in, real Nextflow on the Copenhagen series; ``pipelines/nextflow/metagenomics/
fixture/README.md`` says how to fetch it.

    uv run pytest -m real_nextflow tests/test_site_series.py --no-cov -s
"""

# ruff: noqa: F811 - the fixtures imported below are used as arguments
from __future__ import annotations

import csv
import json
import math
import os
import re
import shutil
import sys
import tempfile
import uuid
from datetime import date, timedelta
from pathlib import Path

import jackpot_refdata
import pytest
import test_local_pipeline_runner
import test_scrubber_run
from test_local_pipeline_runner import (  # noqa: F401
    FIXTURE as UPLOAD_FIXTURE,
)
from test_local_pipeline_runner import (  # noqa: F401 - fixtures, used by name
    R1,
    R2,
    REPO_ROOT,
    _clean_local_runs,
    _drive,
    _launch,
    _received,
    _upload,
    _use_local_dirs,
    local_dirs,
)
from test_metagenomics_fixture import _series as _fixture_series
from test_metagenomics_pipeline import (  # noqa: F401
    DATABASE,
    SITE_METADATA,
    _metagenomics,
    reference_data,
)
from test_run_results import (
    _as_reader_of,
    _make_user,
    _pk,
    _results,
    _retry,
    _tombstone,
)
from test_streamlit_pages import (  # noqa: F401
    _reload_page,
    fake_client,
    stubbed_streamlit,
)

from backend.config import get_settings
from backend.database import execute_query, execute_write
from backend.storage.factory import clear_cache

PIPELINE = REPO_ROOT / "pipelines" / "nextflow" / "metagenomics"
METAGENOMICS = REPO_ROOT / "pipelines/tests/fixtures/metagenomics"
FIXTURE = PIPELINE / "fixture"
KMER_DIMENSIONS = 2080

# Stands in for `nextflow run`. Everything but the scrubber and what this ticket
# adds is the earlier tickets' stub, run unchanged.
DISPATCHER = f"""#!{sys.executable}
import csv, json, subprocess, sys
from pathlib import Path

args = sys.argv[1:]
value = lambda flag: args[args.index(flag) + 1]
params = json.loads(Path(value("-params-file")).read_text())
name = Path(value("run")).name
stub = Path(__file__).resolve().parent / ("scrubber-stub" if name == "scrubber" else "other-stub")
done = subprocess.run([sys.executable, str(stub), *args], check=False)
if done.returncode or name != "metagenomics":
    sys.exit(done.returncode)

outdir = Path(params["outdir"])
with open(params["input"], newline="") as handle:
    rows = list(csv.DictReader(handle))
for row in rows:
    sample = row["sample"]
    # The pipeline computes the vector only for a sample the platform says is scrubbed.
    if row["scrubbed"] == "true" or params.get("stub_kmer_for_all"):
        if not params.get("stub_no_kmer"):
            (outdir / "kmer").mkdir(exist_ok=True)
            out = outdir / "kmer" / (sample + ".kmer.json")
            subprocess.run(
                [sys.executable, "-I", {str(PIPELINE / "bin" / "kmer_vector.py")!r},
                 {str(UPLOAD_FIXTURE / R1)!r}, {str(UPLOAD_FIXTURE / R2)!r}, str(out)],
                check=True,
            )
            if params.get("stub_short_kmer"):
                data = json.loads(out.read_text())
                data["vector"] = data["vector"][:-1]
                out.write_text(json.dumps(data))
    if params.get("assemble"):
        (outdir / "megahit").mkdir(exist_ok=True)
        # What MEGAHIT and the mapping step wrote for 100,000 pairs of ERR3562861.
        (outdir / "megahit" / (sample + ".assembly.json")).write_text(
            Path({str(METAGENOMICS / "megahit.assembly.json")!r}).read_text()
        )
        (outdir / "megahit" / (sample + ".contigs.fa.gz")).write_bytes(b"")
"""


@pytest.fixture
def stub_nextflow(local_dirs, monkeypatch):
    bin_dir = local_dirs / "bin"
    bin_dir.mkdir()
    for file, source in (
        ("other-stub", test_local_pipeline_runner.STUB_NEXTFLOW),
        ("scrubber-stub", test_scrubber_run.STUB_NEXTFLOW),
        ("nextflow", DISPATCHER),
    ):
        (bin_dir / file).write_text(source)
        (bin_dir / file).chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_dir), prepend=":")


@pytest.fixture
def scrubber():
    """The id of a catalog row that runs the scrubber, which needs no database here."""
    pipeline_id = test_scrubber_run._catalog("scrubber")
    yield pipeline_id
    execute_write("DELETE FROM pipeline_runs WHERE pipeline_catalog_id = :id", {"id": pipeline_id})
    execute_write("DELETE FROM pipeline_catalog WHERE id = :id", {"id": pipeline_id})


async def _scrubbed_sample(client, metadata, scrubber_id, **counts) -> str:
    sample_id = await _upload(client, metadata | SITE_METADATA)
    run_id = await _launch(
        client, sample_id, pipeline_id=scrubber_id, **({"stub_counts": counts} if counts else {})
    )
    assert (await _drive(client, run_id))["status"] == "COMPLETED"
    return sample_id


async def _inputs(client, run_id: str) -> dict:
    [row] = (await _results(client, run_id))["typed"]["detection_inputs"]
    return row


async def test_a_scrubbed_sample_has_a_vector_of_fixed_length_and_the_scrubbers_counts(
    client, valid_human_sample, stub_nextflow, reference_data, scrubber
):
    sample_id = await _scrubbed_sample(
        client,
        valid_human_sample,
        scrubber,
        reads_in=2000,  # Hostile counts reads: 1000 pairs
        reads_out=1980,
        reads_removed=20,
    )

    run_id = await _launch(client, sample_id, pipeline_id=_metagenomics())
    run = await _drive(client, run_id)

    assert run["status"] == "COMPLETED", run["log_tail"]
    [row] = _received(run)["samples"]
    assert row["scrubbed"] == "true"
    inputs = await _inputs(client, run_id)
    assert len(inputs["kmer_vector"]) == KMER_DIMENSIONS
    assert sum(inputs["kmer_vector"]) == pytest.approx(1.0)
    assert inputs["tool_versions"]["kmer_vector"] == "k=6, canonical, 2080 dimensions"
    # What the scrubber reported for this sample, whichever aligner it used.
    assert (inputs["host_reads_removed"], inputs["host_depleted_reads"]) == (10, 990)


async def test_an_unscrubbed_sample_has_no_vector_even_if_the_pipeline_wrote_one(
    client, valid_human_sample, stub_nextflow, reference_data
):
    sample_id = await _upload(client, valid_human_sample | SITE_METADATA)

    run_id = await _launch(client, sample_id, pipeline_id=_metagenomics(), stub_kmer_for_all=True)
    run = await _drive(client, run_id)

    assert run["status"] == "COMPLETED", run["log_tail"]
    assert _received(run)["samples"][0]["scrubbed"] == "false"
    inputs = await _inputs(client, run_id)
    assert inputs["kmer_vector"] is None
    assert "kmer_vector" not in inputs["tool_versions"]
    assert (inputs["host_reads_removed"], inputs["host_depleted_reads"]) == (None, None)


async def test_a_scrubbed_sample_whose_vector_never_arrived_fails_the_load(
    client, valid_human_sample, stub_nextflow, reference_data, scrubber
):
    sample_id = await _scrubbed_sample(client, valid_human_sample, scrubber)

    run_id = await _launch(client, sample_id, pipeline_id=_metagenomics(), stub_no_kmer=True)
    run = await _drive(client, run_id)

    assert run["status"] == "FAILED"
    assert f"kmer/{sample_id}.kmer.json is missing" in run["log_tail"]


async def test_a_vector_of_the_wrong_length_is_refused(
    client, valid_human_sample, stub_nextflow, reference_data, scrubber
):
    sample_id = await _scrubbed_sample(client, valid_human_sample, scrubber)

    run_id = await _launch(client, sample_id, pipeline_id=_metagenomics(), stub_short_kmer=True)
    run = await _drive(client, run_id)

    assert run["status"] == "FAILED"
    assert "2080" in run["log_tail"]


async def test_loading_a_scrubbed_run_again_changes_nothing(
    client, valid_human_sample, stub_nextflow, reference_data, scrubber
):
    sample_id = await _scrubbed_sample(client, valid_human_sample, scrubber)
    run_id = await _launch(client, sample_id, pipeline_id=_metagenomics())
    assert (await _drive(client, run_id))["status"] == "COMPLETED"
    before = await _inputs(client, run_id)

    assert (await _retry(client, run_id)).status_code == 200

    after = await _inputs(client, run_id)
    assert {k: v for k, v in after.items() if k != "id"} == {
        k: v for k, v in before.items() if k != "id"
    }


async def test_assembly_figures_are_loaded_when_the_launch_asked_for_assembly(
    client, valid_human_sample, stub_nextflow, reference_data
):
    sample_id = await _upload(client, valid_human_sample | SITE_METADATA)

    run_id = await _launch(client, sample_id, pipeline_id=_metagenomics(), assemble=True)
    run = await _drive(client, run_id)

    assert run["status"] == "COMPLETED", run["log_tail"]
    assert _received(run)["params"]["assemble"] is True
    inputs = await _inputs(client, run_id)
    # 5,114 of 193,368 reads mapped back onto 555 contigs.
    assert inputs["contig_n50"] == 430
    assert inputs["fraction_assembled"] == pytest.approx(0.026447, abs=1e-6)
    assert inputs["tool_versions"]["megahit"] == "r20261126"


async def test_without_the_assembly_switch_there_are_no_assembly_figures(
    client, valid_human_sample, stub_nextflow, reference_data
):
    sample_id = await _upload(client, valid_human_sample | SITE_METADATA)

    run_id = await _launch(client, sample_id, pipeline_id=_metagenomics())
    run = await _drive(client, run_id)

    assert run["status"] == "COMPLETED", run["log_tail"]
    inputs = await _inputs(client, run_id)
    assert (inputs["contig_n50"], inputs["fraction_assembled"]) == (None, None)
    assert "megahit" not in inputs["tool_versions"]


def test_assembly_is_a_launch_parameter_that_defaults_off():
    # What the launch's `assemble` is checked against when no one sets it.
    assert "params.assemble = false" in (PIPELINE / "main.nf").read_text()


# ── the site view ────────────────────────────────────────────────────────────────

SERIES = "/api/v1/pipelines/site-series"
# The 15 species of the mock community's Bracken table outside the ten most abundant:
# 0.188% of reads, summing its last column by hand.
OTHER_SPECIES_PERCENT = 0.188


async def _site_samples(client, metadata, dates, site="plant-a") -> list[str]:
    """One uploaded sample per date, at ``site``."""
    return [
        await _upload(client, metadata | SITE_METADATA | {"wwtp_name": site, "date_collected": d})
        for d in dates
    ]


async def _series(client, site="plant-a") -> dict:
    response = await client.get(SERIES, params={"site": site})
    assert response.status_code == 200, response.text
    return response.json()["data"]


async def test_the_site_view_shows_composition_and_unclassified_fraction_over_time(
    client, valid_human_sample, stub_nextflow, reference_data
):
    # Uploaded out of order: the view is by collection date.
    ids = await _site_samples(
        client, valid_human_sample, ["2026-01-12", "2026-01-05", "2026-01-09"]
    )
    [other] = await _site_samples(client, valid_human_sample, ["2026-01-15"], site="plant-b")
    run_id = await _launch(client, *ids, other, pipeline_id=_metagenomics())
    assert (await _drive(client, run_id))["status"] == "COMPLETED"

    series = await _series(client)

    assert series["site"] == "plant-a"
    assert [s["collection_date"] for s in series["samples"]] == [
        "2026-01-05",
        "2026-01-09",
        "2026-01-12",
    ]
    assert {s["sample_id"] for s in series["samples"]} == set(ids)
    first = series["samples"][0]
    assert first["unclassified_fraction"] == pytest.approx(0.1277, abs=1e-4)
    assert first["total_reads"] == 31709 + 216601
    assert first["platform"] == "NovaSeq 6000"
    # The most abundant species of the mock community's Bracken table, by eye.
    assert series["taxa"][0] == "Salmonella enterica"
    assert len(series["taxa"]) == 10
    assert set(first["abundance"]) == set(series["taxa"])
    assert first["abundance"]["Salmonella enterica"] == 18.836
    # The other 15 of the 25 species the table lists, from the table itself.
    assert first["other_percent"] == pytest.approx(OTHER_SPECIES_PERCENT, abs=1e-3)


async def test_a_series_spans_runs_and_a_sample_run_twice_appears_once(
    client, valid_human_sample, stub_nextflow, reference_data
):
    early, late = await _site_samples(client, valid_human_sample, ["2026-01-08", "2026-01-15"])
    first = await _launch(client, early, pipeline_id=_metagenomics())
    assert (await _drive(client, first))["status"] == "COMPLETED"
    second = await _launch(client, early, late, pipeline_id=_metagenomics())
    assert (await _drive(client, second))["status"] == "COMPLETED"

    series = await _series(client)

    assert [s["sample_id"] for s in series["samples"]] == [early, late]
    assert {s["run_id"] for s in series["samples"]} == {second}


async def test_a_site_nobody_has_run_is_an_empty_series_not_an_error(client):
    series = await _series(client, site="nowhere")

    assert series == {"site": "nowhere", "taxa": [], "samples": []}


async def test_the_site_view_leaves_out_samples_the_caller_cannot_read(
    client, valid_human_sample, stub_nextflow, reference_data, monkeypatch
):
    mine, theirs = await _site_samples(client, valid_human_sample, ["2026-01-08", "2026-01-15"])
    run_id = await _launch(client, mine, theirs, pipeline_id=_metagenomics())
    assert (await _drive(client, run_id))["status"] == "COMPLETED"

    _as_reader_of(client, monkeypatch, mine)
    series = await _series(client)

    assert [s["sample_id"] for s in series["samples"]] == [mine]
    assert theirs not in json.dumps(series)


async def test_the_site_view_gives_nothing_without_access_to_the_run(
    client, valid_human_sample, stub_nextflow, reference_data, monkeypatch
):
    [mine] = await _site_samples(client, valid_human_sample, ["2026-01-08"])
    run_id = await _launch(client, mine, pipeline_id=_metagenomics())
    assert (await _drive(client, run_id))["status"] == "COMPLETED"

    email = f"nobody-{uuid.uuid4().hex[:8]}@example.org"
    _make_user(email)
    monkeypatch.setenv("MOCK_USER_EMAIL", email)
    get_settings.cache_clear()

    assert (await _series(client))["samples"] == []


async def test_an_erased_sample_leaves_the_series(
    client, valid_human_sample, stub_nextflow, reference_data
):
    keep, erase = await _site_samples(client, valid_human_sample, ["2026-01-08", "2026-01-15"])
    run_id = await _launch(client, keep, erase, pipeline_id=_metagenomics())
    assert (await _drive(client, run_id))["status"] == "COMPLETED"

    await _tombstone(client, _pk(erase))

    assert [s["sample_id"] for s in (await _series(client))["samples"]] == [keep]


def _spike() -> dict:
    with (FIXTURE / "spike.tsv").open(newline="") as handle:
        [row] = csv.DictReader(handle, delimiter="\t")
    return row


def test_the_spike_is_a_recorded_edit_of_the_last_baseline_sample():
    spike, rows = _spike(), _fixture_series("copenhagen")
    base = rows[-1]

    assert spike["base_run"] == base["run"]
    assert spike["site"] == base["site"] == "copenhagen-lynetten"
    assert spike["instrument"] == base["instrument"]
    # A week after the last baseline sample, and 2.0% of its pairs swapped.
    assert date.fromisoformat(spike["collected"]) - date.fromisoformat(base["collected"]) == (
        timedelta(days=7)
    )
    assert (int(spike["pairs"]), int(spike["replaced_pairs"])) == (int(base["pairs"]), 20000)
    for column in ("genome_md5", "md5_r1", "md5_r2"):
        assert re.fullmatch(r"[0-9a-f]{32}", spike[column]), column


async def test_every_sample_of_the_series_and_the_spike_carry_the_site_key(
    client, valid_human_sample, stub_nextflow, reference_data
):
    """Uploaded the way the fixture README says: the series' site as ``wwtp_name`` and
    its collection date. One run over all eleven; the view then holds the whole series."""
    rows = _fixture_series("copenhagen")
    spike = _spike()
    uploaded = []
    for row in [*rows, {"run": spike["sample_id"], **spike}]:
        assert row["site"], row["run"]
        uploaded.append(
            await _upload(
                client,
                valid_human_sample
                | {
                    "wwtp_name": row["site"],
                    "date_collected": row["collected"],
                    "date_sequenced": "2026-02-01",
                    "sequencing_instrument": row["instrument"],
                },
                sample_id=row["run"],
            )
        )
    run_id = await _launch(client, *uploaded, pipeline_id=_metagenomics())
    assert (await _drive(client, run_id))["status"] == "COMPLETED"

    inputs = (await _results(client, run_id))["typed"]["detection_inputs"]
    series = await _series(client, site="copenhagen-lynetten")

    assert {r["collection_site_key"] for r in inputs} == {"copenhagen-lynetten"}
    assert len(inputs) == 11
    assert [s["sample_id"] for s in series["samples"]] == [
        *(r["run"] for r in rows),
        spike["sample_id"],
    ]
    assert series["samples"][-1]["collection_date"] == "2016-01-12"


def test_the_site_page_draws_the_series(stubbed_streamlit, fake_client):
    sample = {
        "sample_id": "S1",
        "run_id": "r1",
        "collection_date": "2026-01-08",
        "total_reads": 1000,
        "unclassified_fraction": 0.3,
        "platform": "NovaSeq 6000",
        "batch": None,
        "host_reads_removed": None,
        "host_depleted_reads": None,
        "abundance": {"Escherichia coli": 12.5},
        "other_percent": 3.0,
    }
    fake_client.canned[("GET", "/api/v1/wastewater/sites")] = ["plant-a"]
    fake_client.canned[("GET", SERIES)] = {
        "site": "plant-a",
        "taxa": ["Escherichia coli"],
        "samples": [sample],
    }

    _reload_page("frontend.pages.wastewater_site")

    drawn = [name for name, *_ in stubbed_streamlit.calls]
    assert drawn.count("altair_chart") == 2  # composition, unclassified fraction
    assert ("GET", SERIES, {"site": "plant-a"}) in fake_client.calls


def _hellinger(p: list[float], q: list[float]) -> float:
    """Distance between two frequency vectors, 0 (same) to 1 (nothing in common)."""
    return math.sqrt(sum((math.sqrt(a) - math.sqrt(b)) ** 2 for a, b in zip(p, q, strict=True)) / 2)


@pytest.mark.real_nextflow
async def test_real_nextflow_runs_the_copenhagen_series_and_its_spike(
    client, valid_human_sample, monkeypatch
):
    """Scrub, then profile, the ten Lynetten samples and the spiked one, for real.

    Needs the fixture (``fetch.sh copenhagen`` then ``spike.py``), the Kraken2 database
    and the human reference, all installed with ``jackpot refdata fetch``. Takes hours
    the first time, in the scrubber's index build, and about an hour after.
    """
    rows = [*_fixture_series("copenhagen"), {"run": "COPENHAGEN-SPIKE", **_spike()}]
    reads = {
        row["run"]: [
            (FIXTURE / ("copenhagen-spike" if row["run"].endswith("SPIKE") else "copenhagen"))
            / f"{row['run']}_R{mate}.fastq.gz"
            for mate in (1, 2)
        ]
        for row in rows
    }
    missing = [path.name for pair in reads.values() for path in pair if not path.is_file()]
    assert not missing, f"fetch the fixture first (fetch.sh copenhagen, spike.py): {missing}"
    reference = Path(
        os.environ.get("JACKPOT_REFERENCE_DATA_DIR", "~/.jackpot/refdata")
    ).expanduser()
    for name in (DATABASE, "human-chm13v2"):
        if not jackpot_refdata.is_installed(name, reference):
            pytest.skip(f"run `jackpot refdata fetch {name}` first")
    # Colima shares only $HOME with its containers, so tmp_path will not do.
    root = Path(tempfile.mkdtemp(prefix=".e2e-", dir=REPO_ROOT))
    try:
        _use_local_dirs(monkeypatch, root)
        monkeypatch.setenv("JACKPOT_REFERENCE_DATA_DIR", str(reference))
        get_settings.cache_clear()
        metadata = {k: v for k, v in valid_human_sample.items() if k != "fastq_r1_uri"}
        for row in rows:
            response = await client.post(
                "/api/v1/ingest/upload",
                data={
                    "metadata": json.dumps(
                        metadata
                        | {
                            "sample_id": row["run"],
                            "wwtp_name": row["site"],
                            "date_collected": row["collected"],
                            "date_sequenced": "2026-02-01",
                            "sequencing_instrument": row["instrument"],
                        }
                    )
                },
                files={
                    f"fastq_r{mate}": (path.name, path.read_bytes())
                    for mate, path in enumerate(reads[row["run"]], 1)
                },
            )
            assert response.status_code == 201, response.text
        ids = [row["run"] for row in rows]
        [scrubber_row] = execute_query(
            "SELECT id FROM pipeline_catalog WHERE pipeline_name = 'jackpot-scrubber'"
        )
        scrubbed = await _drive(
            client, await _launch(client, *ids, pipeline_id=scrubber_row["id"]), timeout=6 * 3600
        )
        assert scrubbed["status"] == "COMPLETED", scrubbed["log_tail"]
        run_id = await _launch(client, *ids, pipeline_id=_metagenomics())

        run = await _drive(client, run_id, timeout=3600 * 3)

        assert run["status"] == "COMPLETED", run["log_tail"]
        typed = (await _results(client, run_id))["typed"]
        vectors = {r["sample_id"]: r["kmer_vector"] for r in typed["detection_inputs"]}
        assert set(vectors) == set(ids)
        assert {len(v) for v in vectors.values()} == {KMER_DIMENSIONS}
        series = await _series(client, site="copenhagen-lynetten")
        assert [s["sample_id"] for s in series["samples"]] == ids  # by date: the spike is last
        # Vibrio cholerae is the spike, and only the spike has it.
        cholerae = {
            r["sample_id"]: r["abundance_percent"]
            for r in typed["taxonomic_profile"]
            if r["taxon_name"] == "Vibrio cholerae"
        }
        print("Vibrio cholerae, percent of classified reads:", cholerae)
        assert set(cholerae) == {"COPENHAGEN-SPIKE"}
        # The k-mer vector is not the feature that finds it: print where it falls.
        baseline = ids[:9]
        mean = [sum(vectors[b][i] for b in baseline) / 9 for i in range(KMER_DIMENSIONS)]
        distance = {sid: _hellinger(vectors[sid], mean) for sid in ids}
        print("Hellinger distance to the mean of the first nine:", distance)
    finally:
        clear_cache()
        shutil.rmtree(root, ignore_errors=True)
