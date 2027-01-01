# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2024-present Glen Otero
"""S3 / MinIO-specific tests."""

from __future__ import annotations

import io
from unittest.mock import Mock

import boto3.exceptions
import pytest
import s3transfer.exceptions
from botocore.exceptions import ClientError, NoCredentialsError

from backend.config import get_settings
from backend.storage.base import StorageBackend
from backend.storage.exceptions import StorageError
from backend.storage.factory import clear_cache, get_storage_backend
from backend.storage.s3 import S3StorageBackend
from backend.storage.settings import JackpotBucket


def test_s3_uri_format(minio_endpoint: str, minio_bucket: str) -> None:
    backend = S3StorageBackend(
        bucket_name=minio_bucket,
        region="us-east-1",
        endpoint_url=minio_endpoint,
        access_key="minioadmin",
        secret_key="minioadmin",
        use_path_style=True,
        backend_name="minio",
    )
    assert backend.get_uri("a/b.txt") == f"s3://{minio_bucket}/a/b.txt"


def _offline_backend() -> S3StorageBackend:
    """A backend whose client is never called for real — the transfers are stubbed."""
    return S3StorageBackend(
        bucket_name="jackpot-test",
        region="us-east-1",
        endpoint_url="http://127.0.0.1:1",
        access_key="k",
        secret_key="s",
        use_path_style=True,
        backend_name="minio",
    )


