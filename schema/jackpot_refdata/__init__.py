"""Reference databases: the fixed catalog and whether each one is installed.

Shared by ``jackpot refdata``, which fetches, and the launch check, which only
looks. Nothing in this package touches the network.

A database lives in ``<reference data dir>/<name>/``; :func:`directory` is the
one place that says where. Changing a version means changing its URL and
checksums together.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path

from jackpot_refdata import commec as _commec
from jackpot_refdata import hostile as _hostile
from jackpot_refdata.amrfinderplus import CHECKSUMS as _AMRFINDERPLUS

DIR_ENV_VAR = "JACKPOT_REFERENCE_DATA_DIR"
DEFAULT_DIR = "~/.jackpot/refdata"


@dataclass(frozen=True)
class Download:
    url: str
    checksum: str  # "<hashlib algorithm>:<hex>" of the downloaded bytes
    archive: bool = False  # a tar archive to extract
    strip: int = 0  # leading path components dropped on extraction
    dest: str = ""  # subdirectory of the database an archive is extracted into
    # Text of ``<dest>/manifest.json``, written after extraction, for a tool whose own
    # setup command would have written it (commec reads its databases' revisions from it).
    manifest: str = ""

    @property
    def filename(self) -> str:
        return self.url.rsplit("/", 1)[-1]


@dataclass(frozen=True)
class Database:
    title: str
    version: str
    size_bytes: int  # download size
    downloads: tuple[Download, ...]
    # Checksums of files that come out of an archive. A key ending in "/" is a
    # directory, digested as a whole.
    archive_files: dict[str, str] = field(default_factory=dict)
    # Environment variables an operator may set: the base URL of their own copy
    # of the downloads, and the directory the database lives in. The checksums
    # hold wherever it comes from.
    mirror_env: str | None = None
    dir_env: str | None = None

    @property
    def files(self) -> dict[str, str]:
        """Every path an installed copy must hold, with its checksum."""
        plain = {d.filename: d.checksum for d in self.downloads if not d.archive}
        return plain | self.archive_files


_KRAKEN_URL = "https://genome-idx.s3.amazonaws.com/kraken/k2_standard_08_GB_20261022.tar.gz"
_MLST_URL = "https://github.com/tseemann/mlst/archive/refs/tags/v2.35.0.tar.gz"
_AMR_URL = (
    "https://ftp.ncbi.nlm.nih.gov/pathogen/Antimicrobial_resistance/AMRFinderPlus/"
    "database/4.2/2026-10-29.1/"
)
_COMMEC_URL = "https://databases.commec.io/{0}/{1}/{0}.tar.zst"
# Hostile's human index: T2T-CHM13v2.0 and IPD-IMGT/HLA, with the regions that
# match 150-mers of 985 FDA-ARGOS bacterial genomes masked. The repository is the
# one Hostile 2.0.2 names by default; the checksum is the one its manifest.json
# lists. HOSTILE_REPOSITORY_URL and HOSTILE_CACHE_DIR are Hostile's own names.
HOSTILE_INDEX = _hostile.INDEX
_HOSTILE_URL = (
    "https://objectstorage.uk-london-1.oraclecloud.com/n/lrbvkel2wjot/b/human-genome-bucket/o/"
)

CATALOG: dict[str, Database] = {
    # One archive carries both the Kraken2 index and the Bracken distributions.
    # Checksums are the publisher's (standard_08_GB.md5).
    "kraken2-standard-8gb": Database(
        title="Kraken2 + Bracken standard database, 8 GB class",
        version="2026-10-22",
        size_bytes=5_936_595_768,
        downloads=(Download(_KRAKEN_URL, "md5:7447d230ea402d0b523c14d217b5c20b", archive=True),),
        archive_files={
            "hash.k2d": "md5:68e052782ee8f31df0699747402e5c82",
            "opts.k2d": "md5:dbbad39c0458f3aa5c0a34c29c950a5a",
            "taxo.k2d": "md5:a46680f2072607ecfd7d1211eca633a4",
            "seqid2taxid.map": "md5:740d78906c5818b0304f64b19cf8645e",
            "database50mers.kmer_distrib": "md5:c5e4e9762e84f832b895d0ea4611922f",
            "database75mers.kmer_distrib": "md5:bce3493ef04b6a4e94829f2ff2c67e52",
            "database100mers.kmer_distrib": "md5:c5ea7c7a1191981ac8081d4257fb1957",
            "database150mers.kmer_distrib": "md5:8bfe2678cfd13e870e8f7b5eb03ecbd9",
            "database200mers.kmer_distrib": "md5:5e7befce3523116d73d6b631a82ae0a3",
            "database250mers.kmer_distrib": "md5:66557c39bbfbb6c833530137ccd2a212",
            "database300mers.kmer_distrib": "md5:215c906525f754b8112cfb3f9a1443a9",
        },
    ),
    # The mlst release tag bundles the PubMLST schemes and their BLAST index.
    "mlst": Database(
        title="MLST schemes (PubMLST, bundled with mlst)",
        version="2.35.0",
        size_bytes=26_663_033,
        downloads=(
            Download(
                _MLST_URL,
                "sha256:9f1291ed02494b7a862e0d56d8f501f500d7a4a207fe4244962b743df1c3dcc4",
                archive=True,
                strip=1,
            ),
        ),
        archive_files={
            "db/": "sha256:f07f916f5c6d8805ce7622962eb62849b73dc382329d7a4962ca62af3c72d896",
        },
    ),
    "amrfinderplus": Database(
        title="AMRFinderPlus database, including the plus genes",
        version="4.2/2026-10-29.1",
        size_bytes=131_944_511,
        downloads=tuple(Download(_AMR_URL + name, c) for name, c in _AMRFINDERPLUS.items()),
    ),
    # commec's four databases, in the layout `commec screen -d` reads. All four or none:
    # the screen is only complete if every stage had its database. They ship prebuilt
    # (BLAST and HMMER indexes included), so there is no index step to forget; the
    # index files are still listed, so is_installed asserts them rather than a directory.
    # 7.1 GB to download, 39 GB on disk (measured 2026-12-30).
    "commec": Database(
        title="commec screening databases (biorisk, best match, low concern, control lists)",
        version=", ".join(f"{n} {r}" for n, (r, _) in _commec.ARCHIVES.items()),
        size_bytes=7_116_098_984,
        downloads=tuple(
            Download(
                _COMMEC_URL.format(name, revision),
                f"sha256:{checksum}",
                archive=True,
                dest=name,
                manifest=json.dumps({"component": name, "revision": revision}, indent=2),
            )
            for name, (revision, checksum) in _commec.ARCHIVES.items()
        ),
        archive_files=_commec.FILES,
    ),
    HOSTILE_INDEX: Database(
        title="Hostile human index (T2T-CHM13v2.0 + HLA, masked against 985 ARGOS bacteria)",
        version="2023-07",
        size_bytes=5_534_390_915,
        downloads=(
            Download(
                f"{_HOSTILE_URL}{HOSTILE_INDEX}.tar",
                _hostile.BOWTIE2_ARCHIVE,
                archive=True,
            ),
            Download(f"{_HOSTILE_URL}{HOSTILE_INDEX}.fa.gz", _hostile.MINIMAP2_FASTA),
        ),
        archive_files=_hostile.FILES,
        mirror_env="HOSTILE_REPOSITORY_URL",
        dir_env="HOSTILE_CACHE_DIR",
    ),
}


def directory(name: str, root: str | Path) -> Path:
    """Where database ``name`` lives: under ``root`` unless its ``dir_env`` is set."""
    entry = CATALOG.get(name)
    override = os.environ.get(entry.dir_env) if entry and entry.dir_env else None
    return Path(override).expanduser().resolve() if override else Path(root) / name


def is_installed(name: str, root: str | Path) -> bool:
    """Presence only: checksums are ``jackpot refdata verify``'s job."""
    entry = CATALOG.get(name)
    return entry is not None and all((directory(name, root) / f).exists() for f in entry.files)
