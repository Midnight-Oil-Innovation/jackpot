"""Ticket #488: the scrubber's minimap2 index build, run in the scrubber's own image.

The real reference needs about 14 GiB to index, so CI never builds it. This runs the
same script on a 20 kb genome: the step works, and it refuses where it would be killed.
The last test is opt-in and runs the pipeline itself, which the others do not:

    uv run pytest -m real_nextflow tests/test_scrubber_long_index.py --no-cov
"""

from __future__ import annotations

import gzip
import random
import shutil
import subprocess
import tempfile
from collections.abc import Iterator
from pathlib import Path

import container_images
import pytest

REPO_ROOT = Path(__file__).parents[1]
SCRIPT = REPO_ROOT / "pipelines" / "nextflow" / "scrubber" / "bin" / "build_long_index.sh"

pytestmark = pytest.mark.needs_docker_or_network


@pytest.fixture
def genome_dir() -> Iterator[Path]:
    # Colima shares only $HOME with its containers, so tmp_path will not do.
    root = Path(tempfile.mkdtemp(prefix=".e2e-", dir=REPO_ROOT))
    genome = "".join(random.Random(488).choices("ACGT", k=20_000))  # noqa: S311
    (root / "tiny.fa.gz").write_bytes(gzip.compress(f">tiny\n{genome}\n".encode()))
    (root / "read.fa").write_text(f">read\n{genome[5_000:8_000]}\n")
    shutil.copy(SCRIPT, root)
    yield root
    shutil.rmtree(root, ignore_errors=True)


def _in_image(root: Path, command: str, *limits: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        ["docker", "run", "--rm", *limits, "-v", f"{root}:/work", "-w", "/work"]  # noqa: S607
        + [container_images.HOSTILE, "bash", "-c", command],
        capture_output=True,
        text=True,
        timeout=300,
    )


def test_the_build_writes_an_index_that_finds_a_read(genome_dir):
    built = _in_image(genome_dir, f"bash {SCRIPT.name} tiny.fa.gz 1 1")
    assert built.returncode == 0, built.stderr

    mapped = _in_image(genome_dir, "minimap2 -x map-ont tiny.mmi read.fa")
    fields = mapped.stdout.split("\t")
    assert fields[4:7] == ["+", "tiny", "20000"], mapped.stderr
    start, end = int(fields[7]), int(fields[8])
    assert 5_000 <= start < 5_100 and 7_900 < end <= 8_000


def test_too_little_memory_is_refused_with_what_to_do(genome_dir):
    # Staged as Nextflow does it, as a link to the reference data directory.
    refused = _in_image(
        genome_dir, f"ln -s /refdata/tiny.fa.gz x.fa.gz && bash {SCRIPT.name} x.fa.gz 1 1000000"
    )

    assert refused.returncode == 1
    assert "the build needs 1000000 GiB" in refused.stderr
    assert "minimap2 -x map-ont -d x.mmi x.fa.gz\nand put it in /refdata." in refused.stderr
    assert not (genome_dir / "x.mmi").exists()


def test_a_build_killed_for_memory_says_so(genome_dir):
    genome = "".join(random.Random(489).choices("ACGT", k=5_000_000))  # noqa: S311
    (genome_dir / "big.fa.gz").write_bytes(gzip.compress(f">big\n{genome}\n".encode(), 1))

    killed = _in_image(
        genome_dir, f"bash {SCRIPT.name} big.fa.gz 1 1", "--memory=32m", "--memory-swap=32m"
    )

    assert killed.returncode == 1, killed.stderr
    assert "the build was killed" in killed.stderr
    assert "minimap2 -x map-ont -d big.mmi big.fa.gz" in killed.stderr


@pytest.mark.real_nextflow
def test_the_pipeline_builds_the_index_and_scrubs_with_it(genome_dir):
    index = "human-t2t-hla-argos985"
    rng = random.Random(490)  # noqa: S311
    human, other = ("".join(rng.choices("ACGT", k=60_000)) for _ in range(2))
    refdata = genome_dir / "refdata"
    refdata.mkdir()
    (refdata / f"{index}.fa.gz").write_bytes(gzip.compress(f">h\n{human}\n".encode()))
    built = _in_image(
        genome_dir, f"cd refdata && gzip -dc {index}.fa.gz > h.fa && bowtie2-build -q h.fa {index}"
    )
    assert built.returncode == 0, built.stderr
    reads = "".join(
        f"@{name}_{n}\n{genome[n * 3_000 : (n + 1) * 3_000]}\n+\n{'5' * 3_000}\n"
        for name, genome in (("HUMAN", human), ("OTHER", other))
        for n in range(20)
    )
    (genome_dir / "reads.fastq.gz").write_bytes(gzip.compress(reads.encode()))
    (genome_dir / "sheet.csv").write_text(
        f"sample,fastq_1,fastq_2,read_type\nS1,{genome_dir}/reads.fastq.gz,,long_read\n"
    )
    (genome_dir / "small.config").write_text(
        "process { withName: 'INDEX_LONG|SCRUB' { memory = '2 GB' } }\n"
    )

    run = subprocess.run(  # noqa: S603
        ["nextflow", "run", str(SCRIPT.parents[1] / "main.nf"), "-with-docker"]  # noqa: S607
        + ["-c", "small.config", "-ansi-log", "false", "--input", str(genome_dir / "sheet.csv")]
        + ["--outdir", str(genome_dir / "out"), "--hostile_index", str(refdata)],
        cwd=genome_dir,
        capture_output=True,
        text=True,
        timeout=600,
    )

    assert run.returncode == 0, run.stdout + run.stderr
    assert (refdata / f"{index}.mmi").stat().st_size > 0
    with gzip.open(genome_dir / "out" / "scrub" / "S1.single.clean.fastq.gz", "rt") as handle:
        kept = [line for line in handle if line.startswith("@")]
    assert len(kept) == 20 and all(line.startswith("@OTHER_") for line in kept)
