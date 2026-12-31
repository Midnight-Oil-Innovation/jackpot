"""Ticket #469: contigs reach commec in windows it will not skip.

commec refuses any query over 100,000 bp ("Skip (too long)"), and a bacterial
isolate's longest contigs run to over a megabase, so an unsplit assembly would be
screened over a few percent of its sequence and still print "no flags". These
tests drive the splitter the pipeline runs and check that nothing is lost.
"""

from __future__ import annotations

import importlib.util
import random
from pathlib import Path

import pytest

MODULE = Path(__file__).resolve().parents[1] / "nextflow" / "modules" / "split_contigs.py"
spec = importlib.util.spec_from_file_location("split_contigs", MODULE)
split_contigs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(split_contigs)

COMMEC_MAXIMUM = 100_000  # commec.config.constants.MAXIMUM_QUERY_LENGTH, v2.1.0


def _fasta(records: dict[str, str]) -> str:
    return "".join(f">{name}\n{seq}\n" for name, seq in records.items())


def _read(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for block in text.split(">")[1:]:
        header, *lines = block.splitlines()
        out[header] = "".join(lines)
    return out


def _split(records: dict[str, str]) -> dict[str, str]:
    return _read(split_contigs.split(_fasta(records)))


def _sequence(length: int, seed: int = 0) -> str:
    return "".join(random.Random(seed).choices("ACGT", k=length))


@pytest.mark.parametrize("length", [41, 500, 89_999, 90_000, 90_001, 100_000, 100_001, 250_000])
def test_every_window_is_screenable_and_every_base_is_in_one(length):
    contig = _sequence(length)

    windows = _split({"c1": contig})

    assert windows, "a contig must never vanish"
    covered = [False] * length
    for name, seq in windows.items():
        contig_id, _, span = name.rpartition("_w")
        start, end = (int(n) for n in span.split("-"))
        assert contig_id == "c1"
        # 1-based inclusive coordinates, so the window is the contig's own text.
        assert seq == contig[start - 1 : end], name
        assert len(seq) <= COMMEC_MAXIMUM
        for i in range(start - 1, end):
            covered[i] = True
    assert all(covered)


def test_a_contig_that_fits_is_one_window_named_for_its_whole_length():
    assert list(_split({"c1": _sequence(5_000)})) == ["c1_w1-5000"]


def test_a_long_contig_is_cut_with_an_overlap_so_a_gene_on_a_boundary_is_whole_in_one_window():
    windows = list(_split({"c1": _sequence(200_000)}))

    spans = [tuple(int(n) for n in w.rpartition("_w")[2].split("-")) for w in windows]
    for (_, first_end), (second_start, _) in zip(spans, spans[1:], strict=False):
        assert first_end - second_start + 1 >= 5_000


def test_only_the_first_word_of_a_header_names_the_contig():
    windows = _split({"RIXP01000010.1 Staphylococcus aureus NODE_10_length_27195": "ACGT" * 20})

    assert list(windows) == ["RIXP01000010.1_w1-80"]


def test_several_contigs_keep_their_order_and_names():
    windows = _split({"a": _sequence(10), "b": _sequence(150_000, 1), "c": _sequence(20, 2)})

    assert [w.rpartition("_w")[0] for w in windows] == ["a", "b", "b", "c"]


def test_lowercase_and_wrapped_input_is_read_as_one_sequence():
    text = ">c1\nacgt\nACGT\n\n>c2\nGG\n"

    assert _read(split_contigs.split(text)) == {"c1_w1-8": "acgtACGT", "c2_w1-2": "GG"}
