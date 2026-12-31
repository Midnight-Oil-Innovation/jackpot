#!/usr/bin/env python3
"""One fixed-length k-mer frequency vector for a sample's paired reads.

    kmer_vector.py R1.fastq.gz R2.fastq.gz OUT.json

K is 6. A six-mer and its reverse complement are counted as one canonical
six-mer, so a read's strand does not matter, and there are always 2080 of them:
(4**6 + 4**3) / 2, the 4**3 palindromes standing alone. ``vector`` lists them in
lexicographic order and holds each one's share of all the six-mers counted, so it
sums to 1 and a sample of 1,000,000 pairs and one of 2,000,000 are comparable.
Windows with a base other than A, C, G or T are skipped.

Standard library only, so it runs in a stock Python image.

Run it on host-depleted reads. This script cannot tell whether the reads it is
given are: the platform decides which samples get it (a sample whose reads the
scrubber has cleaned), and the loader stores the vector under the same condition.
"""

from __future__ import annotations

import gzip
import itertools
import json
import sys
from collections import Counter

K = 6
_COMPLEMENT = str.maketrans("ACGT", "TGCA")


def reverse_complement(sequence: str) -> str:
    return sequence.translate(_COMPLEMENT)[::-1]


def canonical_kmers(k: int = K) -> list[str]:
    """Every canonical k-mer, sorted. Its length is the vector's length."""
    kmers = ("".join(letters) for letters in itertools.product("ACGT", repeat=k))
    return sorted({min(kmer, reverse_complement(kmer)) for kmer in kmers})


def count_kmers(paths: list[str], k: int = K) -> Counter:
    """Counts of the k-mers of every read in the FASTQ files, as read."""
    counts: Counter = Counter()
    for path in paths:
        with gzip.open(path, "rt") as handle:
            for line in itertools.islice(handle, 1, None, 4):
                sequence = line.strip().upper()
                counts.update([sequence[i : i + k] for i in range(len(sequence) - k + 1)])
    return counts


def vector(counts: Counter, k: int = K) -> tuple[list[float], int]:
    """``(frequencies, k-mers counted)``, canonical k-mers in lexicographic order."""
    folded: Counter = Counter()
    for kmer, n in counts.items():
        # A window with an ambiguous base is not in the alphabet and is skipped.
        if set(kmer) <= set("ACGT"):
            folded[min(kmer, reverse_complement(kmer))] += n
    total = sum(folded.values())
    if not total:
        raise ValueError("no k-mers: the reads hold no window of six unambiguous bases")
    return [folded[kmer] / total for kmer in canonical_kmers(k)], total


def main(argv: list[str]) -> int:
    if len(argv) != 4:
        print(__doc__, file=sys.stderr)
        return 2
    r1, r2, out = argv[1:]
    try:
        frequencies, total = vector(count_kmers([r1, r2]))
    except ValueError as exc:
        print(f"kmer_vector.py: {exc}", file=sys.stderr)
        return 1
    with open(out, "w") as handle:
        json.dump({"k": K, "kmers_counted": total, "vector": frequencies}, handle)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
