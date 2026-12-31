"""Ticket #466 — the fixture series the metagenomics work is built on, as recorded.

Seam: ``pipelines/nextflow/metagenomics/fixture/series.tsv``, which
``fetch.sh`` reads. Nothing here touches the network: the accessions were
checked against the ENA portal when the file was written (the command is in
``fetch.sh``). These tests keep the choices from drifting, in particular the two
that were made on purpose and are easy to undo by accident.
"""

from __future__ import annotations

import csv
import re
from datetime import date

import pytest
from test_local_pipeline_runner import REPO_ROOT

FIXTURE = REPO_ROOT / "pipelines" / "nextflow" / "metagenomics" / "fixture"


def _series(name: str) -> list[dict]:
    with (FIXTURE / "series.tsv").open(newline="") as handle:
        rows = [r for r in csv.DictReader(handle, delimiter="\t") if r["series"] == name]
    assert rows, f"no series {name!r} in series.tsv"
    return rows


def test_the_mock_community_is_the_zymo_even_standard_run():
    [row] = _series("mock")

    assert (row["run"], row["biosample"], row["instrument"]) == (
        "ERR2984773",
        "SAMEA5157164",
        "Illumina MiSeq",
    )


def test_copenhagen_is_ten_consecutive_nextseq_runs_from_the_lynetten_plant():
    rows = _series("copenhagen")

    assert [r["run"] for r in rows] == [f"ERR35628{n}" for n in range(61, 71)]
    # The study also has MiSeq runs at a tenth of the depth, which are not used.
    assert {r["instrument"] for r in rows} == {"NextSeq 550"}
    assert {r["site"] for r in rows} == {"copenhagen-lynetten"}
    dates = [date.fromisoformat(r["collected"]) for r in rows]
    assert dates == sorted(dates)
    assert (dates[0], dates[-1]) == (date(2015, 11, 20), date(2016, 1, 5))


def test_los_angeles_stops_before_the_platform_change():
    """From 2024-02-25 the instrument is a NovaSeq X and unclassified reads jump from
    62% to 82% to 90%. A baseline across that break scores the instrument as an anomaly."""
    rows = _series("la")

    assert len(rows) == 12
    assert {r["instrument"] for r in rows} == {"Illumina NovaSeq 6000"}
    assert {r["site"] for r in rows} == {"la-hyperion"}
    assert max(date.fromisoformat(r["collected"]) for r in rows) == date(2024, 2, 19)
    # One run per sample: ENA holds a second run of each library, not a second sample.
    assert len({r["biosample"] for r in rows}) == len(rows)


@pytest.mark.parametrize("name", ["mock", "copenhagen", "la"])
def test_every_run_records_its_checksums(name):
    for row in _series(name):
        for column in ("ena_md5_r1", "ena_md5_r2", "cut_md5_r1", "cut_md5_r2"):
            assert re.fullmatch(r"[0-9a-f]{32}", row[column]), (row["run"], column)
        assert row["ftp_dir"].endswith(row["run"])
        assert int(row["pairs"]) > 0
