"""Two spellings of one object are one object (#459, Critical Rule 73).

The oracle is what the readers and the storage delete actually open. The
canonical form is a second implementation of that predicate, so it is run
against the oracle over spellings the storage layer never emits. Refusing a
spelling is always acceptable; joining two objects, or missing that two
spellings are one, is not.
"""

import itertools
import os
import uuid
from urllib.parse import urlparse

import pytest
from test_ingest_register import _base_metadata, _cleanup_sample
from test_sample_deletion import _cleanup, _mk_sample

from backend.database import execute_query, execute_write
from backend.file_fingerprint import canonical_uri, object_of, uri_names
from backend.ingest_files import register_file

# ── the predicate, against what the readers open ────────────────────────────

_BUCKET_SPELLINGS = [
    f"{scheme}://{bucket}{slashes}{key}{tail}"
    for scheme, bucket, slashes, key, tail in itertools.product(
        ["gs", "s3", "GS", "S3", "minio"],
        ["b", "B", "other"],
        ["/", "//", "///"],
        ["d/k", "d//k", "d/K", "d/k/", "d/../k", "d%2Fk"],
        ["", "?v=1", "#f", "?", "#"],
    )
]
_MALFORMED = [
    "",
    "gs://",
    "gs://b",
    "gs:///b/d/k",
    "gs:/b/d/k",
    "gs:b/d/k",
    " gs://b/d/k",
    "gs://b/d/k\n",
    "gs://b/d/\tk",
    "ftp://b/d/k",
    "file://host/etc/hosts",
    "file:relative",
    "file://",
    "relative/path",
    "sra://",
    "sra://SRR1/extra",
    "sra://SRR 1",
]


def _accepted(uri: str) -> str | None:
    try:
        return canonical_uri(uri)
    except ValueError:
        return None


def _delete_target(uri: str) -> tuple[str, str]:
    """What ``deletion._delete_storage_uri`` and the range reads address."""
    parsed = urlparse(uri)
    return (parsed.netloc.lower(), parsed.path.lstrip("/"))


def test_bucket_spellings_match_exactly_when_they_address_one_object():
    accepted = {u: c for u in _BUCKET_SPELLINGS if (c := _accepted(u))}
    assert len(accepted) > 100  # the comparison below has something to compare

    for a, b in itertools.combinations(accepted, 2):
        same = _delete_target(a) == _delete_target(b)
        assert bool(set(uri_names(accepted[a])) & set(uri_names(accepted[b]))) is same, (a, b)
        assert (object_of(a) == object_of(b)) is same, (a, b)


def test_queries_and_fragments_are_refused():
    for uri in _BUCKET_SPELLINGS:
        if "?" in uri or "#" in uri:
            assert _accepted(uri) is None, uri
            # The vacuum guard reads stored values that predate any check.
            assert object_of(uri) == _delete_target(uri), uri


@pytest.mark.parametrize("uri", _MALFORMED)
def test_malformed_uris_are_refused_or_stable(uri):
    canonical = _accepted(uri)
    if canonical is not None:
        assert canonical_uri(canonical) == canonical
        assert not any(c.isspace() for c in canonical)


@pytest.mark.parametrize(
    "uri", ["", "gs://", "gs:///b/d/k", "file://host/etc/hosts", "relative/path", "ftp://b/d/k"]
)
def test_known_bad_shapes_are_refused(uri):
    with pytest.raises(ValueError):
        canonical_uri(uri)


@pytest.fixture
def tree(tmp_path):
    """One file reachable many ways, and near-misses that are other files."""
    (tmp_path / "d" / "sub").mkdir(parents=True)
    (tmp_path / "d" / "f.fastq").write_bytes(b"@r\nACGT\n+\nIIII\n")
    (tmp_path / "d" / "g.fastq").write_bytes(b"@r\nACGT\n+\nIIII\n")
    (tmp_path / "d" / "sub" / "f.fastq").write_bytes(b"@r\nTTTT\n+\nIIII\n")
    (tmp_path / "link.fastq").symlink_to(tmp_path / "d" / "f.fastq")
    (tmp_path / "linkdir").symlink_to(tmp_path / "d")
    return tmp_path


def _file_spellings(root) -> tuple[str, list[str]]:
    real = f"{root}/d/f.fastq"
    paths = [
        real,
        f"{root}//d///f.fastq",
        f"{root}/d/./f.fastq",
        f"{root}/d/sub/../f.fastq",
        f"{root}/link.fastq",
        f"{root}/linkdir/f.fastq",
        f"/{real}",
    ]
    spellings = [f"file://{p}" for p in paths] + paths
    spellings += [f"FILE://{real}", f"file://localhost{real}", f"file://LocalHost{real}"]
    spellings += [f"file:{real}"]
    return real, spellings


