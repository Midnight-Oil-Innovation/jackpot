#!/usr/bin/env python3
"""Cut contigs into windows commec will screen: split_contigs.py in.fa out.fa

commec skips any query over 100,000 bp (``Skip (too long)``). A bacterial
isolate's longest contigs are over a megabase, so unsplit contigs are screened
over a few percent of the genome. Each contig becomes windows of at most
WINDOW bp that overlap by OVERLAP bp, so a gene shorter than OVERLAP lies whole
in one window. Windows are named ``<contig>_w<start>-<end>``, 1-based and
inclusive; the backend reads the contig and offset back from that name.

Standard library only: it runs inside the commec container.
"""

from __future__ import annotations

import sys

WINDOW = 90_000  # under commec's 100,000 bp maximum, with room for its own handling
OVERLAP = 5_000


def spans(length: int) -> list[tuple[int, int]]:
    """0-based half-open ``(start, end)`` windows covering ``length`` bases."""
    if length <= WINDOW:
        return [(0, length)]
    out = []
    start = 0
    while True:
        end = min(start + WINDOW, length)
        # The last window is moved back to full size, never a short tail.
        out.append((max(end - WINDOW, 0), end))
        if end == length:
            return out
        start = end - OVERLAP


def _records(text: str):
    name, parts = None, []
    for line in text.splitlines():
        if line.startswith(">"):
            if name is not None:
                yield name, "".join(parts)
            name, parts = (line[1:].split() or [""])[0], []
        elif name is not None:
            parts.append(line.strip())
    if name is not None:
        yield name, "".join(parts)


def split(text: str) -> str:
    out = []
    for name, seq in _records(text):
        for start, end in spans(len(seq)):
            out.append(f">{name}_w{start + 1}-{end}\n{seq[start:end]}\n")
    return "".join(out)


if __name__ == "__main__":
    source, target = sys.argv[1:]
    with open(source) as handle:
        windowed = split(handle.read())
    with open(target, "w") as handle:
        handle.write(windowed)
