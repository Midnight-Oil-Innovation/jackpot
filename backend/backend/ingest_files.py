# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2024-present Glen Otero
"""Shared file registration logic for all ingest paths.

Phase P0f F-6. Used by ``/api/v1/ingest/upload``, ``/csv``, ``/globus``,
and the new ``/register`` endpoint. Centralizes cheap fingerprint +
dedup + ``sample_files`` row creation so all four ingest paths have
identical behaviour.

See ``spec.md`` Phase P0f Specification, Critical Rules 57 (no copy on
ingest, default ``EXTERNAL``) and 58 (``sample_files`` is the dedup
primitive — content hash, not URI, is the logical key).
"""

from __future__ import annotations

import os
from urllib.parse import urlparse

from backend.database import execute_query, execute_write
from backend.file_detector import get_file_type
from backend.file_fingerprint import cheap_fingerprint

# User-facing storage intents accepted at registration time.
# ``STAGED`` and ``BROKEN`` are internal lifecycle states managed by
# the verification job and pipeline staging — they are never a valid
# *intent* a caller can request.
VALID_STORAGE_INTENTS: frozenset[str] = frozenset({"EXTERNAL", "MANAGED", "MIRRORED"})

# read_direction values accepted on sample_files via register_file.
VALID_ROLES: frozenset[str] = frozenset({"R1", "R2", "LONG_READ", "ASSEMBLY", "OTHER"})


def _filename_from_uri(uri: str) -> str:
    parsed = urlparse(uri)
    path = parsed.path if parsed.scheme else uri
    name = os.path.basename(path) or uri
    return name


def register_file(
    uri: str,
    storage_intent: str,
    sample_id_fk: int,
    role: str,
    *,
    conn,
    ingest_method: str = "register",
    precomputed_fingerprint: tuple[int, str, str] | None = None,
    library_layout: str | None = None,
    lane: str | None = None,
    chunk_index: int | None = None,
) -> tuple[int, bool]:
    """Register a file by URI. Returns ``(sample_files_id, was_dedup)``.

    Records the cheap fingerprint (or accepts a precomputed one when
    the caller already has the bytes in hand) and inserts a new
    ``sample_files`` row with the requested ``storage_state``.

    Nothing is linked to another URI here: a fingerprint leaves the middle
    of the file unread, so anyone can craft a different file that matches
    it. ``compute_full_content_hash`` merges rows whose full SHA-256 is
    equal (Critical Rule 58).

    A ``uri`` that already has a row (the column is UNIQUE) returns that
    row with ``was_dedup=True`` when the fingerprint is unchanged and
    either the row belongs to this sample or the URI is an ``sra://``
    accession, which names immutable content. Otherwise it is refused: a
    path can be rewritten in the middle without the fingerprint moving.

    Per Critical Rule 57 the caller is responsible for choosing
    ``storage_intent`` — ``EXTERNAL`` is the system-wide default.

    Raises:
        ValueError: ``storage_intent`` not in :data:`VALID_STORAGE_INTENTS`,
            ``role`` not in :data:`VALID_ROLES`, or ``uri`` already
            registered.
        FileNotFoundError, PermissionError, OSError: URI unreachable
            (caller surfaces ``FILE_UNREACHABLE``).
    """
    if storage_intent not in VALID_STORAGE_INTENTS:
        raise ValueError(
            f"Invalid storage_intent {storage_intent!r}; "
            f"must be one of {sorted(VALID_STORAGE_INTENTS)}."
        )
    if role not in VALID_ROLES:
        raise ValueError(f"Invalid role {role!r}; must be one of {sorted(VALID_ROLES)}.")

    if precomputed_fingerprint is not None:
        size_bytes, head_hash, tail_hash = precomputed_fingerprint
    else:
        size_bytes, head_hash, tail_hash = cheap_fingerprint(uri)

    existing = execute_query(
        """
        SELECT id, sample_id_fk, file_size_bytes, head64k_hash, tail64k_hash
          FROM sample_files
         WHERE uri = :u
        """,
        {"u": uri},
        conn=conn,
    )
    if existing:
        row = existing[0]
        unchanged = (row["file_size_bytes"], row["head64k_hash"], row["tail64k_hash"]) == (
            size_bytes,
            head_hash,
            tail_hash,
        )
        if unchanged and (row["sample_id_fk"] == sample_id_fk or urlparse(uri).scheme == "sra"):
            return (row["id"], True)
        raise ValueError(f"{uri} is already registered.")

    # New file: insert. file-type detection delegated to file_detector
    # per Critical Rule 20 — never reimplement extension parsing here.
    filename = _filename_from_uri(uri)
    file_type = get_file_type(filename)

    if library_layout is None:
        library_layout = "PAIRED" if role in ("R1", "R2") else "UNPAIRED"

    rows = execute_write(
        """
        INSERT INTO sample_files (
            sample_id_fk, uri, filename,
            file_size_bytes, head64k_hash, tail64k_hash,
            file_type, library_layout, read_direction,
            lane, chunk_index,
            storage_state, first_seen_at,
            scrub_status, pii_scan_status, ingest_method
        ) VALUES (
            :sid, :uri, :fn,
            :sz, :hh, :th,
            :ft, :ll, :rd,
            :ln, :ci,
            CAST(:ss AS file_storage_state), NOW(),
            'PENDING', 'PENDING', :im
        )
        RETURNING id
        """,
        {
            "sid": sample_id_fk,
            "uri": uri,
            "fn": filename,
            "sz": size_bytes,
            "hh": head_hash,
            "th": tail_hash,
            "ft": file_type,
            "ll": library_layout,
            "rd": role,
            "ln": lane,
            "ci": chunk_index,
            "ss": storage_intent,
            "im": ingest_method,
        },
        conn=conn,
    )
    return (rows[0]["id"], False)


__all__ = [
    "VALID_ROLES",
    "VALID_STORAGE_INTENTS",
    "register_file",
]
