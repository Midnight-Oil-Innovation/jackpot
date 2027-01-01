"""Whole-file content checks for uploaded sequence files.

Files are streamed in fixed-size chunks, so memory does not grow with them.
Filenames are never read here (Critical Rule 11): the caller says what the file
claims to be.
"""

import gzip
import zlib
from collections import deque
from collections.abc import Iterable, Iterator
from pathlib import Path
from time import monotonic
from typing import IO, NamedTuple

_CHUNK_BYTES = 1 << 20
# Bounds memory on a file with no newlines. Far above any real read.
_MAX_RECORD_BYTES = 32 << 20
# The expansion-ratio limit applies only past this much output, so a tiny,
# very repetitive file is not mistaken for a bomb.
_RATIO_FLOOR_BYTES = 16 << 20
_GZIP_MAGIC = b"\x1f\x8b"
_IUPAC = b"ACGTUNRYSWKMBDHV"  # nucleotide codes
_BASES = _IUPAC + _IUPAC.lower()
_PHRED = bytes(range(33, 127))


class SequenceContentError(Exception):
    """The file's content is unusable; the message says why."""

    status_code = 400


class SequenceTooLargeError(SequenceContentError):
    status_code = 413


class FastqStats(NamedTuple):
    reads: int
    longest: int  # bases in the longest read


def deadline_in(seconds: int) -> float:
    """The ``deadline`` to give ``check_sequence_file`` for every file of one request."""
    return monotonic() + seconds


def check_sequence_file(
    path: Path,
    file_type: str,
    *,
    compressed: bool,
    max_decompressed_bytes: int,
    max_compression_ratio: int,
    max_reads: int,
    deadline: float,
) -> FastqStats | None:
    """Read the whole file; return its read count and longest read if ``file_type`` is FASTQ.

    Every FASTQ record must be four lines. Other types are only decompressed,
    so the size and time limits still hold for them.
    """
    with path.open("rb") as raw:
        is_gzip = raw.read(2) == _GZIP_MAGIC
    if is_gzip != compressed:
        found = "is gzip-compressed" if is_gzip else "is not gzip-compressed"
        raise SequenceContentError(f"{path.name} {found}, which does not match its name.")

    # One number covers both limits, so a bomb is abandoned as soon as it has
    # produced that much, never decompressed to the end.
    ratio_limit = max(_RATIO_FLOOR_BYTES, max_compression_ratio * path.stat().st_size)
    limit = min(max_decompressed_bytes, ratio_limit)
    too_large = (
        f"{path.name} decompresses to more than {max_decompressed_bytes} bytes, the upload limit."
        if limit == max_decompressed_bytes
        else f"{path.name} expands more than {max_compression_ratio} times when decompressed."
    )

    try:
        with gzip.open(path, "rb") if compressed else path.open("rb") as stream:
            out_of_time = f"{path.name} could not be checked within the time limit for an upload."
            chunks = _chunks(stream, limit, too_large, deadline, out_of_time)
            if file_type == "FASTQ":
                return _read_fastq(path.name, chunks, max_reads)
            deque(chunks, maxlen=0)
            return None
    except (EOFError, gzip.BadGzipFile, zlib.error) as exc:
        raise SequenceContentError(f"{path.name} is a truncated or corrupt gzip file.") from exc


def _chunks(
    stream: gzip.GzipFile | IO[bytes], limit: int, too_large: str, deadline: float, late: str
) -> Iterator[bytes]:
    total = 0
    while chunk := stream.read(_CHUNK_BYTES):
        total += len(chunk)
        if total > limit:
            raise SequenceTooLargeError(too_large)
        if monotonic() > deadline:
            raise SequenceTooLargeError(late)
        yield chunk


def _read_fastq(name: str, chunks: Iterable[bytes], max_reads: int) -> FastqStats:
    too_many = f"{name} has more than {max_reads} reads, the upload limit."
    count = longest = 0
    # Chunks not yet checked, joined only once they can hold a whole record, so
    # a record spread over many chunks is not rescanned for each one.
    parts: list[bytes] = []
    newlines = size = 0
    for chunk in chunks:
        parts.append(chunk)
        newlines += chunk.count(b"\n")
        size += len(chunk)
        if newlines >= 4:
            lines = b"".join(parts).replace(b"\r\n", b"\n").split(b"\n")
            end = (len(lines) - 1) // 4 * 4  # the last element is not a whole line yet
            count += _check_records(name, lines[:end], count)
            longest = max(longest, max(map(len, lines[1:end:4]), default=0))
            if count > max_reads:
                raise SequenceTooLargeError(too_many)
            rest = b"\n".join(lines[end:])
            parts, newlines, size = [rest], len(lines) - 1 - end, len(rest)
        if size > _MAX_RECORD_BYTES:
            raise SequenceContentError(
                f"{name} record {count + 1} is longer than {_MAX_RECORD_BYTES} bytes."
            )

    lines = b"".join(parts).replace(b"\r\n", b"\n").split(b"\n")
    while len(lines) % 4 and not lines[-1]:  # final newline and trailing blank lines
        lines.pop()
    if len(lines) % 4:
        raise SequenceContentError(f"{name} ends partway through record {count + 1}.")
    count += _check_records(name, lines, count)
    if count > max_reads:
        raise SequenceTooLargeError(too_many)
    return FastqStats(count, max(longest, max(map(len, lines[1::4]), default=0)))


def _check_records(name: str, lines: list[bytes], seen: int) -> int:
    """Check whole four-line records; return how many there were."""
    number = seen
    for header, sequence, separator, quality in zip(*[iter(lines)] * 4, strict=True):
        number += 1
        if not header.startswith(b"@"):
            fault = "header line does not start with '@'"
        elif sequence.translate(None, _BASES):
            fault = "sequence has a character that is not a nucleotide code"
        elif not separator.startswith(b"+"):
            fault = "third line does not start with '+'"
        elif len(quality) != len(sequence):
            fault = f"quality has {len(quality)} characters but the sequence has {len(sequence)}"
        elif quality.translate(None, _PHRED):
            fault = "quality has a character outside the Phred range"
        else:
            continue
        raise SequenceContentError(f"{name} record {number}: {fault}.")
    return number - seen
