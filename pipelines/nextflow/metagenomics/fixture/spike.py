#!/usr/bin/env python3
"""Build the spiked sample of the Copenhagen series, in silico:  spike.py [reads_dir]

Neither public series holds a deliberate anomaly, so one is made. Starting from the
first 1,000,000 pairs of ERR3562870 (the last Lynetten sample, 2016-01-05, from
fetch.sh copenhagen), every 50th pair, those at index 25, 75, 125 ... (20,000 pairs,
2.0%), is replaced by a simulated pair from Vibrio cholerae O1 El Tor N16961
(NC_002505.1 and NC_002506.1, 4,033,464 bp), an organism the Danish baseline does
not hold in quantity. The sample keeps its size, its read names and its qualities.

How a pair is made (seeded, so the output is the same every time):

* the fragment is 350 bp on average (normal, sd 50, not under 160 or over 600), placed
  uniformly along the two chromosomes laid end to end, no fragment crossing the join,
  on either strand with equal chance;
* read 1 is its first bases and read 2 the reverse complement of its last, as many as the
  replaced pair's reads have (151 in this run);
* each base is changed to a different one with the probability its quality
  character in the replaced pair gives (Q = ord - 33, p = 10 ** (-Q / 10)), and the
  replaced pair's quality strings and header lines are kept as they were.

Output, next to the reads of the series: ``copenhagen-spike/COPENHAGEN-SPIKE_R{1,2}.fastq.gz``,
checked against the md5 of the decompressed text recorded in ``spike.tsv``. Upload it
as site ``copenhagen-lynetten``, collected ``2016-01-12``, NextSeq 550: a week after
the last baseline sample, the series' own spacing.

The spiked sample is a copy of ERR3562870 with 2.0% of its pairs swapped, so a
baseline that includes ERR3562870 holds the sample's own twin. Score the spike against
the first nine samples, or knowing that.

``SPIKE_RECORD=1`` prints the md5s for ``spike.tsv`` instead of checking them. Standard
library only.
"""

from __future__ import annotations

import csv
import gzip
import hashlib
import os
import random
import sys
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
BASE_RUN = "ERR3562870"
SAMPLE = "COPENHAGEN-SPIKE"
EVERY, OFFSET = 50, 25
SEED = 467
FRAGMENT_MEAN, FRAGMENT_SD, FRAGMENT_MIN, FRAGMENT_MAX = 350, 50, 160, 600
ACCESSIONS = ("NC_002505.1", "NC_002506.1")
GENOME_URL = (
    "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"
    "?db=nuccore&id=" + ",".join(ACCESSIONS) + "&rettype=fasta&retmode=text"
)
_COMPLEMENT = str.maketrans("ACGT", "TGCA")


def reverse_complement(sequence: str) -> str:
    return sequence.translate(_COMPLEMENT)[::-1]


def read_genome(path: Path) -> list[str]:
    """The sequences of a FASTA file, upper case."""
    sequences: list[list[str]] = []
    for line in path.read_text().splitlines():
        if line.startswith(">"):
            sequences.append([])
        elif line.strip():
            sequences[-1].append(line.strip().upper())
    return ["".join(parts) for parts in sequences]


def fetch_genome(path: Path) -> None:
    for attempt in range(3):
        try:
            with urllib.request.urlopen(GENOME_URL, timeout=120) as response:  # noqa: S310
                path.write_bytes(response.read())
            return
        except OSError as exc:
            print(f"genome fetch failed, attempt {attempt + 1} of 3: {exc}", file=sys.stderr)
    sys.exit("could not fetch the Vibrio cholerae genome from NCBI; run again")


def mutate(sequence: str, quality: str, rng: random.Random) -> str:
    """Substitute bases with the error probability each quality character gives."""
    bases = list(sequence)
    for i, q in enumerate(quality):
        if rng.random() < 10 ** (-(ord(q) - 33) / 10):
            bases[i] = rng.choice([b for b in "ACGT" if b != bases[i]])
    return "".join(bases)


