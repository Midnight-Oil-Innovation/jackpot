"""Turn commec's result file into one ``screening_results`` row (ticket #469).

Screening informs; it never gates. Nothing here raises for a result that is
missing, unreadable or short of stages: that becomes an INCOMPLETE row saying
why, and the run still completes with all its other data.

The one rule that matters is what may be called clear. ``NO_FLAGS`` is stored
only when every contig base lies in a window for which all four commec stages
(biorisk, protein taxonomy, nucleotide taxonomy, low-concern) finished. A window
commec skipped, errored on, cut short or ran without taxonomy does not count,
and neither does a contig that has no window at all. Anything less is
``INCOMPLETE``, which is not a pass.

The window names are the pipeline's: ``<contig>_w<start>-<end>``, 1-based and
inclusive (``pipelines/nextflow/modules/split_contigs.py``).
"""

from __future__ import annotations

import json
import math
import re
from collections import Counter
from pathlib import Path

from backend.pipeline_schemas import RESULT_SCHEMAS

TOOL = "commec"

# commec's per-stage statuses (commec.config.result.ScreenStatus). A stage is done
# only if it ended in one of these; "Skip*", "Pass (Skipped Taxonomy)", "Incomplete",
# "Error" and "-" (never ran) are not.
_FINISHED = frozenset({"Pass", "Flag", "Warning", "Flag (Cleared)", "Warning (Cleared)"})
_FLAGS = frozenset({"Flag", "Warning"})
_STAGES = ("biorisk", "protein_taxonomy", "nucleotide_taxonomy", "low_concern")
_UNNAMED = "unnamed window"
_WINDOW = re.compile(r"^(?P<contig>.+)_w(?P<start>\d+)-(?P<end>\d+)$")
# ponytail: a window keeps its first 50 hits; the rest are in the raw file. Raise if that bites.
_MAX_HITS = 50


def contig_lengths(fasta: Path) -> dict[str, int]:
    """``{contig id: length}`` from a FASTA; the id is the header's first word."""
    lengths: dict[str, int] = {}
    name = None
    with fasta.open() as handle:
        for line in handle:
            if line.startswith(">"):
                name = (line[1:].split() or [""])[0]
                lengths[name] = 0
            elif name is not None:
                lengths[name] += len(line.strip())
    return lengths


def _number(value) -> float | None:
    return value if isinstance(value, int | float) and math.isfinite(value) else None


def _hits(query: dict, offset: int) -> list[dict]:
    """The window's hits, positioned on the contig rather than on the window."""
    out = []
    for hit in (query.get("hits") or [])[:_MAX_HITS]:
        region = hit.get("region") or {}
        rec = hit.get("recommendation") or {}
        out.append(
            {
                "stage": rec.get("from_step"),
                "status": rec.get("status"),
                "name": hit.get("name"),
                "description": hit.get("description"),
                "e_value": _number(region.get("e_value")),
                "start": offset + int(region.get("query_start") or 0),
                "end": offset + int(region.get("query_end") or 0),
            }
        )
    return out


def _uncovered(length: int, spans: list[tuple[int, int]]) -> int:
    """Bases of 1..length that no span covers."""
    covered, reach = 0, 0
    for start, end in sorted(spans):
        start = max(start, reach + 1)
        if end >= start:
            covered += end - start + 1
            reach = end
    return length - min(covered, length)


def summarize(result: dict, contigs: dict[str, int]) -> dict:
    """The ``screening_results`` fields for a commec result over ``contigs``."""
    queries = result.get("queries") or {}
    stages = {stage: Counter() for stage in _STAGES}
    finished: dict[str, list[tuple[int, int]]] = {}
    flags, flagged, unfinished = [], 0, Counter()

    for name, query in queries.items():
        status = query.get("status") or {}
        by_stage = {stage: status.get(stage, "-") for stage in _STAGES}
        for stage, value in by_stage.items():
            stages[stage][value] += 1
        window = _WINDOW.match(name)
        contig, start, end = (
            (window["contig"], int(window["start"]), int(window["end"])) if window else (name, 0, 0)
        )
        if all(value in _FINISHED for value in by_stage.values()) and window:
            finished.setdefault(contig, []).append((start, end))
        else:
            unfinished.update(v for v in by_stage.values() if v not in _FINISHED)
            unfinished[_UNNAMED] += 0 if window else 1
        is_flagged = any(value in _FLAGS for value in by_stage.values())
        flagged += is_flagged
        overall = status.get("screen_status", "-")
        if is_flagged or overall != "Pass":
            flags.append(
                {
                    "window": name,
                    "contig": contig,
                    "start": start,
                    "end": end,
                    "status": overall,
                    "stages": by_stage,
                    "rationale": status.get("rationale"),
                    "hits": _hits(query, max(start - 1, 0)),
                }
            )

    problems = []
    if not queries:
        problems.append("commec reported on no windows")
    if not contigs:
        problems.append("the run has no contigs to check the screen against")
    bad_windows = sum(1 for q in queries.values() if _unfinished(q))
    if bad_windows:
        which = ", ".join(f"{k} ({v})" for k, v in unfinished.items() if v and k != _UNNAMED)
        problems.append(
            f"{bad_windows} of {len(queries)} windows did not finish every stage"
            + (f": {which}" if which else "")
        )
    short = {c: _uncovered(n, finished.get(c, [])) for c, n in contigs.items()}
    short = {c: bases for c, bases in short.items() if bases}
    if short:
        problems.append(
            f"{len(short)} of {len(contigs)} contigs ({sum(short.values()):,} bp) are not covered "
            "by windows that finished every stage"
        )

    complete = not problems
    outcome = "FLAGGED" if flagged else "NO_FLAGS" if complete else "INCOMPLETE"
    revisions = (result.get("database_info") or {}).get("revisions") or {}
    return {
        "outcome": outcome,
        "complete": complete,
        "reason": "; ".join(problems) or None,
        "windows_screened": len(queries),
        "windows_flagged": flagged,
        "stages": {stage: dict(counts) for stage, counts in stages.items()},
        "flags": flags,
        "database_revisions": {k: str(v) for k, v in revisions.items()} or None,
        "tool_name": TOOL,
        "tool_version": (result.get("commec_info") or {}).get("commec_version"),
    }


def _unfinished(query: dict) -> bool:
    status = query.get("status") or {}
    return not all(status.get(stage, "-") in _FINISHED for stage in _STAGES)


def not_screened(reason: str) -> dict:
    """The row for a sample whose result is missing or unreadable."""
    return {
        "outcome": "INCOMPLETE",
        "complete": False,
        "reason": reason,
        "tool_name": TOOL,
    }


def read(result_file: Path | None, contigs_file: Path | None) -> dict:
    """The validated row fields for one sample; never raises for bad screening input."""
    if result_file is None:
        fields = not_screened("screening produced no result file, so nothing was screened")
    elif contigs_file is None:
        fields = not_screened("the run has no contigs to check the screen against")
    else:
        try:
            fields = summarize(json.loads(result_file.read_text()), contig_lengths(contigs_file))
        except (OSError, ValueError, TypeError, AttributeError, KeyError) as exc:
            fields = not_screened(f"the screening result could not be read ({type(exc).__name__})")
    return fields


def row(sample_id: str, fields: dict) -> dict:
    """``fields`` as a validated ``screening_results`` row for ``sample_id``."""
    return (
        RESULT_SCHEMAS["screening_results"]
        .model_validate({"sample_id": sample_id, **fields})
        .model_dump()
    )
