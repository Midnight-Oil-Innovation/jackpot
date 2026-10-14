#!/usr/bin/env python3
"""Documentation drift guard for JACKPOT.

Enforces, over the docs tree:

  1. Header presence   Every tracked .md declares a Status class in its first lines.
  2. History exemption History-class docs and anything under docs/archived/ are
                       exempt from the drift and denylist checks.
  3. Numeric drift     Tracked facts either must not be hardcoded (mode="forbid")
                       or must match the canonical STATUS value (mode="pin").
  4. Archived hygiene  Files under archived/ must be Superseded or History, never
                       Canonical or Reference.
  5. Denylist tripwire Seeded superseded phrases (scenario 7-vs-4, NSA-as-substrate)
                       fail the build wherever they appear in a non-exempt doc.
  6. Per-reference     ``per `x.md` `` must resolve to an existing Canonical doc.
  6b. Path reference   Any backticked `docs/...` path must resolve to a file or
                       directory. Existence only -- the Canonical-status demand
                       stays scoped to the `per` form, because citing a
                       Superseded doc as history is legitimate and citing one
                       as authority is not.
  7. B-ID propagation  A backlog id a doc emits must be registered in
                       active_backlog.yaml (FAIL), or at least in todo.md (WARN).
  8. Verification age  Canonical docs declare `last_verified`; missing or stale
                       (> VERIFY_WARN_DAYS) warns, as does a moved `covers:` path.

Header conventions recognized (put one near the top of the file):

  Markdown:  > **Status:** Canonical — ...        (Canonical | Reference | History | Superseded)
  YAML/txt:  # status: reference

Suppress a single line that legitimately trips a check by ending it with `drift-ok`
(in a comment or inline), e.g.  `... migrated from schema v4.4 to v5.0  <!-- drift-ok -->`.

Usage:
  python scripts/check_docs.py [--docs-dir docs] [--status-file docs/STATUS.md]

Exit code 0 when no FAIL remains — WARNs and keys listed in
docs/lint_baseline.txt do not fail the build — and 1 otherwise. Stdlib only.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from datetime import UTC, date, datetime
from pathlib import Path
from typing import NamedTuple

# ----------------------------------------------------------------------------- config

STATUS_CLASSES = {"canonical", "reference", "history", "superseded"}
ARCHIVED_ALLOWED = {"superseded", "history"}
EXEMPT_SUBDIR = "archived"  # relative to docs-dir; also drift-exempt
HEADER_SCAN_LINES = 15
SUPPRESS_MARKER = "drift-ok"
# `drift-ok` plus everything after it up to the end of its HTML comment (or the
# end of the line, for the bare inline form). Non-greedy so two markers on one
# line stay two markers.
MARKER = re.compile(rf"{SUPPRESS_MARKER}(.*?)(?:-->|$)")
# A path a marker scopes itself to. Same charclass as PATH_REF, minus its
# docs/ anchor: a marker may waive a bare-name rule-6 citation too.
MARKER_SCOPE_REF = re.compile(r"`([\w./-]+)`")

# Above this many rule-7 propagation WARNs, print a count instead of the list.
# Tuned to "a staged-file pre-commit run shows them, a full scan does not".
COLLAPSE_ABOVE = 10
VERIFY_WARN_DAYS = 30
BASELINE_FILE = Path("docs/lint_baseline.txt")

# Registries a B-ID may live in. active_backlog.yaml is canonical for actionable
# work; todo.md is the historical ledger (reframed 2026-08-28), so an ID only
# there is propagated but not scheduled -- WARN, not FAIL.
BACKLOG_FILE = Path("active_backlog.yaml")
EXTERNAL_REFS_FILE = Path("docs/external_refs.yaml")
LEDGER_FILE = Path("todo.md")

# ``per `docs/x.md` `` -- the convention actually used in this repo. Bare-name
# targets (``per `architecture.md` ``) are resolved against repo root, docs/, and
# the citing doc's own directory before being called missing.
#
# Case-insensitive and whitespace-spanning on purpose, matched against the whole
# file rather than line by line: the repo contains 7 sentence-initial ``Per
# `x.md` `` citations and 2 where the backtick fell to the next line after a
# wrap. A case-sensitive line-scoped pattern skipped all 9, and skipping is
# indistinguishable from a clean pass (Critical Rule 74).
PER_REF = re.compile(r"\bper\s+`([^`]+\.md)`", re.IGNORECASE)

# Rule 6b: a backticked repo-root-relative `docs/...` path, of any extension, and
# directories too (`docs/adr/`). Deliberately narrow about what counts as a path:
# the whole backtick span must be one path-shaped token, so
#   `git show 2ae9bcf:docs/review_log.md`   (a revision spec, not a path)
#   `^(docs/.*|[^/]+)\.md$`                 (a regex in a config snippet)
#   `School of Technology for Public Health copy.md`   (prose)
# are all left alone. Widening the charclass to admit spaces or glob
# metacharacters turns every quoted pattern in the repo into a FAIL.
PATH_REF = re.compile(r"`(docs/[\w./-]+)`")

# Rule 6b's planned-work exemption. An OPEN task item -- `- [ ] ...` -- that
# names a B-ID a registry carries is a plan, so a `docs/...` path inside it is
# the plan's name for an artifact nobody has written yet. Reporting that as a
# broken path says "fix the prefix" about a file that does not exist on purpose,
# and the 30 keys it produced were the bulk of B-DOCS-PATHREF-1c.
#
# The circularity is deliberate and bounded: for todo.md the ledger registry IS
# todo.md, so there the test reduces to "the item names a well-formed B-ID at
# all". That is not a hole, because the id does not escape scrutiny -- rule 7
# reports it as unscheduled until active_backlog.yaml carries it. The claim
# moves from the rule that cannot judge it (a path, which is correctly absent)
# to the rule that can (an id, which must be scheduled). A CHECKED item gets no
# exemption: finished work that still cites a missing doc is exactly the defect.
UNCHECKED_ITEM = re.compile(r"[ \t]*[-*+] \[ \]")

# Header metadata, HTML-comment form, read within HEADER_SCAN_LINES of the top:
#   <!-- last_verified: 2026-09-14 -->
#   <!-- verified_by: backfill -->          (backfill | manual)
#   <!-- verified_against: 4bb9e86 -->
#   <!-- covers: backend/backend/authz/ docs/federation.md -->
HEADER_META = re.compile(
    r"^\s*<!--\s*(last_verified|verified_by|verified_against|covers)\s*:\s*(.+?)\s*-->"
)

# B-ID shape. Raw `\bB-[A-Z0-9][A-Z0-9-]*` over the docs tree yields 112 hits, of
# which 62 are noise in three classes -- each excluded for a stated reason, so a
# future reader can tell a deliberate exclusion from a forgotten one:
BID_CANDIDATE = re.compile(r"\bB-[A-Z0-9][A-Z0-9-]*")
#   (a) Trailing/doubled hyphens: prose fragments like "B-IMMUNE-" at a line wrap,
#       or "B-FOO--BAR". Not identifiers; nothing could ever register them.
#       Exception, handled in `bids_in`: when a LOWERCASE letter follows the
#       trailing hyphen the candidate is a real ID with an English suffix glued
#       on -- "B-FOO-based", "B-PIGX-style" -- and the hyphen belongs to the
#       prose, not the ID. Discarding those silently dropped the real ID from
#       the check. A hyphen followed by anything else (newline, space, punctuation)
#       stays noise: at a wrap, "B-IMMUNE-" continues onto the next line and
#       stripping it would fabricate an ID nobody wrote.
BID_WELL_FORMED = re.compile(r"^B-[A-Z0-9]+(?:-[A-Z0-9]+)*$")
#   (b) Schema placeholders from the docs that DEFINE the B-ID convention. These
#       are meant to be unregistered -- registering them would be the bug.
BID_PLACEHOLDERS = frozenset({"B-XXX", "B-FOO-1", "B-NNN", "B-ID", "B-SEGMENT"})
#   (c) Legacy sequential IDs (B-001..B-049) from the superseded Phase 26-31
#       immune-plan numbering, named in todo.md:2500 as explicitly replaced by
#       the B-<SEGMENT> scheme. Dead by design.
BID_LEGACY_NUMERIC = re.compile(r"^B-\d+$")

# Header parsers: markdown blockquote form and comment form.
HEADER_PATTERNS = (
    re.compile(r"^\s*>\s*\*\*status:\*\*\s*([A-Za-z]+)", re.IGNORECASE),
    re.compile(r"^\s*(?:#|<!--)\s*status:\s*([A-Za-z]+)", re.IGNORECASE),
)


# Tracked facts. mode="forbid": any match in a non-exempt doc is a violation
# (these must never be hardcoded; reference STATUS instead). mode="pin": a match
# is a violation only if it disagrees with the canonical value in STATUS.
def _series(version: str) -> str:
    """`major.minor` of a version string, however many segments it carries."""
    return ".".join(version.split(".")[:2])


TRACKED_FACTS = (
    {
        "name": "test_count",
        "regex": re.compile(r"\b\d{2,}\s+tests?\s+(?:passing|passed)\b", re.IGNORECASE),
        "example": "2350 tests passing",
        "mode": "forbid",
        "message": "hardcoded test-count baseline; reference the STATUS block instead",
    },
    {
        "name": "python_version",
        "regex": re.compile(r"\bPython\s+3\.(\d+)\b"),
        "example": "Python 3.12",
        "mode": "pin",
        "status_key": "python_version",  # STATUS value like "3.12"
        "normalize_doc": lambda m: f"3.{m.group(1)}",
        "normalize_status": lambda v: v.strip(),
        "message": "Python version disagrees with STATUS",
    },
    {
        "name": "schema_version",
        "regex": re.compile(r"\b[Ss]chema\s+v(\d+\.\d+(?:\.\d+)?)\b"),
        "example": "schema v5.0",
        "mode": "pin",
        # STATUS value like "v5.0.0", derived from the schema's own `version:`
        # key. Compared at major.minor: prose names the series ("schema v5.0"
        # in 39 documents) while the key carries a patch segment, so a
        # three-segment comparison fails every one of them on a patch bump
        # with nothing actually wrong. A different minor still fires.
        "status_key": "schema_version",
        "normalize_doc": lambda m: _series(m.group(1)),
        "normalize_status": lambda v: _series(v.strip().lstrip("vV")),
        "message": "schema version disagrees with STATUS",
    },
    # Enable if you want coverage pinned too. Left off by default because the CI
    # floor (a constant) and current coverage (a variable) are easily confused.
    # {"name": "coverage", "regex": re.compile(r"\b\d{1,3}(?:\.\d+)?%\s+coverage\b"),
    #  "mode": "forbid", "message": "hardcoded coverage; reference STATUS"},
)

# Superseded-claim tripwire. Extend as new supersessions land.
#: Every entry carries an ``example`` its regex MUST match.
#:
#: A denylist regex that stops matching is silent by construction — success
#: and "this pattern is broken" look identical, because a clean repo produces
#: no hits either way. The example is the canary: it is the only thing that
#: fails when a pattern is typo'd or a rewrite narrows it to nothing.
#: Asserted in tests/test_check_docs.py.
DENYLIST = (
    {
        "regex": re.compile(r"\b(?:seven|7)\s+(?:install\s+)?scenarios\b", re.IGNORECASE),
        "example": "JACKPOT ships seven install scenarios",
        "message": (
            "superseded: the scenario taxonomy is four (A/B/C/D); runtime configs are not scenarios"
        ),
    },
    {
        # The actionable form of the retired taxonomy: a command a reader
        # can paste. `get_scenario()` answers it with a hint naming what
        # the letter became, so a stale doc produces a confused operator
        # rather than a traceback — which is exactly why no test catches
        # it. Historical prose naming E/F/T is fine and deliberately not
        # matched; only the flag is.
        #
        # IGNORECASE because `get_scenario()` normalises with `.strip()
        # .upper()`, so `--scenario f` is a working stale command and a
        # case-sensitive guard would report clean on it (Critical Rule 74:
        # a check that cannot fire looks exactly like a pass).
        "regex": re.compile(r"--scenario[=\s]+[EFT]\b", re.IGNORECASE),
        "example": "run `jackpot init --scenario F --instance-name ci-local`",
        "message": (
            "superseded scenario letter: E, F and T were retired by "
            "B-SCENARIO-TAXONOMY-SPLIT — F became D, E and T became runtime policy (ADR-0017)"
        ),
    },
    {
        # Profile names the compose file no longer defines. Setting one
        # starts nothing: `docker compose up` with an unknown profile is
        # silent, so this fails as an empty stack rather than an error.
        "regex": re.compile(r"COMPOSE_PROFILES\s*=\s*[\"\']?(?:single-org|multi-tenant|tribal)\b"),
        "example": "COMPOSE_PROFILES=single-org docker compose up -d",
        "message": (
            "retired compose profile: docker-compose.yml defines `laptop` and `ci` only; "
            "HPC and cloud installs set no profile at all (ADR-0017)"
        ),
    },
    {
        "regex": re.compile(r"NSA\s+as\s+the\s+shared\s+bio", re.IGNORECASE),
        "example": "we position NSA as the shared bio substrate",
        "message": (
            "superseded: NSA is cyber-only; removed from the bio detection path per the redesign"
        ),
    },
    {
        "regex": re.compile(
            r"foundation[- ]model\s+embeddings\s+(?:are\s+)?rejected", re.IGNORECASE
        ),
        "example": "foundation-model embeddings are rejected for AD",
        "message": "superseded: FM-embedding AD is the engine per the redesign",
    },
    {
        "regex": re.compile(
            r"\b(?:six|6)\s+(?:low-friction\s+)?ingest\s+(?:paths|methods)\b", re.IGNORECASE
        ),
        "example": "six low-friction ingest paths",
        "message": (
            "superseded: there are four ingest endpoints (upload/csv/register/globus); "
            "SRA is register with an sra:// URI, and presign/confirm/sra endpoints never existed"
        ),
    },
)

# ----------------------------------------------------------------------------- helpers


class Violation:
    __slots__ = ("path", "line", "message", "severity", "key")

    def __init__(
        self,
        path: str,
        line: int | None,
        message: str,
        severity: str = "FAIL",
        key: str | None = None,
    ) -> None:
        self.path = path
        self.line = line
        self.message = message
        self.severity = severity
        # Baseline key: deliberately excludes the line number, so moving a known
        # violation around a file doesn't re-break the build.
        self.key = key

    def __str__(self) -> str:
        loc = f"{self.path}:{self.line}" if self.line else self.path
        return f"  [{self.severity}] {loc}: {self.message}"


def load_baseline(baseline_file: Path) -> set[str]:
    """Known-failing keys that do not fail the build. Blank/`#` lines ignored."""
    if not baseline_file.exists():
        return set()
    return {
        line
        for raw in baseline_file.read_text(encoding="utf-8").splitlines()
        if (line := raw.strip()) and not line.startswith("#")
    }


def parse_header_meta(path: Path) -> dict[str, str]:
    meta: dict[str, str] = {}
    with path.open(encoding="utf-8", errors="replace") as fh:
        for _ in range(HEADER_SCAN_LINES):
            line = fh.readline()
            if not line:
                break
            if m := HEADER_META.match(line):
                meta[m.group(1)] = m.group(2)
    return meta


def is_real_bid(ident: str) -> bool:
    return (
        bool(BID_WELL_FORMED.match(ident))
        and ident not in BID_PLACEHOLDERS
        and not BID_LEGACY_NUMERIC.match(ident)
    )


def bids_in(text: str) -> list[tuple[int, str]]:
    """Real B-IDs in `text`, as (match start offset, id).

    Applies exclusion class (a)'s lowercase-suffix exception: see BID_CANDIDATE.
    """
    out: list[tuple[int, str]] = []
    for m in BID_CANDIDATE.finditer(text):
        ident = m.group(0)
        if ident.endswith("-"):
            nxt = text[m.end() : m.end() + 1]
            if not nxt.islower() or not nxt.isalpha():
                continue
            ident = ident.rstrip("-")
        if is_real_bid(ident):
            out.append((m.start(), ident))
    return out


class ExternalRef(NamedTuple):
    name: str
    retired_paths: frozenset[str]


def external_refs(path: Path = EXTERNAL_REFS_FILE) -> list[ExternalRef]:
    """The out-of-repo references, read by regex rather than parsed as YAML.

    Same reason `registry_ids` does: this script is stdlib-only, and the shape
    it needs is two fields per entry. A malformed file yields fewer entries,
    which makes the rules STRICTER (an unregistered name stays a violation) --
    the safe direction for a parser this crude to fail in.
    """
    if not path.exists():
        return []
    refs: list[ExternalRef] = []
    name: str | None = None
    retired: list[str] = []
    in_retired = False
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        # A `#` line can match none of the patterns below -- they all anchor on
        # `\s*` then a literal -- so skipping it is only about the dedent branch
        # at the bottom: a comment must not end a retired_paths list.
        if raw.lstrip().startswith("#"):
            continue
        line = raw.rstrip()
        if m := re.match(r"\s*-\s+name:\s*(\S+)\s*$", line):
            if name:
                refs.append(ExternalRef(name, frozenset(retired)))
            name, retired, in_retired = m.group(1), [], False
        elif re.match(r"\s*retired_paths:\s*$", line):
            in_retired = True
        elif in_retired and name and (m := re.match(r"\s*-\s+(\S+)\s*$", line)):
            retired.append(m.group(1))
        elif line.strip() and not line.startswith((" ", "\t")):
            in_retired = False
    if name:
        refs.append(ExternalRef(name, frozenset(retired)))
    return refs


def registry_ids(path: Path) -> set[str]:
    """Every well-formed B-ID mentioned anywhere in a registry file.

    Deliberately not a YAML/markdown parse: an ID cited in an entry's prose
    (a dependency note, a supersession) counts as propagated, and a structural
    parse would call those unregistered.
    """
    if not path.exists():
        # Loud, because the silent form is dangerous in both directions: an
        # empty backlog set flips every emitted ID to FAIL, and an empty ledger
        # set turns WARNs into FAILs, with nothing in the output naming the cause.
        print(f"check_docs: registry {path} not found -- rule 7 results are unreliable.")
        return set()
    return {i for _, i in bids_in(path.read_text(encoding="utf-8", errors="replace"))}


def unscheduled_bids() -> set[str]:
    """THE definition of "unscheduled": in the ledger, not in the backlog.

    One function because there were two numbers. This guard printed the ids its
    scan found cited, STATUS.md printed the whole-ledger difference, and the two
    generated artifacts named the same thing with different figures and nothing
    saying which was the definition -- so a reader reconciled them by guessing.
    The whole-ledger set is the headline in both outputs now; anything narrower
    (what the scanned docs happen to cite) is a labeled sub-count beneath it.
    """
    return registry_ids(LEDGER_FILE) - registry_ids(BACKLOG_FILE)


def unscheduled_headline() -> str:
    """The one line both generated outputs print, verbatim.

    Verbatim matters: tests/test_check_docs.py compares the two outputs by
    string, which is the only way the numbers cannot drift apart again.
    """
    return (
        f"unscheduled backlog ids: {len(unscheduled_bids())} "
        f"(in {LEDGER_FILE}, not in {BACKLOG_FILE})"
    )


def _line_of(text: str, offset: int) -> int:
    return text.count("\n", 0, offset) + 1


def _marker_scopes(line: str) -> list[frozenset[str]]:
    """The scope of every `drift-ok` marker on one line.

    A marker that backticks one or more paths is SCOPED to exactly those, so
    `<!-- drift-ok: `docs/a.md` reason -->` waives the citation of docs/a.md and
    leaves every other path on the same line checked. An empty set means the
    marker named nothing and waives the whole line, which is what every marker
    in the repo meant before scoping existed.

    Backticks are what makes a path a path here, not shape: the reason text of
    several existing markers mentions a filename in prose ("absorbed into
    immune_platform.md"), and treating those as scopes would silently narrow a
    marker that was meant to waive the line -- a suppression that stops
    suppressing looks exactly like a doc that got fixed (Critical Rule 74).
    """
    return [frozenset(MARKER_SCOPE_REF.findall(tail)) for tail in MARKER.findall(line)]


def _line_suppressed(line: str) -> bool:
    """True when an UNSCOPED `drift-ok` waives this whole line.

    The rules with no path to name -- numeric drift, the denylist, B-ID
    propagation -- ask this. A scoped marker deliberately does not answer for
    them: it says something about one citation, not about the sentence holding
    it.
    """
    return any(not scope for scope in _marker_scopes(line))


def _suppressed(text: str, start: int, end: int, target: str | None = None) -> bool:
    """True when a `drift-ok` on any line the match spans waives `target`.

    Line-spanning because PER_REF now matches across a wrap, so the marker may
    sit on either half of a split citation.
    """
    lines = text.splitlines()
    for n in range(_line_of(text, start), _line_of(text, end) + 1):
        if not 0 < n <= len(lines):
            continue
        for scope in _marker_scopes(lines[n - 1]):
            if not scope or (target is not None and target in scope):
                return True
    return False


def check_per_refs(path: Path, docs_dir: Path) -> list[Violation]:
    """Rule 6: ``per `x.md` `` must resolve to an existing Canonical doc."""
    out: list[Violation] = []
    text = path.read_text(encoding="utf-8", errors="replace")
    for m in PER_REF.finditer(text):
        target = m.group(1)
        if not _suppressed(text, m.start(), m.end(), target):
            i = _line_of(text, m.start())
            candidates = (
                docs_dir.parent / target,  # repo-root-relative, the common `docs/x.md`
                docs_dir / target,  # bare `x.md` from a sibling doc
                path.parent / target,  # relative to the citing doc's own dir
            )
            hit = next((c for c in candidates if c.is_file()), None)
            key = f"perref:{path.as_posix()} -> {target}"
            if hit is None:
                out.append(
                    Violation(str(path), i, f"`per {target}` does not resolve to a file", key=key)
                )
                continue
            cls = parse_header_class(hit)
            if cls != "canonical":
                out.append(
                    Violation(
                        str(path),
                        i,
                        f"`per {target}` points at {hit.as_posix()}, which is "
                        f"{cls.title() if cls else 'unclassified'}, not Canonical",
                        key=key,
                    )
                )
    return out


def planned_spans(text: str, registered: set[str] | frozenset[str]) -> list[tuple[int, int]]:
    """Spans of open task items that name a B-ID in `registered`. See UNCHECKED_ITEM.

    An item runs from its bullet to the next non-blank line indented no further
    than the bullet, so wrapped prose and nested bullets stay inside it. Nested
    open items also get a span of their own; overlap is harmless, every caller
    only asks whether an offset falls in any of them.
    """
    spans: list[tuple[int, int]] = []
    start: int | None = None
    indent = 0
    offset = 0

    def close(end: int) -> None:
        if start is not None and any(i in registered for _, i in bids_in(text[start:end])):
            spans.append((start, end))

    for line in text.splitlines(keepends=True):
        here = len(line) - len(line.lstrip())
        if start is not None and line.strip() and here <= indent:
            close(offset)
            start = None
        if UNCHECKED_ITEM.match(line):
            start, indent = offset, here
        offset += len(line)
    close(len(text))
    return spans


def check_path_refs(
    path: Path,
    docs_dir: Path,
    registered: set[str] | frozenset[str] = frozenset(),
    retired: set[str] | frozenset[str] = frozenset(),
) -> list[Violation]:
    """Rule 6b: a backticked `docs/...` path must point at something that exists.

    A path rule 6 is already reporting as unresolvable is skipped, so a broken
    ``per `docs/x.md` `` gets one key rather than two for one defect. See the
    comment at the skip for why that is narrower than "inside a rule 6 span".

    `registered` defaults to empty, which exempts nothing: a caller that forgets
    to pass the registries gets the stricter rule, not a silently dead one.
    `retired` likewise -- a retired path left to this rule is still a FAIL, just
    with a worse message than rule 9 would have given it.
    """
    out: list[Violation] = []
    text = path.read_text(encoding="utf-8", errors="replace")
    owned_by_rule_6 = [(*m.span(), m.group(1)) for m in PER_REF.finditer(text)]
    planned = planned_spans(text, registered)
    for m in PATH_REF.finditer(text):
        target = m.group(1)
        # Rule 9 owns this path and says something more specific about it.
        if target in retired:
            continue
        if _suppressed(text, m.start(), m.end(), target):
            continue
        hit = docs_dir.parent / target
        if hit.is_file() or hit.is_dir():
            continue
        if any(a <= m.start() and m.end() <= b for a, b in planned):
            continue
        # Rule 6 resolves a citation against three directories, this rule
        # against one. Yield to it only when it is about to report the SAME
        # path as unresolvable -- that is one defect, and two keys for it would
        # mean two baseline entries. When rule 6 accepted the path by finding
        # it somewhere else (a nested docs/ beside the citing doc), the
        # repo-root-relative path is still broken and this rule says so.
        inside_rule_6 = any(
            a <= m.start() and m.end() <= b and cited == target for a, b, cited in owned_by_rule_6
        )
        if inside_rule_6 and not any(
            c.is_file() for c in (docs_dir / target, path.parent / target)
        ):
            continue
        out.append(
            Violation(
                str(path),
                _line_of(text, m.start()),
                f"`{target}` does not resolve to a file or directory",
                key=f"pathref:{path.as_posix()} -> {target}",
            )
        )
    return out


def check_external_refs(path: Path, refs: list[ExternalRef]) -> list[Violation]:
    """Rule 9: a registered out-of-repo reference is cited by name, never by path.

    Rule 6b already fails a path that resolves to nothing, and a waiver silences
    it -- which is how a dead path survives: each citation gets its own waiver
    saying "yes, gone", and nothing then objects when a new citation of the same
    dead path is written next to one of them.

    So a reference that is deliberately not in the repo gets a name in
    `docs/external_refs.yaml` and this rule refuses its old paths outright. No
    waiver applies, because there is nothing to waive: the reference is still
    citable, just by its name.
    """
    retired = {rp: r.name for r in refs for rp in r.retired_paths}
    if not retired:
        return []
    out: list[Violation] = []
    text = path.read_text(encoding="utf-8", errors="replace")
    for m in PATH_REF.finditer(text):
        target = m.group(1)
        if (name := retired.get(target)) is not None:
            out.append(
                Violation(
                    str(path),
                    _line_of(text, m.start()),
                    f"`{target}` is a retired path for the out-of-repo reference "
                    f"`{name}` -- cite it by name, see {EXTERNAL_REFS_FILE}",
                    key=f"extref:{path.as_posix()} -> {target}",
                )
            )
    return out


def check_bid_propagation(path: Path, backlog: set[str], ledger: set[str]) -> list[Violation]:
    """Rule 7: a B-ID a doc emits has to be registered somewhere."""
    out: list[Violation] = []
    seen: set[str] = set()
    text = path.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()
    for offset, ident in bids_in(text):
        i = _line_of(text, offset)
        if ident in seen or (0 < i <= len(lines) and _line_suppressed(lines[i - 1])):
            continue
        seen.add(ident)
        if ident in backlog:
            continue
        # Keyed by path AND id: a bare-id key would waive the ID in every doc,
        # including one added after the baseline was taken, which breaks the
        # only-shrinks guarantee the ratchet rests on.
        key = f"bid:{path.as_posix()} -> {ident}"
        if ident in ledger:
            out.append(
                Violation(
                    str(path),
                    i,
                    f"{ident} is in {LEDGER_FILE} but not {BACKLOG_FILE} "
                    "(propagated, not scheduled)",
                    severity="WARN",
                    key=key,
                )
            )
        else:
            out.append(
                Violation(
                    str(path),
                    i,
                    f"{ident} is emitted here but absent from both "
                    f"{BACKLOG_FILE} and {LEDGER_FILE}",
                    key=key,
                )
            )
    return out


def _changed_since(ref: str) -> set[str] | None:
    try:
        proc = subprocess.run(
            ["git", "diff", "--name-only", f"{ref}..HEAD"],
            capture_output=True,
            text=True,
            check=True,
        )
    except (OSError, subprocess.CalledProcessError):
        return None
    return {ln for ln in proc.stdout.splitlines() if ln}


def _verify_warn(path: Path, kind: str, msg: str) -> Violation:
    """One key per condition, not one per rule.

    Rule 8 has seven ways to fire and they are not interchangeable: an unset
    header, a typo'd date, a future date, plain age, and three `covers:`
    failures. Keyed by rule alone, baselining any one of them would waive the
    other six for that document -- including the two that exist because the
    rule can otherwise go silent (Critical Rule 74).
    """
    return Violation(str(path), None, msg, severity="WARN", key=f"{kind}:{path.as_posix()}")


def check_verification(path: Path, meta: dict[str, str], today: date) -> list[Violation]:
    """Rule 8: Canonical docs declare when they were last checked against the code."""
    out: list[Violation] = []
    raw = meta.get("last_verified")
    if not raw:
        return [
            _verify_warn(
                path,
                "verify-unset",
                "Canonical doc has no `<!-- last_verified: YYYY-MM-DD -->` header",
            )
        ]
    try:
        when = date.fromisoformat(raw)
    except ValueError:
        return [_verify_warn(path, "verify-baddate", f"last_verified is not an ISO date: {raw!r}")]
    age = (today - when).days
    if age < 0:
        # A future date reads as "freshly verified" and silences the age rule
        # forever. Only a typo or a clock problem produces one.
        out.append(_verify_warn(path, "verify-future", f"last_verified {raw} is in the future"))
    elif age > VERIFY_WARN_DAYS:
        out.append(
            _verify_warn(
                path,
                "verify-age",
                f"last_verified {raw} is {age} days old "
                f"(> {VERIFY_WARN_DAYS}; verified_by={meta.get('verified_by', 'unset')})",
            )
        )
    covers = tuple(p.rstrip("/") for p in meta.get("covers", "").split())
    ref = meta.get("verified_against")
    if not covers:
        # `covers:` is optional, and that is the weakness: `last_verified` is a
        # date a human typed, so nothing in rule 8 can contradict it. A doc
        # declaring covers paths gets one thing that can -- a diff since
        # verified_against. A doc declaring none gets the age rule alone, which
        # a refreshed date silences forever. WARN, not FAIL: naming the paths a
        # doc governs is a judgement about the doc, and the guard has no
        # business asserting a wrong one on 40 files at once.
        return out + [
            _verify_warn(
                path,
                "covers-missing",
                "no `<!-- covers: ... -->` paths declared, so only the age rule "
                "can fire on this doc",
            )
        ]
    if not ref:
        return out + [
            _verify_warn(
                path,
                "covers-noref",
                "declares `covers:` but no `verified_against:` -- nothing to diff against",
            )
        ]
    changed = _changed_since(ref)
    if changed is None:
        # The silent form of this rule is the dangerous one: a typo'd or
        # abbreviated-beyond-uniqueness SHA, or a shallow CI clone, makes git
        # fail, and treating that as "nothing changed" buys a permanently green
        # check on the one rule meant to catch an unread doc (Critical Rule 74).
        return out + [
            _verify_warn(
                path,
                "covers-unresolved",
                f"git could not resolve verified_against {ref!r}; `covers:` not checked",
            )
        ]
    if changed:
        # Exact match or a true path-segment prefix. A raw startswith would let
        # `covers: backend/authz` also claim `backend/authz_old/`.
        hits = sorted(c for c in changed if any(c == p or c.startswith(p + "/") for p in covers))
        if hits:
            out.append(
                _verify_warn(
                    path,
                    "covers-moved",
                    f"covers paths moved since {ref}: {', '.join(hits[:4])}"
                    + (f" (+{len(hits) - 4} more)" if len(hits) > 4 else ""),
                )
            )
    return out


def load_status(status_file: Path) -> dict[str, str] | None:
    if not status_file.exists():
        return None
    values: dict[str, str] = {}
    kv = re.compile(r"^([a-z_]+):\s*(.+?)\s*$")
    for raw in status_file.read_text(encoding="utf-8").splitlines():
        m = kv.match(raw.strip())
        if m:
            values[m.group(1)] = m.group(2)
    return values


def parse_header_class(path: Path) -> str | None:
    with path.open(encoding="utf-8", errors="replace") as fh:
        for _ in range(HEADER_SCAN_LINES):
            line = fh.readline()
            if not line:
                break
            for pat in HEADER_PATTERNS:
                m = pat.match(line)
                if m:
                    cls = m.group(1).lower()
                    return cls if cls in STATUS_CLASSES else None
    return None


def check_drift(path: Path, status: dict[str, str] | None) -> list[Violation]:
    out: list[Violation] = []
    for i, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
        if _line_suppressed(line):
            continue
        for fact in TRACKED_FACTS:
            m = fact["regex"].search(line)
            if not m:
                continue
            if fact["mode"] == "forbid":
                out.append(Violation(str(path), i, f'{fact["message"]} ("{m.group(0).strip()}")'))
            elif fact["mode"] == "pin":
                if status is None:
                    continue  # STATUS not present yet; skip pin checks
                canonical = status.get(fact["status_key"])
                if canonical is None:
                    continue
                doc_val = fact["normalize_doc"](m)
                status_val = fact["normalize_status"](canonical)
                if doc_val != status_val:
                    out.append(
                        Violation(
                            str(path),
                            i,
                            f'{fact["message"]}: found "{m.group(0).strip()}", '
                            f"STATUS says {canonical}",
                        )
                    )
        for entry in DENYLIST:
            m = entry["regex"].search(line)
            if m:
                out.append(Violation(str(path), i, f'{entry["message"]} ("{m.group(0).strip()}")'))
    return out


# ----------------------------------------------------------------------------- main


def in_scope(md: Path, docs_dir: Path) -> bool:
    """True for markdown the guard governs: anything under docs_dir, plus
    repo-root markdown.

    Root-level docs were out of scope until 2026-08-28, which is how spec.md
    drifted four months with three contradictory test baselines and a section
    instructing agents to violate Critical Rule 46 — and how README.md carried
    the superseded seven-scenario claim the denylist exists to catch. Markdown
    living beside source (backend/README.md and friends) stays out of scope:
    those document code, not project state, and demanding a Status header on
    every one would block commits without catching drift.
    """
    try:
        resolved = md.resolve()
        if resolved.is_relative_to(docs_dir.resolve()):
            return True
        return resolved.parent == Path.cwd().resolve()
    except (ValueError, OSError):
        return False


def tracked_markdown(docs_dir: Path) -> list[Path]:
    """Markdown files git tracks under docs_dir, plus repo-root markdown.

    A filesystem walk also picks up untracked and gitignored local artifacts —
    e.g. the 2 MB docs/docs.md bundle some clones carry — which produces phantom
    violations that differ per developer. Falls back to the walk when git isn't
    usable (no repo, git not installed), so the guard still runs in a tarball.
    """
    try:
        proc = subprocess.run(
            ["git", "ls-files", "-z", "--", str(docs_dir), ":(glob)*.md"],
            capture_output=True,
            text=True,
            check=True,
        )
    except (OSError, subprocess.CalledProcessError):
        return sorted(set(docs_dir.rglob("*.md")) | set(Path().glob("*.md")))
    return sorted(Path(p) for p in proc.stdout.split("\0") if p.endswith(".md"))


def run(docs_dir: Path, status_file: Path, paths: list[Path] | None = None) -> list[Violation]:
    status = load_status(status_file)
    violations: list[Violation] = []
    backlog = registry_ids(BACKLOG_FILE)
    refs = external_refs()
    retired = frozenset(rp for r in refs for rp in r.retired_paths)
    ledger = registry_ids(LEDGER_FILE)
    today = datetime.now(UTC).date()
    # The registries and the generated STATUS block MENTION B-IDs rather than
    # emitting them, so they are not held to rule 7 -- otherwise every id in the
    # ledger reports itself as unscheduled, and STATUS would flag the queue it
    # was generated from.
    not_emitters = {LEDGER_FILE.as_posix(), (docs_dir / "STATUS.md").as_posix()}

    if status is None:
        print(f"note: {status_file} not found; pin-mode checks (python/schema version) skipped.\n")

    # No paths => full scan (CI, Makefile). Paths given => pre-commit handed us the
    # staged files; check only those, so a pre-existing backlog can't block every commit.
    if paths is None:
        targets = tracked_markdown(docs_dir)
    else:
        targets = sorted(p for p in paths if p.suffix == ".md" and p.is_file())

    for md in targets:
        # Resolve both sides: CI passes absolute paths from `git diff` while
        # docs_dir is relative, and relative_to raises on that mismatch even
        # for files under docs/. Skip anything the guard doesn't govern
        # rather than crashing on a changed-file list.
        if md.suffix.lower() != ".md" or not md.is_file():
            continue
        if not in_scope(md, docs_dir):
            continue
        try:
            rel = md.resolve().relative_to(docs_dir.resolve())
            in_archived = bool(rel.parts) and rel.parts[0] == EXEMPT_SUBDIR
        except (ValueError, OSError):
            in_archived = False  # root-level doc; archived/ lives under docs/

        cls = parse_header_class(md)
        if cls is None:
            violations.append(
                Violation(
                    str(md),
                    None,
                    "missing Status header (Canonical | Reference | History | Superseded)",
                )
            )
            continue  # no class => cannot judge exemption; header fix comes first

        if in_archived and cls not in ARCHIVED_ALLOWED:
            violations.append(
                Violation(
                    str(md), None, f"archived file must be Superseded or History, not {cls.title()}"
                )
            )

        exempt = in_archived or cls == "history"
        if not exempt:
            violations.extend(check_drift(md, status))
            violations.extend(check_per_refs(md, docs_dir))
            violations.extend(check_path_refs(md, docs_dir, backlog | ledger, retired))
            violations.extend(check_external_refs(md, refs))
            if md.as_posix() not in not_emitters:
                violations.extend(check_bid_propagation(md, backlog, ledger))
            if cls == "canonical":
                violations.extend(check_verification(md, parse_header_meta(md), today))

    return violations


def main() -> int:
    ap = argparse.ArgumentParser(description="JACKPOT documentation drift guard")
    ap.add_argument("--docs-dir", default="docs", type=Path)
    ap.add_argument("--status-file", default=Path("docs/STATUS.md"), type=Path)
    ap.add_argument("--baseline", default=BASELINE_FILE, type=Path)
    ap.add_argument(
        "paths",
        nargs="*",
        type=Path,
        help="specific .md files to check (pre-commit passes staged files); "
        "omit to scan the whole docs dir",
    )
    args = ap.parse_args()

    if not args.docs_dir.is_dir():
        print(f"error: docs dir not found: {args.docs_dir}", file=sys.stderr)
        return 2

    # Baseline keys are repo-relative, and EVERY key class builds itself from
    # `path.as_posix()` -- so one absolute path on the command line turns every
    # baselined violation in that file into a fresh FAIL. Normalised here, where
    # all of them route through, rather than at the eight sites that mint keys.
    here = Path.cwd()
    paths = [p.relative_to(here) if p.is_relative_to(here) else p for p in args.paths]

    violations = run(args.docs_dir, args.status_file, paths or None)
    baseline = load_baseline(args.baseline)

    hard, warn, based = [], [], []
    for v in violations:
        if v.severity == "WARN":
            warn.append(v)
        elif v.key in baseline:
            v.severity = "BASE"
            based.append(v)
        else:
            hard.append(v)

    # Rule 7's WARN tier is 205 of 237 lines on a full scan -- one per (doc, id)
    # pair -- which buried the 32 verification warnings that are actionable
    # today. Collapsed to a count past COLLAPSE_ABOVE; the age-ranked list lives
    # in docs/STATUS.md, which is where a standing backlog belongs.
    #
    # Not collapsed when there are few, because pre-commit passes only the
    # staged files: on that run the ids ARE the finding, and a bare count names
    # nothing the author can act on.
    propagated = [v for v in warn if (v.key or "").startswith("bid:")]
    collapse = len(propagated) > COLLAPSE_ABOVE
    shown = [v for v in warn if not (v.key or "").startswith("bid:")] if collapse else warn
    for v in (*hard, *shown, *based):
        print(v)

    # Headline first and unconditionally -- the shared definition, the same
    # string docs/STATUS.md prints, independent of which docs this run scanned.
    # Unconditional so the count is visible even at zero: a rule that has gone
    # silent otherwise reads exactly like a clean repo (Critical Rule 74).
    #
    # The sub-count below is the narrower population and says so. It will not
    # equal the headline: rule 7 counts (doc, id) citations among the scanned
    # docs, the headline counts ids across the whole ledger including ones no
    # doc cites. Two figures are fine when one is labeled as a slice of the
    # other; what was not fine was two headlines.
    cited = {(v.key or "").rpartition(" -> ")[2] for v in propagated}
    print(f"\n{unscheduled_headline()} -- see 'Unscheduled backlog ids' in docs/STATUS.md")
    print(
        f"  of which cited by the docs scanned here: {len(propagated)} citations "
        f"of {len(cited)} ids" + ("" if collapse else " (listed above)")
    )

    print(
        f"\nDocumentation guard: {len(hard)} FAIL, {len(warn)} WARN, "
        f"{len(based)} baselined (of {len(baseline)} in {args.baseline})."
    )
    if hard:
        print("\nFix the headers, reference the STATUS block for tracked numbers, or")
        print(f"suppress a legitimate line with a trailing `{SUPPRESS_MARKER}` marker --")
        print(
            "    backtick the path to waive only that citation "
            f"(`<!-- {SUPPRESS_MARKER}: `docs/x.md` reason -->`); a marker naming no"
        )
        print("    path waives the whole line, which is what the numeric-drift and")
        print("    B-ID rules require since they have no path to name.")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