def test_file_spellings_match_exactly_when_they_open_one_file(tree):
    _, spellings = _file_spellings(tree)
    others = [f"file://{tree}/d/g.fastq", f"file://{tree}/d/sub/f.fastq"]
    accepted = {u: c for u in spellings + others if (c := _accepted(u))}
    assert len(accepted) > 10

    for a, b in itertools.combinations(accepted, 2):
        opened = [urlparse(u).path if urlparse(u).scheme else u for u in (a, b)]
        assert (accepted[a] == accepted[b]) is os.path.samefile(*opened), (a, b)


# ── through registration: an alias never reaches another sample's row ───────

_FP = (1024, "h" * 64, "t" * 64)


@pytest.fixture
def two_samples():
    ids = [f"URI-{uuid.uuid4().hex[:10]}" for _ in range(2)]
    rows = [_mk_sample(s) for s in ids]
    yield rows
    for s in ids:
        _cleanup(s)


def _register(uri, sample) -> tuple[int, bool]:
    return register_file(
        uri, "EXTERNAL", sample["id"], "R1", conn=None, precomputed_fingerprint=_FP
    )


def _rows_of(sample) -> list[dict]:
    return execute_query(
        "SELECT id, uri, alternate_uris FROM sample_files WHERE sample_id_fk = :s",
        {"s": sample["id"]},
    )


def _assert_refused_or_separate(uri, owner_row, sample):
    try:
        row_id, was_dedup = _register(uri, sample)
    except ValueError:
        return
    assert (row_id != owner_row, was_dedup) == (True, False), uri


@pytest.mark.parametrize("held_as", ["primary", "alias"])
def test_no_bucket_spelling_reaches_another_samples_row(two_samples, held_as):
    owner, other = two_samples
    key = f"{uuid.uuid4().hex}/r1.fastq.gz"
    held = f"gs://lab-archive/{key}"
    if held_as == "primary":
        owner_row, _ = _register(held, owner)
    else:
        owner_row, _ = _register(f"gs://lab-archive/primary-{key}", owner)
        execute_write(
            "UPDATE sample_files SET alternate_uris = ARRAY[:u] WHERE id = :id",
            {"u": held, "id": owner_row},
        )

    for uri in [
        held,
        f"s3://lab-archive/{key}",
        f"GS://lab-archive/{key}",
        f"S3://LAB-ARCHIVE//{key}",
        f"minio://lab-archive/{key}",
        f"gs://lab-archive///{key}",
        f"{held}?generation=1",
        f"{held}#x",
        f"{held}\n",
    ]:
        with pytest.raises(ValueError):
            _register(uri, other)

    assert _rows_of(other) == []
    assert [r["id"] for r in _rows_of(owner)] == [owner_row]
    # The owner naming it again is still the same reference.
    assert _register(f"s3://lab-archive//{key}", owner) == (owner_row, True)


def test_no_file_spelling_reaches_another_samples_row(two_samples, tree):
    owner, other = two_samples
    real, spellings = _file_spellings(tree)
    owner_row, _ = _register(f"file://{tree}/link.fastq", owner)
    assert _rows_of(owner)[0]["uri"] == f"file://{os.path.realpath(real)}"

    for uri in spellings:
        _assert_refused_or_separate(uri, owner_row, other)

    assert _rows_of(other) == []


def test_sra_spellings_name_one_accession(two_samples):
    """The one link allowed across samples: an accession is immutable."""
    owner, other = two_samples
    acc = f"SRR{uuid.uuid4().int % 10**9}"
    owner_row, _ = _register(f"sra://{acc}", owner)

    for uri in [f"SRA://{acc.lower()}", f"sra:{acc}", f"sra:///{acc}"]:
        assert _register(uri, other) == (owner_row, True)
    with pytest.raises(ValueError):
        _register(f"sra://{acc}/extra", other)


