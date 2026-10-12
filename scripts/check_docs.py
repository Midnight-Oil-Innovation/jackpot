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

Header conventions recognized (put one near the top of the file):

  Markdown:  > **Status:** Canonical — ...        (Canonical | Reference | History | Superseded)
  YAML/txt:  # status: reference

Suppress a single line that legitimately trips a check by ending it with `drift-ok`
(in a comment or inline), e.g.  `... migrated from schema v4.4 to v5.0  <!-- drift-ok -->`.

Usage:
  python scripts/check_docs.py [--docs-dir docs] [--status-file docs/STATUS.md]

Exit code 0 when clean, 1 when any violation is found. Stdlib only.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

# ----------------------------------------------------------------------------- config

STATUS_CLASSES = {"canonical", "reference", "history", "superseded"}
ARCHIVED_ALLOWED = {"superseded", "history"}
EXEMPT_SUBDIR = "archived"  # relative to docs-dir; also drift-exempt
HEADER_SCAN_LINES = 15
SUPPRESS_MARKER = "drift-ok"

# Header parsers: markdown blockquote form and comment form.
HEADER_PATTERNS = (
    re.compile(r"^\s*>\s*\*\*status:\*\*\s*([A-Za-z]+)", re.IGNORECASE),
    re.compile(r"^\s*(?:#|<!--)\s*status:\s*([A-Za-z]+)", re.IGNORECASE),
)

# Tracked facts. mode="forbid": any match in a non-exempt doc is a violation
# (these must never be hardcoded; reference STATUS instead). mode="pin": a match
# is a violation only if it disagrees with the canonical value in STATUS.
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
        "regex": re.compile(r"\b[Ss]chema\s+v(\d+\.\d+)\b"),
        "example": "schema v5.0",
        "mode": "pin",
        "status_key": "schema_version",  # STATUS value like "v5.0"
        "normalize_doc": lambda m: m.group(1),
        "normalize_status": lambda v: v.strip().lstrip("vV"),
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
    __slots__ = ("path", "line", "message")

    def __init__(self, path: str, line: int | None, message: str) -> None:
        self.path = path
        self.line = line
        self.message = message

    def __str__(self) -> str:
        loc = f"{self.path}:{self.line}" if self.line else self.path
        return f"  {loc}: {self.message}"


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
        if SUPPRESS_MARKER in line:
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

    return violations


def main() -> int:
    ap = argparse.ArgumentParser(description="JACKPOT documentation drift guard")
    ap.add_argument("--docs-dir", default="docs", type=Path)
    ap.add_argument("--status-file", default=Path("docs/STATUS.md"), type=Path)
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

    violations = run(args.docs_dir, args.status_file, args.paths or None)

    if violations:
        print(f"Documentation guard: {len(violations)} violation(s)\n")
        for v in violations:
            print(v)
        print("\nFix the headers, reference the STATUS block for tracked numbers, or")
        print(f"suppress a legitimate line with a trailing `{SUPPRESS_MARKER}` marker.")
        return 1

    print("Documentation guard: clean.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
