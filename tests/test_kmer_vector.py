"""Ticket #467 — a sample's k-mer frequency vector has one fixed length and ignores depth.

Seam: the command the metagenomics pipeline runs, ``bin/kmer_vector.py R1 R2 OUT``,
which reads two FASTQ files and writes the vector as JSON. The tests build tiny FASTQ
files and read the JSON back; nothing inside the script is touched.
"""

from __future__ import annotations

import gzip
import itertools
import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = (
    Path(__file__).resolve().parents[1]
    / "pipelines"
    / "nextflow"
    / "metagenomics"
    / "bin"
    / "kmer_vector.py"
)
K = 6
# 4**6 = 4096 six-mers; a six-mer and its reverse complement count as one, and the
# 4**3 = 64 that are their own reverse complement stand alone: (4096 + 64) / 2.
DIMENSIONS = 2080
_COMPLEMENT = str.maketrans("ACGT", "TGCA")


def _reverse_complement(sequence: str) -> str:
    return sequence.translate(_COMPLEMENT)[::-1]


def _canonical_order() -> list[str]:
    """Every canonical six-mer, in the order the vector lists them, enumerated here
    from the definition and not taken from the script."""
    kmers = ("".join(letters) for letters in itertools.product("ACGT", repeat=K))
    return sorted({min(kmer, _reverse_complement(kmer)) for kmer in kmers})


def _fastq(path: Path, reads: list[str]) -> Path:
    with gzip.open(path, "wt") as handle:
        for i, read in enumerate(reads):
            handle.write(f"@r{i}\n{read}\n+\n{'I' * len(read)}\n")
    return path


def _vector(tmp_path: Path, r1: list[str], r2: list[str] | None = None) -> dict:
    out = tmp_path / "kmer.json"
    out.unlink(missing_ok=True)
    result = subprocess.run(  # noqa: S603 — fixed argv in a test
        [
            sys.executable,
            "-I",
            str(SCRIPT),
            str(_fastq(tmp_path / "R1.fastq.gz", r1)),
            str(_fastq(tmp_path / "R2.fastq.gz", r2 if r2 is not None else r1)),
            str(out),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(out.read_text())


def test_every_sample_has_the_same_length_whatever_it_read(tmp_path):
    one_read = _vector(tmp_path, ["ACGTACGTAC"])
    many = _vector(tmp_path, ["ACGGTCAGTTGACCAGTA" * 3, "TTTTGCGCGATATTAGCC" * 3] * 40)

    assert (one_read["k"], many["k"]) == (K, K)
    assert len(one_read["vector"]) == len(many["vector"]) == DIMENSIONS


def test_the_vector_is_frequencies_of_canonical_six_mers_in_lexicographic_order(tmp_path):
    order = _canonical_order()
    assert len(order) == DIMENSIONS
    # ACGTAC is its own forward strand; its reverse complement GTACGT sorts after it.
    result = _vector(tmp_path, ["ACGTAC"], ["TTTTTT"])

    expected = [0.0] * DIMENSIONS
    expected[order.index("ACGTAC")] = 0.5
    expected[order.index("AAAAAA")] = 0.5  # TTTTTT is AAAAAA on the other strand
    assert result["vector"] == expected
    assert result["kmers_counted"] == 2


def test_depth_does_not_change_the_vector(tmp_path):
    reads = ["ACGGTCAGTTGACCAGTAGGCT", "TTTTGCGCGATATTAGCCAAGT", "GATTACAGATTACAGGGCATTA"]

    shallow = _vector(tmp_path, reads)
    deep = _vector(tmp_path, reads * 50)

    assert sum(deep["vector"]) == pytest.approx(1.0)
    assert deep["vector"] == pytest.approx(shallow["vector"], abs=1e-12)
    assert deep["kmers_counted"] == 50 * shallow["kmers_counted"]


def test_the_strand_a_read_came_from_does_not_change_the_vector(tmp_path):
    reads = ["ACGGTCAGTTGACCAGTAGGCT", "TTTTGCGCGATATTAGCCAAGT"]

    forward = _vector(tmp_path, reads)
    reverse = _vector(tmp_path, [_reverse_complement(r) for r in reads])

    assert reverse["vector"] == forward["vector"]


def test_a_window_with_an_ambiguous_base_is_not_counted(tmp_path):
    # ACGTNACGTA has no window of six free of the N; the second read has exactly one.
    result = _vector(tmp_path, ["ACGTNACGTA", "acgtacG"])

    assert result["kmers_counted"] == 2 * 2  # two windows in "acgtacG", in each mate file
    order = _canonical_order()
    assert result["vector"][order.index("ACGTAC")] > 0


def test_reads_with_no_countable_window_are_refused(tmp_path):
    out = tmp_path / "kmer.json"
    result = subprocess.run(  # noqa: S603 — fixed argv in a test
        [
            sys.executable,
            "-I",
            str(SCRIPT),
            str(_fastq(tmp_path / "R1.fastq.gz", ["ACGT"])),
            str(_fastq(tmp_path / "R2.fastq.gz", [])),
            str(out),
        ],
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode != 0
    assert "no k-mers" in result.stderr
    assert not out.exists()