@pytest.mark.parametrize(
    ("transfer", "exc"),
    [
        # boto3's own wrappers. S3UploadFailedError descends from Boto3Error,
        # which shares no ancestor with BotoCoreError or ClientError.
        ("upload_fileobj", boto3.exceptions.S3UploadFailedError("multipart upload failed")),
        ("download_fileobj", boto3.exceptions.RetriesExceededError(OSError("reset"))),
        # s3transfer's, which are bare Exceptions. download.py raises this one
        # when a chunk fails past its retry budget mid-stream.
        ("upload_fileobj", s3transfer.exceptions.S3UploadFailedError("part failed")),
        ("download_fileobj", s3transfer.exceptions.RetriesExceededError(OSError("reset"))),
    ],
)
def test_managed_transfer_failures_surface_as_storage_errors(
    transfer: str, exc: BaseException, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Managed-transfer failures must still surface as StorageError.

    Both hierarchies on purpose: narrowing the catch to Boto3Error would still
    pass the boto3.* cases and fail the s3transfer.* ones.
    """
    backend = _offline_backend()
    monkeypatch.setattr(backend._client, transfer, Mock(side_effect=exc))

    with pytest.raises(StorageError) as excinfo:
        if transfer == "upload_fileobj":
            backend.upload("a/b.txt", io.BytesIO(b"payload"))
        else:
            backend.download("a/b.txt", io.BytesIO())

    # Load-bearing, not decoration: if the monkeypatch ever stops taking effect,
    # head_object reaches the dead endpoint and raises StorageBackendUnavailableError,
    # which is a StorageError — so pytest.raises above would pass on nothing.
    assert excinfo.value.__cause__ is exc


@pytest.mark.parametrize("method", ["exists", "delete", "stat", "list_objects"])
def test_credential_failure_surfaces_as_storage_error(
    method: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A missing or unusable credential must still surface as StorageError.

    NoCredentialsError is a BotoCoreError, which shares no ancestor with
    ClientError -- and these four methods caught only ClientError and
    EndpointConnectionError, so it escaped. upload/download were already
    covered by their positional catch, and presign_url/health_check name
    BotoCoreError outright.
    """
    backend = _offline_backend()
    exc = NoCredentialsError()

    if method == "list_objects":
        paginator = Mock()
        paginator.paginate.side_effect = exc
        monkeypatch.setattr(backend._client, "get_paginator", Mock(return_value=paginator))
    else:
        api = {"exists": "head_object", "delete": "delete_object", "stat": "head_object"}[method]
        monkeypatch.setattr(backend._client, api, Mock(side_effect=exc))

    with pytest.raises(StorageError) as excinfo:
        if method == "exists":
            backend.exists("a/b.txt")
        elif method == "delete":
            backend.delete("a/b.txt")
        elif method == "stat":
            backend.stat("a/b.txt")
        else:
            list(backend.list_objects())

    # Identity, and it is the anti-vacuity guard. All four methods fail on their
    # own against the dead endpoint, as StorageBackendUnavailableError -- itself
    # a StorageError, so pytest.raises alone would pass on the wrong failure.
    # `exc` is reachable only through the stub, so `is exc` holds only if the
    # stub fired.
    assert excinfo.value.__cause__ is exc

    # And plain StorageError, not the Unavailable subclass: a credential that
    # will not refresh is not a reachability problem, and pytest.raises accepts
    # any subclass, so nothing above pins which mapping ran.
    assert type(excinfo.value) is StorageError


def test_a_versioned_bucket_keeps_a_deleted_object_recoverable(
    minio_endpoint: str, minio_bucket: str
) -> None:
    """#503. Until the version itself is deleted; the delete marker holds no bytes."""
    backend = S3StorageBackend(
        bucket_name=minio_bucket,
        region="us-east-1",
        endpoint_url=minio_endpoint,
        access_key="minioadmin",
        secret_key="minioadmin",
        use_path_style=True,
    )
    s3 = backend._client
    s3.put_bucket_versioning(Bucket=minio_bucket, VersioningConfiguration={"Status": "Enabled"})
    backend.upload("a.fastq", io.BytesIO(b"reads"))

    backend.delete("a.fastq")

    assert backend.exists("a.fastq") is False
    assert backend.is_recoverable("a.fastq") is True
    left = s3.list_object_versions(Bucket=minio_bucket)
    for version in left["Versions"]:
        s3.delete_object(Bucket=minio_bucket, Key="a.fastq", VersionId=version["VersionId"])
    assert backend.is_recoverable("a.fastq") is False  # with the delete marker still there
    for marker in left["DeleteMarkers"]:  # or the fixture cannot delete the bucket
        s3.delete_object(Bucket=minio_bucket, Key="a.fastq", VersionId=marker["VersionId"])


def test_a_denied_version_listing_surfaces_as_storage_error() -> None:
    backend = _offline_backend()
    backend._client = Mock()
    backend._client.get_paginator.return_value.paginate.side_effect = ClientError(
        {"Error": {"Code": "AccessDenied"}}, "ListObjectVersions"
    )
    with pytest.raises(StorageError):
        backend.is_recoverable("a.fastq")


def _gcs_over_s3(monkeypatch: pytest.MonkeyPatch, versions: list[str]) -> StorageBackend:
    """What ``STORAGE_BACKEND=gcs`` selects, with a version listing that answers ``versions``."""
    monkeypatch.setenv("STORAGE_BACKEND", "gcs")
    monkeypatch.setenv("JACKPOT_CRED_GCS_HMAC_ACCESS_KEY", "k")
    monkeypatch.setenv("JACKPOT_CRED_GCS_HMAC_SECRET", "s")
    get_settings.cache_clear()
    clear_cache()
    backend = get_storage_backend(JackpotBucket.SEQUENCES)
    assert isinstance(backend, S3StorageBackend)
    monkeypatch.setattr(backend, "_client", Mock())
    backend._client.get_paginator.return_value.paginate.return_value = [
        {"Versions": [{"Key": key} for key in versions]}
    ]
    return backend


@pytest.fixture
def _fresh_backends():
    yield
    get_settings.cache_clear()
    clear_cache()


def test_gcs_over_the_s3_api_reports_a_version_it_finds(monkeypatch, _fresh_backends) -> None:
    assert _gcs_over_s3(monkeypatch, ["a.fastq"]).is_recoverable("a.fastq") is True


def test_gcs_over_the_s3_api_cannot_say_an_object_is_gone(monkeypatch, _fresh_backends) -> None:
    """#503. The S3 API does not list what GCS soft-deletes, which it does by default."""
    with pytest.raises(StorageError, match="soft-deleted"):
        _gcs_over_s3(monkeypatch, []).is_recoverable("a.fastq")