@pytest.mark.asyncio
@pytest.mark.parametrize("scheme", ["gs", "s3"])
async def test_csv_cannot_claim_a_file_held_as_an_alias(client, two_samples, scheme):
    owner, _ = two_samples
    name = f"{uuid.uuid4().hex}.fastq.gz"
    sid = f"URI-CSV-{uuid.uuid4().hex[:8]}"
    owner_row, _ = _register(f"gs://lab-archive/primary-{name}", owner)
    execute_write(
        "UPDATE sample_files SET alternate_uris = ARRAY[:u] WHERE id = :id",
        {"u": f"{scheme}://jackpot-staging/{sid}/{name}", "id": owner_row},
    )
    meta = _base_metadata(sid)
    cells = {k: ";".join(v) if isinstance(v, list) else str(v) for k, v in meta.items()}
    cells["files"] = name
    body = ",".join(cells) + "\n" + ",".join(cells.values()) + "\n"

    try:
        resp = await client.post(
            "/api/v1/ingest/csv", files={"file": ("rows.csv", body.encode(), "text/csv")}
        )
        assert "already registered" in resp.text, resp.text
        assert execute_query("SELECT 1 FROM sample_files WHERE filename = :f", {"f": name}) == []
    finally:
        _cleanup_sample(sid)


# ── vacuum keeps what another sample still names ────────────────────────────


def _reference(sample, uri, how):
    if how == "content column":
        execute_write(
            "UPDATE samples SET consensus_fasta_uri = :u WHERE id = :id",
            {"u": uri, "id": sample["id"]},
        )
        return
    column = {"file row": "uri", "raw uri": "raw_uri", "alias": "alternate_uris"}[how]
    row_id, _ = _register(f"gs://elsewhere/{uuid.uuid4().hex}.fastq.gz", sample)
    value = "ARRAY[:u]" if how == "alias" else ":u"
    execute_write(
        f"UPDATE sample_files SET {column} = {value} WHERE id = :id", {"u": uri, "id": row_id}
    )


@pytest.mark.parametrize("how", ["file row", "raw uri", "alias", "content column"])
@pytest.mark.parametrize("spelling", ["gs://{}", "s3://{}", "GS://{}", "s3:///{}", "gs://{}?v=1"])
def test_vacuum_keeps_an_object_another_sample_names(two_samples, monkeypatch, how, spelling):
    from backend import deletion

    leaving, staying = two_samples
    path = f"jackpot-sequences/{uuid.uuid4().hex}/R1.fastq.gz"
    if spelling == "s3:///{}":  # doubled slash before the key, not an empty bucket
        other_spelling = f"s3://{path.replace('/', '//', 1)}"
    else:
        other_spelling = spelling.format(path)
    mine = f"gs://jackpot-sequences/{uuid.uuid4().hex}/mine.fastq.gz"
    execute_write(
        "UPDATE samples SET fastq_r1_uri = :a, fastq_r2_uri = :b, "
        "deletion_status = 'TOMBSTONED', "
        "deletion_requested_at = NOW(), tombstoned_at = NOW() WHERE id = :id",
        {"a": f"gs://{path}", "b": mine, "id": leaving["id"]},
    )
    _reference(staying, other_spelling, how)
    deleted = []
    monkeypatch.setattr(deletion, "file_exists", lambda bucket, key: True)
    monkeypatch.setattr(deletion, "file_recoverable", lambda bucket, key: False)
    monkeypatch.setattr(deletion, "delete_file", lambda b, k: deleted.append(f"gs://{b}/{k}"))
    row = execute_query("SELECT * FROM samples WHERE id = :id", {"id": leaving["id"]})[0]

    deletion.vacuum_sample(row, None, None, trigger="scheduled")

    assert deleted == [mine]


def test_vacuum_retry_keeps_an_object_registered_since_the_failure(two_samples, monkeypatch):
    from backend import deletion

    leaving, staying = two_samples
    uri = f"gs://jackpot-sequences/{uuid.uuid4().hex}/R1.fastq.gz"
    execute_write(
        "UPDATE samples SET fastq_r1_uri = :u, deletion_status = 'TOMBSTONED', "
        "deletion_requested_at = NOW(), tombstoned_at = NOW() WHERE id = :id",
        {"u": uri, "id": leaving["id"]},
    )

    def fail(bucket, key):
        raise deletion.StorageError("down")

    monkeypatch.setattr(deletion, "file_exists", lambda bucket, key: True)
    monkeypatch.setattr(deletion, "file_recoverable", lambda bucket, key: False)
    monkeypatch.setattr(deletion, "delete_file", fail)
    row = execute_query("SELECT * FROM samples WHERE id = :id", {"id": leaving["id"]})[0]
    deletion.vacuum_sample(row, None, None, trigger="scheduled")
    _reference(staying, uri.replace("gs://", "s3://"), "content column")
    deleted = []
    monkeypatch.setattr(deletion, "delete_file", lambda b, k: deleted.append(k))

    deletion.retry_failed_storage_deletes(None)

    assert not [k for k in deleted if k in uri]
