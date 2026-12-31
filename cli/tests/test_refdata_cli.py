"""``jackpot refdata`` through the CLI runner.

The catalog is swapped for tiny entries and pytest-httpx serves local bytes at
their URLs, so checksums, extraction and the HTTPS check all run for real.
"""

import dataclasses
import gzip
import hashlib
import io
import shutil
import subprocess
import tarfile

import jackpot_refdata
import pytest
from jackpot_refdata import Database, Download

from jackpot.cli.main import cli

PLAIN = b">chr1\nACGT\n"
PLAIN_URL = "https://refs.example.org/human/genome.fna.gz"
ARCHIVE_URL = "https://refs.example.org/index.tar.gz"


def sha(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


@pytest.fixture
def catalog(monkeypatch):
    entries = {
        "human": Database("Human reference", "v1", 1_500_000, (Download(PLAIN_URL, sha(PLAIN)),)),
    }
    monkeypatch.setattr(jackpot_refdata, "CATALOG", entries)
    return entries


@pytest.fixture
def root(tmp_path):
    return tmp_path / "refdata"


@pytest.fixture
def refdata(runner, root):
    return lambda *args: runner.invoke(cli, ["refdata", "--dir", str(root), *args])


def test_list_shows_each_database_with_size_and_installed_state(catalog, refdata, root):
    before = refdata("list")
    (root / "human").mkdir(parents=True)
    (root / "human" / "genome.fna.gz").write_bytes(PLAIN)
    after = refdata("list")

    assert before.exit_code == 0, before.output
    assert "human" in before.output
    assert "1.5 MB" in before.output
    assert "not installed" in before.output
    assert "installed" in after.output and "not installed" not in after.output


def test_list_of_the_shipped_catalog_names_the_first_entries(refdata):
    out = refdata("list").output

    for name in ("kraken2-standard-8gb", "mlst", "amrfinderplus", "human-t2t-hla-argos985"):
        assert name in out


def test_fetch_downloads_verifies_and_installs(catalog, refdata, root, httpx_mock):
    httpx_mock.add_response(url=PLAIN_URL, content=PLAIN)

    result = refdata("fetch", "human")

    assert result.exit_code == 0, result.output
    assert (root / "human" / "genome.fna.gz").read_bytes() == PLAIN
    assert "not installed" not in refdata("list").output


def test_fetch_refuses_a_checksum_mismatch_and_leaves_nothing(catalog, refdata, root, httpx_mock):
    httpx_mock.add_response(url=PLAIN_URL, content=b"tampered")

    result = refdata("fetch", "human")

    assert result.exit_code != 0
    assert "checksum mismatch" in result.output.lower()
    assert list(root.iterdir()) == []


def test_fetch_of_an_unknown_name_lists_the_catalog(catalog, refdata):
    result = refdata("fetch", "nope")

    assert result.exit_code != 0
    assert "human" in result.output


def test_fetch_of_an_installed_database_downloads_nothing_unless_forced(
    catalog, refdata, httpx_mock
):
    httpx_mock.add_response(url=PLAIN_URL, content=PLAIN, is_reusable=True)
    refdata("fetch", "human")

    again = refdata("fetch", "human")
    assert again.exit_code == 0 and "already installed" in again.output
    assert len(httpx_mock.get_requests()) == 1

    assert refdata("fetch", "--force", "human").exit_code == 0
    assert len(httpx_mock.get_requests()) == 2


@pytest.mark.parametrize("start", ["http://refs.example.org/genome.fna.gz", "file:///etc/hosts"])
def test_fetch_refuses_a_source_that_is_not_https(catalog, refdata, root, start):
    catalog["human"] = Database("Human", "v1", 1, (Download(start, sha(PLAIN)),))

    result = refdata("fetch", "human")

    assert result.exit_code != 0
    assert "https" in result.output.lower()


def test_fetch_refuses_a_redirect_that_leaves_https(catalog, refdata, root, httpx_mock):
    httpx_mock.add_response(
        url=PLAIN_URL, status_code=302, headers={"Location": "http://evil.example.org/genome"}
    )

    result = refdata("fetch", "human")

    assert result.exit_code != 0
    assert "https" in result.output.lower()
    assert [str(r.url) for r in httpx_mock.get_requests()] == [PLAIN_URL]
    assert list(root.iterdir()) == []


def tar_gz(*members: tuple[str, bytes], link: tuple[str, str, bytes] | None = None) -> bytes:
    """A .tar.gz of ``(name, data)`` files, plus an optional ``(name, target, type)`` link."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        if link:
            info = tarfile.TarInfo(link[0])
            info.linkname, info.type = link[1], link[2]
            tar.addfile(info)
        for name, data in members:
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def archive_entry(catalog, blob: bytes, files: dict[str, str], strip: int = 0) -> None:
    download = Download(ARCHIVE_URL, sha(blob), archive=True, strip=strip)
    catalog["idx"] = Database("Index", "v1", len(blob), (download,), archive_files=files)


def tree_digest(files: dict[str, bytes]) -> str:
    listing = "".join(
        sorted(f"{hashlib.sha256(data).hexdigest()}  {name}\n" for name, data in files.items())
    )
    return sha(listing.encode())


def test_fetch_extracts_an_archive_into_the_database_directory(catalog, refdata, root, httpx_mock):
    blob = tar_gz(("tool-1.0/db/hash.k2d", b"index"))
    archive_entry(catalog, blob, {"db/hash.k2d": sha(b"index")}, strip=1)
    httpx_mock.add_response(url=ARCHIVE_URL, content=blob)

    result = refdata("fetch", "idx")

    assert result.exit_code == 0, result.output
    assert sorted(p.relative_to(root).as_posix() for p in root.rglob("*")) == [
        "idx",
        "idx/db",
        "idx/db/hash.k2d",
    ]


@pytest.mark.parametrize(
    "crafted",
    [
        {"members": [("../../escaped", b"x")]},
        {"members": [("sub/../../../escaped", b"x")]},
        {"members": [("ABSOLUTE", b"x")]},
        {"members": [("out/escaped", b"x")], "link": ("out", "../../..", tarfile.SYMTYPE)},
        {"members": [], "link": ("escaped", "/etc/hosts", tarfile.SYMTYPE)},
        {"members": [], "link": ("escaped", "../../../outside", tarfile.LNKTYPE)},
    ],
    ids=["dotdot", "nested-dotdot", "absolute", "through-symlink", "symlink", "hardlink"],
)
def test_fetch_refuses_an_archive_member_that_could_leave_the_directory(
    catalog, refdata, root, tmp_path, httpx_mock, crafted
):
    members = [
        (str(tmp_path / "escaped") if name == "ABSOLUTE" else name, data)
        for name, data in crafted["members"]
    ]
    blob = tar_gz(*members, link=crafted.get("link"))
    archive_entry(catalog, blob, {"hash.k2d": sha(b"index")})
    httpx_mock.add_response(url=ARCHIVE_URL, content=blob)

    result = refdata("fetch", "idx")

    assert result.exit_code != 0
    assert "unsafe archive" in result.output.lower()
    assert list(root.iterdir()) == []
    assert not list(tmp_path.rglob("escaped"))


def test_fetch_extracts_an_uncompressed_tar(catalog, refdata, root, httpx_mock):
    """Hostile publishes its indexes as plain ``.tar``."""
    blob = gzip.decompress(tar_gz(("hash.k2d", b"index")))
    archive_entry(catalog, blob, {"hash.k2d": sha(b"index")})
    httpx_mock.add_response(url=ARCHIVE_URL, content=blob)

    result = refdata("fetch", "idx")

    assert result.exit_code == 0, result.output
    assert (root / "idx" / "hash.k2d").read_bytes() == b"index"


def test_fetch_refuses_an_archive_without_the_expected_files(catalog, refdata, root, httpx_mock):
    blob = tar_gz(("readme", b"x"))
    archive_entry(catalog, blob, {"hash.k2d": sha(b"index")})
    httpx_mock.add_response(url=ARCHIVE_URL, content=blob)

    result = refdata("fetch", "idx")

    assert result.exit_code != 0
    assert "hash.k2d" in result.output
    assert list(root.iterdir()) == []


@pytest.fixture
def staged(tmp_path):
    """A directory an operator copied in by hand."""
    path = tmp_path / "staged"
    path.mkdir()
    (path / "genome.fna.gz").write_bytes(PLAIN)
    return path


def test_register_installs_a_staged_directory_without_downloading(
    catalog, refdata, root, staged, httpx_mock
):
    result = refdata("register", "human", str(staged))

    assert result.exit_code == 0, result.output
    assert (root / "human").resolve() == staged.resolve()
    assert "not installed" not in refdata("list").output
    assert httpx_mock.get_requests() == []


def test_register_accepts_a_directory_staged_in_place(catalog, refdata, root):
    (root / "human").mkdir(parents=True)
    (root / "human" / "genome.fna.gz").write_bytes(PLAIN)

    result = refdata("register", "human", str(root / "human"))

    assert result.exit_code == 0, result.output
    assert (root / "human" / "genome.fna.gz").read_bytes() == PLAIN


@pytest.mark.parametrize(
    "content, problem", [(b"tampered", "checksum mismatch"), (None, "missing")]
)
def test_register_refuses_a_directory_that_does_not_match_the_catalog(
    catalog, refdata, root, staged, content, problem
):
    if content is None:
        (staged / "genome.fna.gz").unlink()
    else:
        (staged / "genome.fna.gz").write_bytes(content)

    result = refdata("register", "human", str(staged))

    assert result.exit_code != 0
    assert problem in result.output
    assert not (root / "human").exists()


def test_fetch_and_register_never_delete_the_operators_directory(
    catalog, refdata, root, staged, httpx_mock
):
    httpx_mock.add_response(url=PLAIN_URL, content=PLAIN)
    refdata("register", "human", str(staged))

    assert refdata("fetch", "--force", "human").exit_code == 0
    assert (staged / "genome.fna.gz").read_bytes() == PLAIN
    assert not (root / "human").is_symlink()

    result = refdata("register", "human", str(staged))
    assert result.exit_code != 0 and "already" in result.output
    assert (root / "human" / "genome.fna.gz").exists()


def test_verify_catches_a_file_changed_after_install(catalog, refdata, staged):
    refdata("register", "human", str(staged))
    good = refdata("verify")
    (staged / "genome.fna.gz").write_bytes(b"bit rot")
    bad = refdata("verify", "human")

    assert good.exit_code == 0 and "human: OK" in good.output
    assert bad.exit_code != 0 and "checksum mismatch" in bad.output


def test_verify_digests_a_whole_directory(catalog, refdata, tmp_path):
    files = {"schemes/a.txt": b"1\n", "alleles.fa": b">a\nAC\n"}
    archive_entry(catalog, b"unused", {"db/": tree_digest(files)})
    for name, data in files.items():
        (tmp_path / "mine" / "db" / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / "mine" / "db" / name).write_bytes(data)

    assert refdata("register", "idx", str(tmp_path / "mine")).exit_code == 0

    (tmp_path / "mine" / "db" / "schemes" / "a.txt").write_bytes(b"2\n")
    assert refdata("verify", "idx").exit_code != 0


def test_verify_with_nothing_installed_says_so(catalog, refdata):
    result = refdata("verify")

    assert result.exit_code == 0
    assert "No databases are installed" in result.output


# ── a Hostile index: an operator's mirror and Hostile's own cache directory ─


def test_the_shipped_hostile_index_can_come_from_a_mirror_and_is_still_pinned(
    refdata, root, httpx_mock, monkeypatch
):
    monkeypatch.setenv("HOSTILE_REPOSITORY_URL", "https://mirror.example.org/hostile/")
    url = "https://mirror.example.org/hostile/human-t2t-hla-argos985.tar"
    httpx_mock.add_response(url=url, content=b"not the index")

    result = refdata("fetch", "human-t2t-hla-argos985")

    assert result.exit_code != 0
    assert f"Checksum mismatch for {url}" in result.output
    assert list(root.iterdir()) == []


def test_fetch_into_a_hostile_cache_keeps_the_other_indexes(
    catalog, refdata, root, tmp_path, httpx_mock, monkeypatch
):
    cache = tmp_path / "cache"
    cache.mkdir()
    (cache / "mouse.1.bt2").write_bytes(b"mine")
    blob = tar_gz(("human.1.bt2", b"index"))
    archive_entry(catalog, blob, {"human.1.bt2": sha(b"index")})
    catalog["idx"] = dataclasses.replace(catalog["idx"], dir_env="HOSTILE_CACHE_DIR")
    monkeypatch.setenv("HOSTILE_CACHE_DIR", str(cache))
    httpx_mock.add_response(url=ARCHIVE_URL, content=blob, is_reusable=True)

    first = refdata("fetch", "idx")
    forced = refdata("fetch", "--force", "idx")

    assert first.exit_code == 0 and forced.exit_code == 0, forced.output
    assert sorted(p.name for p in cache.iterdir()) == ["human.1.bt2", "mouse.1.bt2"]
    assert not (root / "idx").exists()
    assert refdata("verify", "idx").exit_code == 0


# ── choosing databases during `jackpot init configure` ─────────────────────


@pytest.fixture
def configure(runner, root, tmp_path, monkeypatch):
    """Interactive scenario A configure; ``answers`` follow the identity prompts."""
    monkeypatch.setenv(jackpot_refdata.DIR_ENV_VAR, str(root))

    def run(answers: str, *args: str):
        command = ["init", "configure", "--scenario", "A", "--no-gh"]
        command += ["--instances-dir", str(tmp_path / "instances"), *args]
        # Three blank identity prompts (name, email, deployment URL) and "no"
        # to backend submission come first.
        return runner.invoke(cli, command, input="\n\n\nn\n" + answers)

    return run


def test_init_shows_sizes_and_fetches_only_the_chosen_databases(
    catalog, configure, root, httpx_mock
):
    catalog["other"] = Database("Other", "v1", 9, (Download(ARCHIVE_URL, sha(b"other")),))
    httpx_mock.add_response(url=PLAIN_URL, content=PLAIN)

    result = configure("y\ny\nn\n")

    assert result.exit_code == 0, result.output
    assert "1.5 MB" in result.output
    assert (root / "human" / "genome.fna.gz").read_bytes() == PLAIN
    assert not (root / "other").exists()


@pytest.mark.parametrize("args", [(), ("--non-interactive",)], ids=["declined", "non-interactive"])
def test_init_downloads_nothing_unless_asked(catalog, configure, root, httpx_mock, args):
    result = configure("n\n", *args)

    assert result.exit_code == 0, result.output
    assert not root.exists()
    assert httpx_mock.get_requests() == []


def test_init_refuses_a_download_that_fails_its_checksum(
    catalog, configure, root, tmp_path, httpx_mock
):
    httpx_mock.add_response(url=PLAIN_URL, content=b"tampered")

    result = configure("y\ny\n")

    assert result.exit_code != 0
    assert "checksum mismatch" in result.output.lower()
    assert list(root.iterdir()) == []
    assert (tmp_path / "instances" / "local" / "jackpot.toml").exists()


def test_init_refuses_the_committed_ci_instance_before_offering_downloads(
    catalog, configure, root, tmp_path
):
    result = configure("y\ny\n", "--instance-name", "ci")

    assert result.exit_code != 0
    assert "Critical Rule 56" in result.output
    assert not (tmp_path / "instances" / "ci").exists()
    assert not root.exists()


# ── .tar.zst archives, unpacked into a subdirectory (commec, ticket #469) ───────

needs_zstd = pytest.mark.skipif(shutil.which("zstd") is None, reason="zstd is not installed")
PART_URL = "https://refs.example.org/part-{}.tar.zst"


def tar_zst(*members: tuple[str, bytes]) -> bytes:
    plain = io.BytesIO()
    with tarfile.open(fileobj=plain, mode="w") as tar:
        for name, data in members:
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return subprocess.run(
        ["zstd", "-c"], input=plain.getvalue(), capture_output=True, check=True
    ).stdout


def two_part_entry(catalog, blobs: dict[str, bytes]) -> None:
    downloads = tuple(
        Download(PART_URL.format(part), sha(blob), archive=True, dest=part, manifest=f"{part}!")
        for part, blob in blobs.items()
    )
    files = {f"{part}/index.idx": sha(b"idx") for part in blobs}
    files |= {f"{part}/manifest.json": sha(f"{part}!".encode()) for part in blobs}
    catalog["multi"] = Database("Multi", "v1", 1, downloads, archive_files=files)


@needs_zstd
def test_fetch_unpacks_zstd_archives_into_their_subdirectories_and_writes_manifests(
    catalog, refdata, root, httpx_mock
):
    blobs = {"one": tar_zst(("./index.idx", b"idx")), "two": tar_zst(("./index.idx", b"idx"))}
    two_part_entry(catalog, blobs)
    for part, blob in blobs.items():
        httpx_mock.add_response(url=PART_URL.format(part), content=blob)

    result = refdata("fetch", "multi")

    assert result.exit_code == 0, result.output
    assert (root / "multi" / "one" / "index.idx").read_bytes() == b"idx"
    assert (root / "multi" / "two" / "manifest.json").read_text() == "two!"
    assert jackpot_refdata.is_installed("multi", root)


@needs_zstd
def test_fetch_refuses_a_zstd_archive_member_that_could_leave_the_directory(
    catalog, refdata, root, tmp_path, httpx_mock
):
    blobs = {"one": tar_zst(("../../escaped", b"x"))}
    two_part_entry(catalog, blobs)
    httpx_mock.add_response(url=PART_URL.format("one"), content=blobs["one"])

    result = refdata("fetch", "multi")

    assert result.exit_code != 0
    assert "unsafe archive" in result.output.lower()
    assert list(root.iterdir()) == []
    assert not list(tmp_path.rglob("escaped"))


@needs_zstd
def test_fetch_refuses_a_zstd_stream_that_is_not_zstd(catalog, refdata, root, httpx_mock):
    junk = b"not zstd at all"
    catalog["multi"] = Database(
        "Multi",
        "v1",
        1,
        (Download(PART_URL.format("one"), sha(junk), archive=True, dest="one"),),
        archive_files={"one/index.idx": sha(b"idx")},
    )
    httpx_mock.add_response(url=PART_URL.format("one"), content=junk)

    result = refdata("fetch", "multi")

    assert result.exit_code != 0
    assert list(root.iterdir()) == []


def test_fetch_says_how_to_install_zstd_when_it_is_missing(
    catalog, refdata, root, httpx_mock, monkeypatch
):
    blob = b"whatever"
    catalog["multi"] = Database(
        "Multi",
        "v1",
        1,
        (Download(PART_URL.format("one"), sha(blob), archive=True, dest="one"),),
        archive_files={"one/index.idx": sha(b"idx")},
    )
    httpx_mock.add_response(url=PART_URL.format("one"), content=blob)
    monkeypatch.setattr(shutil, "which", lambda name: None)

    result = refdata("fetch", "multi")

    assert result.exit_code != 0
    assert "zstd" in result.output and "install" in result.output.lower()
    assert list(root.iterdir()) == []


def test_shipped_commec_entry_asserts_every_index_it_needs_and_pins_its_downloads():
    entry = jackpot_refdata.CATALOG["commec"]

    assert len(entry.downloads) == 4
    for download in entry.downloads:
        assert download.url.startswith("https://databases.commec.io/")
        assert download.checksum.startswith("sha256:") and len(download.checksum) == 71
        assert download.archive and download.url.endswith(".tar.zst")
        assert download.manifest
    # The search tools read these indexes; a directory without them is not installed.
    for name in (
        "biorisk/biorisk.hmm.h3i",
        "best_match/protein/prot.pal",
        "best_match/nucleotide/nucl.nal",
        "low_concern/protein/low_concern.hmm.h3i",
        "low_concern/dna/low_concern.fasta.nin",
        "low_concern/rna/low_concern.cm.i1i",
        "control_lists/region_definitions.json",
    ):
        assert name in entry.files, name


def test_commec_is_not_installed_until_every_one_of_its_files_is_there(tmp_path):
    entry = jackpot_refdata.CATALOG["commec"]
    for name in entry.files:
        path = tmp_path / "commec" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if not name.endswith("/"):
            path.write_bytes(b"")

    assert jackpot_refdata.is_installed("commec", tmp_path)

    (tmp_path / "commec" / "best_match" / "protein" / "prot.pal").unlink()

    assert not jackpot_refdata.is_installed("commec", tmp_path)
