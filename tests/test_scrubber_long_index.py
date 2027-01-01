"""Ticket #488: the scrubber's minimap2 index build, run in the scrubber's own image.

The real reference needs about 14 GiB to index, so CI never builds it. This runs the
same script on a 20 kb genome: the step works, and it refuses where it would be killed.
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
    root.chmod(0o777)  # the image's user is not ours
    yield root
    shutil.rmtree(root, ignore_errors=True)


def _in_image(root: Path, command: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        ["docker", "run", "--rm", "-v", f"{root}:/work", "-w", "/work"]  # noqa: S607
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
    refused = _in_image(genome_dir, f"bash {SCRIPT.name} tiny.fa.gz 1 1000000")

    assert refused.returncode == 1
    assert "the build needs 1000000 GiB" in refused.stderr
    assert "minimap2 -x map-ont -d tiny.mmi tiny.fa.gz" in refused.stderr
    assert not (genome_dir / "tiny.mmi").exists()
