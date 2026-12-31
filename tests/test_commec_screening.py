"""Ticket #469 — contigs are screened for sequences of concern and the flags are read back.

Seam: the HTTP API, with the stub ``nextflow`` of ``test_local_pipeline_runner``
writing a real commec 2.1.0 result (``tests/fixtures/commec``, see its README)
beside the contigs it screened. The last test is opt-in: real Nextflow, real
commec, real databases.

    uv run pytest -m real_nextflow tests/test_commec_screening.py --no-cov -s

What is asserted is what a reader of the results is told: which stages ran, and
that nothing short of every stage over every contig is ever reported as clear.
"""

# ruff: noqa: F811 — the fixtures imported below are used as arguments
from __future__ import annotations

import copy
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

import jackpot_refdata
import pytest
from test_isolate_pipeline import _isolate, install_commec, installed_reference_data  # noqa: F401
from test_local_pipeline_runner import (  # noqa: F401
    COMMEC_FIXTURES,
    REPO_ROOT,
    _clean_local_runs,
    _drive,
    _launch,
    _run,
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
from backend.database import execute_query, execute_write, reset_engine
from backend.storage.factory import clear_cache

FULL = json.loads((COMMEC_FIXTURES / "windows.full.output.json").read_text())
SKIPPED_TX = json.loads((COMMEC_FIXTURES / "windows.skip-tx.output.json").read_text())
FLAGGED_WINDOWS = {"RIXP01000011.1_w1-20707", "RIXP01000009.1_w1-39261"}
STAGES = ("biorisk", "protein_taxonomy", "nucleotide_taxonomy", "low_concern")


def complete(result: dict) -> dict:
    """The result commec would have written had taxonomy not been skipped, and the
    two flagged windows (which a screen of this isolate really does raise) not been."""
    result = copy.deepcopy(result)
    for query in result["queries"].values():
        query["status"] = {"screen_status": "Pass", **dict.fromkeys(STAGES, "Pass")}
        query["status"]["rationale"] = "No regions of concern"
        query["hits"] = []
    return result


def flagged(result: dict) -> dict:
    """``complete`` with the biorisk stage of the first window raising a flag, as it did."""
    result = complete(result)
    [name] = [n for n in result["queries"] if n.startswith("RIXP01000009.1")]
    result["queries"][name]["status"] |= {"screen_status": "Warning", "biorisk": "Warning"}
    result["queries"][name]["hits"] = copy.deepcopy(SKIPPED_TX["queries"][name]["hits"])
    return result


def write(tmp_path: Path, result: dict | str, name: str = "commec.json") -> str:
    path = tmp_path / name
    path.write_text(result if isinstance(result, str) else json.dumps(result))
    return str(path)


async def screened(client, metadata, canned: str | None, **parameters) -> tuple[dict, dict]:
    """Run the isolate pipeline against a canned commec result: ``(run, its screening row)``."""
    sample_id = await _upload(client, metadata)
    extra = {"stub_commec": canned} if canned else {}
    run_id = await _launch(client, sample_id, pipeline_id=_isolate(), **extra, **parameters)
    run = await _drive(client, run_id)
    assert run["status"] == "COMPLETED", run["log_tail"]
    rows = (await _results(client, run_id))["typed"].get("screening_results", [])
    assert [r["sample_id"] for r in rows] == [sample_id]
    return run, rows[0]


# ── what a reader is told ──────────────────────────────────────────────────────


async def test_a_complete_screen_with_no_flags_says_so_and_what_ran(
    client, valid_human_sample, stub_nextflow, tmp_path
):
    _, row = await screened(client, valid_human_sample, write(tmp_path, complete(SKIPPED_TX)))

    assert (row["outcome"], row["complete"], row["reason"]) == ("NO_FLAGS", True, None)
    assert row["windows_screened"] == 3 and row["windows_flagged"] == 0
    assert row["stages"] == {stage: {"Pass": 3} for stage in STAGES}
    assert row["database_revisions"] == {
        "biorisk": "1.3",
        "best_match": "1.0",
        "low_concern": "1.1",
        "control_lists": "1.1",
    }
    assert (row["tool_name"], row["tool_version"]) == ("commec", "2.1.0")


async def test_a_real_full_screen_is_stored_as_flagged_and_complete(
    client, valid_human_sample, stub_nextflow, tmp_path
):
    """Every stage ran over every window: the flags are findings, not a partial screen."""
    _, row = await screened(client, valid_human_sample, write(tmp_path, FULL))

    assert (row["outcome"], row["complete"], row["reason"]) == ("FLAGGED", True, None)
    assert (row["windows_screened"], row["windows_flagged"]) == (3, 2)
    assert row["stages"]["nucleotide_taxonomy"] == {"Pass": 3}
    assert row["stages"]["protein_taxonomy"] == {"Flag": 2, "Pass": 1}
    assert {f["contig"] for f in row["flags"]} == {"RIXP01000009.1", "RIXP01000011.1"}
    # Hits cleared by the low-concern stage are kept, marked as cleared, beside the ones that stand.
    statuses = {h["status"] for f in row["flags"] for h in f["hits"]}
    assert {"Flag", "Warning", "Flag (Cleared)"} <= statuses


async def test_a_flag_is_stored_against_its_contig_with_positions_on_the_contig(
    client, valid_human_sample, stub_nextflow, tmp_path
):
    _, row = await screened(client, valid_human_sample, write(tmp_path, flagged(SKIPPED_TX)))

    assert (row["outcome"], row["complete"], row["windows_flagged"]) == ("FLAGGED", True, 1)
    [flag] = row["flags"]
    assert (flag["contig"], flag["start"], flag["end"]) == ("RIXP01000009.1", 1, 39261)
    assert flag["status"] == "Warning"
    assert flag["stages"]["biorisk"] == "Warning"
    [hit] = flag["hits"]
    # The window starts at base 1, so its coordinates are the contig's.
    assert (hit["stage"], hit["status"], hit["start"], hit["end"]) == (
        "Biorisk Search",
        "Warning",
        11413,
        12204,
    )
    assert "dimethyladenosine transferase" in hit["description"]


async def test_hits_in_a_later_window_are_placed_on_the_contig_not_the_window(
    client, valid_human_sample, stub_nextflow, tmp_path
):
    result = complete(SKIPPED_TX)
    # The same 39,261 bp contig as two windows; the hit is in the second.
    first = result["queries"].pop("RIXP01000009.1_w1-39261")
    second = copy.deepcopy(first)
    first["query"] = "RIXP01000009.1_w1-30000"
    second["query"] = "RIXP01000009.1_w25000-39261"
    second["status"] |= {"screen_status": "Flag", "biorisk": "Flag"}
    second["hits"] = [
        {
            "recommendation": {"status": "Flag", "from_step": "Biorisk Search"},
            "name": "BIORISK_1",
            "description": "a toxin",
            "region": {"e_value": 1e-30, "query_start": 100, "query_end": 400},
            "annotations": {},
        }
    ]
    result["queries"] = {q["query"]: q for q in (first, second)} | {
        n: q for n, q in result["queries"].items()
    }

    _, row = await screened(client, valid_human_sample, write(tmp_path, result))

    [flag] = row["flags"]
    assert (flag["contig"], flag["start"], flag["end"]) == ("RIXP01000009.1", 25000, 39261)
    assert (flag["hits"][0]["start"], flag["hits"][0]["end"]) == (25099, 25399)
    assert row["complete"] is True  # the two windows overlap and cover the whole contig


# ── never a false clear ────────────────────────────────────────────────────────


def skipped_taxonomy_no_flags() -> dict:
    """What ``commec screen --skip-tx`` writes for a clean isolate: exit 0, no flags."""
    result = copy.deepcopy(SKIPPED_TX)
    for query in result["queries"].values():
        query["hits"] = []
        query["status"] |= {"screen_status": "Pass (Skipped Taxonomy)", "biorisk": "Pass"}
        query["status"] |= {"low_concern": "Pass (Skipped Taxonomy)"}
    return result


async def test_a_screen_that_skipped_taxonomy_is_never_reported_clear(
    client, valid_human_sample, stub_nextflow, tmp_path
):
    _, row = await screened(
        client, valid_human_sample, write(tmp_path, skipped_taxonomy_no_flags())
    )

    assert row["outcome"] == "INCOMPLETE" and row["complete"] is False
    assert "did not finish every stage" in row["reason"]
    assert "Pass (Skipped Taxonomy)" in row["reason"]
    assert row["stages"]["protein_taxonomy"] == {"Pass (Skipped Taxonomy)": 3}
    assert row["stages"]["biorisk"] == {"Pass": 3}


async def test_the_real_skip_taxonomy_result_keeps_its_flags_and_says_it_is_incomplete(
    client, valid_human_sample, stub_nextflow, tmp_path
):
    _, row = await screened(client, valid_human_sample, write(tmp_path, SKIPPED_TX))

    assert row["outcome"] == "FLAGGED" and row["complete"] is False
    assert {f["window"] for f in row["flags"] if f["status"] != "Pass"} >= FLAGGED_WINDOWS
    assert "did not finish every stage" in row["reason"]


@pytest.mark.parametrize(
    "stage_status, overall",
    [
        ("Skip (too long)", "Skip (too long)"),
        ("Skip (too short)", "Skip (too short)"),
        ("Error", "Error"),
        ("Incomplete", "Incomplete"),
        ("-", "Incomplete"),
    ],
)
async def test_a_window_commec_could_not_screen_makes_the_screen_incomplete(
    client, valid_human_sample, stub_nextflow, tmp_path, stage_status, overall
):
    result = complete(SKIPPED_TX)
    window = result["queries"]["RIXP01000020.1_w1-675"]
    window["status"] |= {"screen_status": overall, "protein_taxonomy": stage_status}

    _, row = await screened(client, valid_human_sample, write(tmp_path, result))

    assert row["outcome"] == "INCOMPLETE", row
    assert "1 of 3 windows did not finish every stage" in row["reason"]
    assert stage_status in row["stages"]["protein_taxonomy"]


async def test_a_contig_with_no_window_in_the_result_is_not_covered(
    client, valid_human_sample, stub_nextflow, tmp_path
):
    result = complete(SKIPPED_TX)
    del result["queries"]["RIXP01000011.1_w1-20707"]

    _, row = await screened(client, valid_human_sample, write(tmp_path, result))

    assert row["outcome"] == "INCOMPLETE"
    assert "1 of 3 contigs (20,707 bp) are not covered" in row["reason"]


async def test_a_window_that_stops_short_of_the_end_of_its_contig_is_not_covered(
    client, valid_human_sample, stub_nextflow, tmp_path
):
    result = complete(SKIPPED_TX)
    short = result["queries"].pop("RIXP01000009.1_w1-39261")
    short["query"] = "RIXP01000009.1_w1-39000"
    result["queries"]["RIXP01000009.1_w1-39000"] = short

    _, row = await screened(client, valid_human_sample, write(tmp_path, result))

    assert row["outcome"] == "INCOMPLETE"
    assert "(261 bp) are not covered" in row["reason"]


async def test_a_result_for_other_contigs_clears_nothing(
    client, valid_human_sample, stub_nextflow, tmp_path
):
    result = complete(SKIPPED_TX)
    result["queries"] = {
        f"other{n}_w1-1000": q | {"query": f"other{n}_w1-1000"}
        for n, q in enumerate(result["queries"].values())
    }

    _, row = await screened(client, valid_human_sample, write(tmp_path, result))

    assert row["outcome"] == "INCOMPLETE" and "3 of 3 contigs" in row["reason"]


async def test_a_run_whose_screen_wrote_nothing_still_completes_and_is_not_cleared(
    client, valid_human_sample, stub_nextflow
):
    run, row = await screened(client, valid_human_sample, None)

    assert run["status"] == "COMPLETED"
    assert (row["outcome"], row["complete"]) == ("INCOMPLETE", False)
    assert "no result file" in row["reason"]


@pytest.mark.parametrize("junk", ["{not json", "[]", '{"queries": 3}', ""])
async def test_an_unreadable_result_completes_the_run_and_is_not_cleared(
    client, valid_human_sample, stub_nextflow, tmp_path, junk
):
    run, row = await screened(client, valid_human_sample, write(tmp_path, junk))

    assert run["status"] == "COMPLETED"
    assert row["outcome"] == "INCOMPLETE" and "could not be read" in row["reason"]


async def test_the_database_refuses_a_clear_that_is_not_complete(client):
    with pytest.raises(Exception, match="screening_no_flags_means_complete"):
        execute_write(
            "INSERT INTO screening_results (run_id, sample_id, outcome, complete, tool_name) "
            "VALUES ('r', 's', 'NO_FLAGS', FALSE, 'commec')"
        )
    with pytest.raises(Exception, match="screening_incomplete_says_why"):
        execute_write(
            "INSERT INTO screening_results (run_id, sample_id, outcome, complete, tool_name) "
            "VALUES ('r', 's', 'INCOMPLETE', FALSE, 'commec')"
        )


# ── flags inform; they never gate ──────────────────────────────────────────────


async def test_a_flagged_sample_keeps_its_run_and_all_its_data(
    client, valid_human_sample, stub_nextflow, tmp_path
):
    run, row = await screened(client, valid_human_sample, write(tmp_path, flagged(SKIPPED_TX)))

    assert row["outcome"] == "FLAGGED"
    assert run["status"] == "COMPLETED"
    results = await _results(client, run["run_id"])
    assert results["has_multiqc"] is True
    assert [r["total_length"] for r in results["typed"]["assembly_qc"]] == [2873414]
    [sample_id] = [r["sample_id"] for r in results["samples"]]
    contigs = f"/api/v1/pipelines/{run['run_id']}/outputs/assembly/{sample_id}/shovill/"
    assert (await client.get(f"{contigs}{sample_id}.contigs.fa")).status_code == 200
    assert (await client.get(f"/api/v1/pipelines/{run['run_id']}/multiqc")).status_code == 200
    # Nothing about the sample's own record changed because of the flag.
    pk = _pk(sample_id)
    assert (await client.get(f"/api/v1/samples/{pk}")).status_code == 200


async def test_flags_are_stored_only_when_the_run_completes(
    client, valid_human_sample, stub_nextflow, tmp_path
):
    """The last stage clears earlier flags, so nothing is final before the run ends."""
    sample_id = await _upload(client, valid_human_sample)
    release = tmp_path / "release"
    run_id = await _launch(
        client,
        sample_id,
        pipeline_id=_isolate(),
        stub_commec=write(tmp_path, flagged(SKIPPED_TX)),
        stub_wait_for=str(release),
    )

    from backend import local_runner

    local_runner.run_local_queue()
    assert (await _run(client, run_id))["status"] == "RUNNING"
    assert "screening_results" not in (await _results(client, run_id))["typed"]

    release.write_text("go")
    run = await _drive(client, run_id)
    assert run["status"] == "COMPLETED"
    assert (await _results(client, run_id))["typed"]["screening_results"][0]["outcome"] == "FLAGGED"


async def test_loading_again_does_not_duplicate_the_screening(
    client, valid_human_sample, stub_nextflow, tmp_path
):
    run, row = await screened(client, valid_human_sample, write(tmp_path, flagged(SKIPPED_TX)))

    assert (await _retry(client, run["run_id"])).status_code == 200

    rows = (await _results(client, run["run_id"]))["typed"]["screening_results"]
    assert [r["outcome"] for r in rows] == ["FLAGGED"] and rows[0]["flags"] == row["flags"]


async def test_a_caller_who_cannot_read_the_sample_is_not_shown_its_screening(
    client, valid_human_sample, stub_nextflow, tmp_path, monkeypatch
):
    canned = write(tmp_path, flagged(SKIPPED_TX))
    mine = await _upload(client, valid_human_sample)
    theirs = await _upload(client, valid_human_sample)
    run_id = await _launch(client, mine, theirs, pipeline_id=_isolate(), stub_commec=canned)
    await _drive(client, run_id)

    _as_reader_of(client, monkeypatch, mine)

    rows = (await _results(client, run_id))["typed"]["screening_results"]
    assert [r["sample_id"] for r in rows] == [mine]


async def test_the_raw_result_is_sequence_derived_and_owned_by_its_sample(
    client, valid_human_sample, stub_nextflow, tmp_path, monkeypatch
):
    canned = write(tmp_path, flagged(SKIPPED_TX))
    mine = await _upload(client, valid_human_sample)
    run_id = await _launch(client, mine, pipeline_id=_isolate(), stub_commec=canned)
    await _drive(client, run_id)
    raw = f"/api/v1/pipelines/{run_id}/outputs/screening/{mine}/{mine}.commec.json"
    results = await _results(client, run_id)
    assert {f["path"]: f["sample_id"] for f in results["files"]}[
        f"screening/{mine}/{mine}.commec.json"
    ] == mine

    assert (await client.get(raw)).status_code == 200
    _as_reader_of(client, monkeypatch, mine)
    assert (await client.get(raw)).status_code == 403


async def test_erasing_a_sample_removes_its_screening(
    client, valid_human_sample, stub_nextflow, tmp_path
):
    run, _ = await screened(client, valid_human_sample, write(tmp_path, flagged(SKIPPED_TX)))
    [sample_id] = [r["sample_id"] for r in (await _results(client, run["run_id"]))["samples"]]
    pk = _pk(sample_id)

    await _tombstone(client, pk)
    assert (await _vacuum(client, pk)).status_code == 200

    assert not execute_query(
        "SELECT 1 FROM screening_results WHERE sample_id = :s", {"s": sample_id}
    )
    assert not list(Path(run["result_uri"]).glob("screening/*/*.json"))
    report = await _deletion_report(client, pk)
    assert (report["content_erased"], report["run_outputs_not_found"]) == (True, [])


async def test_erasing_a_sample_whose_screen_wrote_nothing_is_not_reported_as_lost_files(
    client, valid_human_sample, stub_nextflow
):
    run, _ = await screened(client, valid_human_sample, None)
    [sample_id] = [r["sample_id"] for r in (await _results(client, run["run_id"]))["samples"]]
    pk = _pk(sample_id)

    await _tombstone(client, pk)
    assert (await _vacuum(client, pk)).status_code == 200

    report = await _deletion_report(client, pk)
    assert (report["content_erased"], report["run_outputs_not_found"]) == (True, [])


# ── launch and reference data ──────────────────────────────────────────────────


async def test_the_pipeline_is_told_where_the_databases_are(
    client, valid_human_sample, stub_nextflow, tmp_path
):
    run, _ = await screened(client, valid_human_sample, None)

    received = json.loads((Path(run["result_uri"]) / "received.json").read_text())
    assert received["params"]["refdata"] == str((tmp_path / "refdata").resolve())


async def test_a_launch_without_the_databases_is_refused_with_the_fetch_command(
    client, valid_human_sample, stub_nextflow, tmp_path, monkeypatch
):
    empty = tmp_path / "empty refdata"
    empty.mkdir()
    monkeypatch.setenv("JACKPOT_REFERENCE_DATA_DIR", str(empty))
    get_settings.cache_clear()
    sample_id = await _upload(client, valid_human_sample)

    response = await client.post(
        "/api/v1/pipelines/launch",
        json={"pipeline_id": _isolate(), "sample_ids": [sample_id], "project_id": 1},
    )

    assert response.status_code == 400
    error = response.json()["error"]
    assert error["code"] == "REFERENCE_DATA_MISSING"
    assert "commec" in error["detail"]["missing"]
    assert (
        shlex.join(["jackpot", "refdata", "--dir", str(empty.resolve()), "fetch"])
        in error["detail"]["command"]
    )


async def test_a_commec_directory_missing_one_index_is_not_installed(tmp_path):
    install_commec(tmp_path)
    assert jackpot_refdata.is_installed("commec", tmp_path)

    (tmp_path / "commec" / "best_match" / "nucleotide" / "nucl.nal").unlink()

    assert not jackpot_refdata.is_installed("commec", tmp_path)


def _alembic(db_url: str, *args: str) -> None:
    env = os.environ | {"DATABASE_URL": db_url}
    done = subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        env=env,
        cwd=REPO_ROOT / "backend",
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    reset_engine()


SCRUBBER_RULES = (
    "SELECT compatibility_rules AS r FROM pipeline_catalog WHERE pipeline_name = 'jackpot-scrubber'"
)


def _required_databases() -> list[str]:
    [row] = execute_query(
        "SELECT compatibility_rules->'required_databases' AS r FROM pipeline_catalog "
        "WHERE pipeline_name = 'jackpot-isolate'"
    )
    return row["r"]


def test_the_migration_round_trips(test_db_url):
    """Up from empty is every other test; this is down and up again."""
    assert "commec" in _required_databases()
    assert execute_query("SELECT to_regclass('screening_results') AS t")[0]["t"]
    scrubber_requirement = execute_query(SCRUBBER_RULES)

    _alembic(test_db_url, "downgrade", "5693ba6ca836")  # the revision before screening
    assert not execute_query("SELECT to_regclass('screening_results') AS t")[0]["t"]
    assert "commec" not in _required_databases()

    _alembic(test_db_url, "upgrade", "head")
    assert "commec" in _required_databases()
    assert execute_query("SELECT to_regclass('screening_results') AS t")[0]["t"]
    assert scrubber_requirement == execute_query(SCRUBBER_RULES)


# ── the real thing ─────────────────────────────────────────────────────────────


@pytest.mark.real_nextflow
async def test_real_nextflow_screens_the_isolate_with_real_commec(
    client, valid_human_sample, monkeypatch
):
    """Real Nextflow, Shovill, QUAST and commec, with `jackpot refdata fetch commec` done.

    Hours on a laptop: BLASTX of every window against a 12 GB protein database. The
    databases come from JACKPOT_REFERENCE_DATA_DIR or ~/.jackpot/refdata.
    """
    fixture = REPO_ROOT / "pipelines" / "nextflow" / "isolate" / "fixture"
    reads = [fixture / f"SRR7706409_R{mate}.fastq.gz" for mate in (1, 2)]
    missing = [r.name for r in reads if not r.is_file()]
    assert not missing, f"fetch the fixture first: {fixture / 'fetch.sh'}"
    root = Path(tempfile.mkdtemp(prefix=".e2e-", dir=REPO_ROOT))
    try:
        _use_local_dirs(monkeypatch, root)
        sample_id = f"SC-{uuid.uuid4().hex[:8]}"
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

        run = await _drive(client, run_id, timeout=6 * 3600)

        assert run["status"] == "COMPLETED", run["log_tail"]
        [row] = (await _results(client, run_id))["typed"]["screening_results"]
        print(f"screened in {time.monotonic() - started:.0f}s: {row['outcome']} {row['reason']}")
        # Windows are cut at 90 kb, so none is skipped as too long, and the whole
        # assembly (about 2.9 Mb) is covered by windows that finished every stage.
        assert row["complete"] is True, row["reason"]
        assert row["outcome"] in ("FLAGGED", "NO_FLAGS")
        assert all(
            set(counts) <= {"Pass", "Flag", "Warning", "Flag (Cleared)", "Warning (Cleared)"}
            for counts in row["stages"].values()
        )
        assert row["windows_screened"] > 30
    finally:
        clear_cache()
        shutil.rmtree(root, ignore_errors=True)
