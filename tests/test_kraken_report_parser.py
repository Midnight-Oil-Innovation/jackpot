"""The backend's Kraken2 report reader agrees with the one in ``pipelines/``.

The backend may not import from ``pipelines/`` (Rules 46 and 54), so it has its
own. The pipelines parser is the oracle (Rule 73).
"""

from __future__ import annotations

import random
import sys
from pathlib import Path

from backend.result_loading import parse_kraken_report

PIPELINES = Path(__file__).resolve().parents[1] / "pipelines"
sys.path.append(str(PIPELINES))
# pipelines/ is on sys.path only at run time, so Pyright cannot resolve it.
from shared.parsers.kraken2 import _iter_rows  # noqa: E402  # pyright: ignore[reportMissingImports]


def test_both_readers_give_the_same_rows(tmp_path):
    rng = random.Random(464)  # noqa: S311
    report = tmp_path / "report.txt"
    names = ["root", "unclassified", "Homo sapiens", "[Clostridium] scindens", 'Phage "T4"', "x#1"]
    for _ in range(200):
        report.write_text(
            "".join(
                f"{rng.uniform(0, 100):6.2f}\t{rng.randrange(10**9)}\t{rng.randrange(10**6)}\t"
                f"{rng.choice(['U', 'R', 'R1', 'D', 'G', 'G1', 'S', 'S2'])}\t"
                f"{rng.randrange(10**7)}\t{'  ' * rng.randrange(30)}{rng.choice(names)}\n"
                for _ in range(rng.randrange(1, 8))
            )
        )
        theirs = [
            (r["percent"], r["clade_reads"], r["rank"], r["taxid"], r["name"])
            for r in _iter_rows(report)
        ]
        ours = [
            (r["percent"], r["reads"], r["rank"], r["taxid"], r["name"])
            for r in parse_kraken_report(report)
        ]
        assert ours == theirs