def simulate_pair(chromosomes: list[str], qualities: tuple[str, str], rng: random.Random):
    """One read pair, ``(read 1, read 2)``, with errors drawn from the given qualities."""
    length = min(max(round(rng.gauss(FRAGMENT_MEAN, FRAGMENT_SD)), FRAGMENT_MIN), FRAGMENT_MAX)
    # Uniform over the chromosomes laid end to end, as long as the fragment fits in one.
    while True:
        at = rng.randrange(sum(len(c) for c in chromosomes))
        for chromosome in chromosomes:
            if at < len(chromosome):
                break
            at -= len(chromosome)
        if at + length <= len(chromosome):
            break
    fragment = chromosome[at : at + length]
    if rng.random() < 0.5:
        fragment = reverse_complement(fragment)
    first, second = qualities
    return (
        mutate(fragment[: len(first)], first, rng),
        mutate(reverse_complement(fragment[-len(second) :]), second, rng),
    )


def records(path: Path):
    with gzip.open(path, "rt") as handle:
        while header := handle.readline():
            yield header, handle.readline().rstrip("\n"), handle.readline(), handle.readline()


def md5_of_text(path: Path) -> str:
    digest = hashlib.md5()  # noqa: S324 - a checksum, not a secret
    with gzip.open(path, "rb") as handle:
        while chunk := handle.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def main(argv: list[str]) -> int:
    reads_dir = Path(argv[1]) if len(argv) > 1 else HERE / "copenhagen"
    out_dir = HERE / "copenhagen-spike"
    out_dir.mkdir(exist_ok=True)

    series = {r["run"]: r for r in csv.DictReader((HERE / "series.tsv").open(), delimiter="\t")}
    base = series[BASE_RUN]
    sources = [reads_dir / f"{BASE_RUN}_R{mate}.fastq.gz" for mate in (1, 2)]
    for mate, source in enumerate(sources, 1):
        if not source.is_file():
            sys.exit(f"{source} is missing: run fetch.sh copenhagen first")
        if md5_of_text(source) != base[f"cut_md5_r{mate}"]:
            sys.exit(f"{source} is not the cut recorded in series.tsv")

    genome = out_dir / "NC_002505.1_NC_002506.1.fa"
    if not genome.is_file():
        fetch_genome(genome)
    chromosomes = read_genome(genome)
    if len(chromosomes) != len(ACCESSIONS):
        sys.exit(f"{genome} should hold {len(ACCESSIONS)} sequences")
    # md5 of the sequences, not of the file: NCBI sets the line width.
    genome_md5 = hashlib.md5("".join(chromosomes).encode()).hexdigest()  # noqa: S324

    rng = random.Random(SEED)
    outputs = [out_dir / f"{SAMPLE}_R{mate}.fastq.gz" for mate in (1, 2)]
    replaced = 0
    with (
        gzip.GzipFile(outputs[0], "wb", compresslevel=6, mtime=0) as out1,
        gzip.GzipFile(outputs[1], "wb", compresslevel=6, mtime=0) as out2,
    ):
        for i, (a, b) in enumerate(zip(records(sources[0]), records(sources[1]), strict=True)):
            if i % EVERY == OFFSET:
                seq1, seq2 = simulate_pair(chromosomes, (a[3].strip(), b[3].strip()), rng)
                a, b = (a[0], seq1, a[2], a[3]), (b[0], seq2, b[2], b[3])
                replaced += 1
            for out, (header, sequence, plus, quality) in ((out1, a), (out2, b)):
                out.write(f"{header}{sequence}\n{plus}{quality}".encode())

    pairs = i + 1
    if pairs != int(base["pairs"]) or replaced != pairs // EVERY:
        sys.exit(f"expected {base['pairs']} pairs, 1 in {EVERY} replaced; got {pairs}, {replaced}")
    found = {
        "genome_md5": genome_md5,
        "md5_r1": md5_of_text(outputs[0]),
        "md5_r2": md5_of_text(outputs[1]),
    }
    if os.environ.get("SPIKE_RECORD"):
        print(*found.values(), sep="\t")
        return 0
    [recorded] = csv.DictReader((HERE / "spike.tsv").open(), delimiter="\t")
    for column, value in found.items():
        print(f"{column} {value}")
        if recorded[column] != value:
            sys.exit(f"{column} differs from the {recorded[column]} in spike.tsv")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
