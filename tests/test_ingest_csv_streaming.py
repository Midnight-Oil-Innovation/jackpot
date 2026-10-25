"""B-LOC-5: /api/v1/ingest/csv reads the upload as a stream.

``run_csv_ingest`` accepts a whole string (the importer wizard) or an open
text stream (the endpoint, over the upload's spooled file). These tests pin
that the two give the same envelope, that undecodable bytes anywhere in the
file are rejected before any row is created, and that the endpoint never
reads the upload whole.

The per-row writer ``_ingest_one`` and the lab guard are stubbed, so nothing
here depends on a database: what is under test is how rows reach the reader.
"""

import io
import tempfile
import threading

import pytest
from starlette.datastructures import UploadFile

from backend.database import get_db_dep
from backend.main import app
from backend.routers import ingest
from backend.routers.ingest import run_csv_ingest

_HEADER = "sample_id,organism_name,lab_id,files\n"
_MIXED_CSV = (
    _HEADER
    + "STREAM-001,Salmonella enterica,1,STREAM-001_R1.fastq.gz\n"
    + "STREAM-BAD,Salmonella enterica,1,\n"  # no files -> row fails
    + "STREAM-002,Salmonella enterica,1,STREAM-002_R1.fastq.gz\n"
)


@pytest.fixture
def stubbed_row_writer(monkeypatch):
    """Replace the DB-bound per-row steps; returns the list of sample_ids written."""
    written: list[str] = []

    def fake_ingest_one(metadata, *_args, **_kwargs):
        written.append(metadata["sample_id"])
        return {"id": len(written)}, []

    monkeypatch.setattr(ingest, "_require_sample_create", lambda *_args: None)
    monkeypatch.setattr(ingest, "_ingest_one", fake_ingest_one)
    return written


@pytest.fixture
def stubbed_endpoint(monkeypatch, stubbed_row_writer):
    """Take identity and the DB session out of the endpoint's way."""
    monkeypatch.setattr(ingest, "get_current_user", lambda _request: {"id": 1})
    app.dependency_overrides[get_db_dep] = lambda: None
    yield stubbed_row_writer
    app.dependency_overrides.pop(get_db_dep, None)


def test_run_csv_ingest_stream_matches_string(stubbed_row_writer):
    user = {"id": 1}
    from_string = run_csv_ingest(csv_text=_MIXED_CSV, user=user, db=None)
    from_stream = run_csv_ingest(csv_text=io.StringIO(_MIXED_CSV), user=user, db=None)

    assert from_string["data"]["success"] == 2
    assert from_string["data"]["failed"] == 1
    assert from_stream["data"]["success"] == from_string["data"]["success"]
    assert from_stream["data"]["failed"] == from_string["data"]["failed"]
    assert from_stream["data"]["errors"] == from_string["data"]["errors"]


async def test_ingest_csv_utf8_validation_rejects_mid_file_bad_bytes(client, stubbed_endpoint):
    # Enough valid rows that the bad bytes land after the first read chunk, so
    # a decoder that only looked at the head of the file would let them by.
    filler = "".join(
        f"STREAM-{i:05d},Salmonella enterica,1,STREAM-{i:05d}_R1.fastq.gz\n" for i in range(3000)
    )
    body = (_HEADER + filler).encode() + b"\xff\xfe,Salmonella enterica,1,x.fastq.gz\n"
    assert len(body) > ingest._CSV_UTF8_CHUNK_BYTES

    resp = await client.post(
        "/api/v1/ingest/csv",
        files={"file": ("batch.csv", body, "text/csv")},
    )

    assert resp.status_code == 422
    assert "CSV must be UTF-8 encoded" in resp.text
    assert stubbed_endpoint == []  # rejected before any row was created


async def test_ingest_csv_endpoint_does_not_call_file_read(client, stubbed_endpoint, monkeypatch):
    def forbidden_read(self, *args, **kwargs):
        raise AssertionError("file.read() must not be called")

    # FastAPI's UploadFile is Starlette's; patching the class covers the
    # instance the endpoint receives.
    monkeypatch.setattr(UploadFile, "read", forbidden_read)

    resp = await client.post(
        "/api/v1/ingest/csv",
        files={"file": ("batch.csv", _MIXED_CSV.encode(), "text/csv")},
    )

    assert resp.status_code == 200, resp.text
    assert resp.json()["data"]["success"] == 2
    assert stubbed_endpoint == ["STREAM-001", "STREAM-002"]


async def test_ingest_csv_upload_spilled_to_disk_is_fully_ingested(client, stubbed_endpoint):
    # Past Starlette's spool threshold the upload is rolled to a real file, and
    # the endpoint must rewind it after the UTF-8 pass: the rewind is what
    # hands the reader the whole file rather than an empty tail.
    rows = 20000
    body = (
        _HEADER
        + "".join(
            f"STREAM-{i:05d},Salmonella enterica,1,STREAM-{i:05d}_R1.fastq.gz\n"
            for i in range(rows)
        )
    ).encode()
    assert len(body) > 1024 * 1024

    resp = await client.post(
        "/api/v1/ingest/csv",
        files={"file": ("big.csv", body, "text/csv")},
    )

    assert resp.status_code == 200, resp.text
    assert resp.json()["data"]["success"] == rows
    assert len(stubbed_endpoint) == rows


async def test_ingest_csv_utf8_prescan_runs_off_the_event_loop(
    client, stubbed_endpoint, monkeypatch
):
    # The pre-scan reads the whole upload in chunks; done inline in the async
    # handler those reads stall every other request for as long as the file is
    # large. The test runs on the event-loop thread, so a read on any other
    # thread was handed off.
    loop_thread = threading.get_ident()
    scan_threads: list[int] = []
    real_read = tempfile.SpooledTemporaryFile.read

    def spying_read(self, size=-1):
        if size == ingest._CSV_UTF8_CHUNK_BYTES:  # the pre-scan's reads
            scan_threads.append(threading.get_ident())
        return real_read(self, size)

    monkeypatch.setattr(tempfile.SpooledTemporaryFile, "read", spying_read)

    resp = await client.post(
        "/api/v1/ingest/csv",
        files={"file": ("batch.csv", _MIXED_CSV.encode(), "text/csv")},
    )

    assert resp.status_code == 200, resp.text
    assert scan_threads, "the pre-scan read nothing"
    assert loop_thread not in scan_threads


async def test_ingest_csv_char_split_across_prescan_chunks_is_accepted(client, stubbed_endpoint):
    # A 3-byte character whose bytes straddle the 64 KiB read boundary is valid
    # UTF-8; a decoder that treated each chunk on its own would reject it.
    head = _HEADER.encode()
    row_one = lambda pad: f"STREAM-001,{'x' * pad},1,a.fastq.gz\n".encode()  # noqa: E731
    row_two_lead = b"STREAM-002,"
    pad = ingest._CSV_UTF8_CHUNK_BYTES - 1 - len(head) - len(row_one(0)) - len(row_two_lead)
    body = head + row_one(pad) + row_two_lead + "€".encode() + b",1,b.fastq.gz\n"
    boundary = ingest._CSV_UTF8_CHUNK_BYTES
    assert body[boundary - 1 : boundary + 2] == "€".encode()  # split: 1 byte | 2 bytes

    resp = await client.post("/api/v1/ingest/csv", files={"file": ("s.csv", body, "text/csv")})

    assert resp.status_code == 200, resp.text
    assert resp.json()["data"]["success"] == 2


async def test_ingest_csv_bad_bytes_in_first_chunk_are_rejected(client, stubbed_endpoint):
    body = _HEADER.encode() + b"\xff\xfe,Salmonella enterica,1,x.fastq.gz\n"

    resp = await client.post("/api/v1/ingest/csv", files={"file": ("b.csv", body, "text/csv")})

    assert resp.status_code == 422
    assert "CSV must be UTF-8 encoded" in resp.text
    assert stubbed_endpoint == []
