#!/usr/bin/env python3
"""Operator-identity guard for JACKPOT.

Critical Rule 55 says production code is operator-agnostic. Three scrub passes
(`bfb7827`, `9ee4c39`, `2ad3475`, `795e476`) removed one maintainer's name,
email, GitHub handle, institutions, GCP project ID and HPC cluster from source,
migrations, docs and a deployment diagram. This guard is what keeps them out.

It differs from `check_docs.py` on purpose:

  * `check_docs.py` governs **documentation drift** — markdown under `docs/`
    plus repo-root markdown, with `docs/archived/` exempt.
  * This guard governs **operator identity** over **every tracked text file** —
    source, tests, migrations, YAML, HTML, and archived docs included. Half the
    strings the scrub passes removed lived in `docs/archived/`, which is exactly
    the tree `check_docs.py` is built to skip.

Scope: tracked files only (git), text only, with a small allowlist of paths
whose whole purpose is to carry a real name (LICENSE, NOTICE, COPYRIGHT, the
COI disclosure, and the two denylists — this file and its canary test).

Per-line escapes:

  * a `Copyright (c) ... <name>` line is legal attribution, not an operator
    value, and is skipped wherever it appears;
  * any line ending with `operator-ok` is skipped, mirroring `drift-ok` in
    `check_docs.py`. Use it for prose that must name a third party.

Usage:
  python scripts/check_operator_strings.py [FILE ...]

With no arguments it scans every tracked file. Pre-commit passes the staged
set; CI passes nothing and scans everything.

Exit code 0 when clean, 1 when any violation is found. Stdlib only.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

SUPPRESS_MARKER = "operator-ok"

#: Lines that are legal attribution rather than an operator-specific value.
COPYRIGHT_LINE = re.compile(r"copyright\s*\(c\)", re.IGNORECASE)

#: Paths whose entire purpose is to carry a real identity, plus the two
#: denylists (a denylist cannot avoid containing its own entries).
#:
#: This is the one hole in the guard: a scrubbed name can legitimately
#: reappear in these six files. They are short, audited, and the alternative
#: — obfuscating the literals so the guard does not match itself — trades a
#: reviewable hole for an unreadable one.
ALLOWLIST = frozenset(
    {
        "LICENSE",
        "NOTICE",
        "COPYRIGHT",
        "governance/coi-disclosures.md",
        "cli/tests/test_init_e2e.py",
        "scripts/check_operator_strings.py",
        "tests/test_operator_strings.py",
        ".secrets.baseline",
    }
)

#: Extensions that are text but never prose we can usefully scan, or binary.
SKIP_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".gif", ".svg", ".ico", ".pdf", ".lock"})

#: Every entry carries an ``example`` its regex MUST match.
#:
#: A denylist regex that stops matching is silent by construction: a clean
#: repo and a broken pattern produce the same empty output. The example is the
#: canary, asserted through this module's real entry point in
#: `tests/test_operator_strings.py` (Critical Rule 74).
#:
#: Denylists are exempt from anti-rot: every entry is reachable by
#: construction, and deleting one disarms the check it stands for. Add
#: entries; do not prune them.
DENYLIST = (
    {
        "name": "maintainer_name",
        "regex": re.compile(r"\bGlen(?:\s+Otero)?\b|\bOtero\b"),
        "example": "Owner: Glen Otero",
        "message": "personnel name; use a role (`the maintainer`, `a Lab Director`) instead",
    },
    {
        "name": "maintainer_handle",
        "regex": re.compile(r"\bgotero\w*\b", re.IGNORECASE),
        "example": "gh repo create gotero/jackpot-nf",
        "message": (
            "personal GitHub handle / GCP project ID; use `<your-org>` or a "
            "placeholder (Critical Rule 55)"
        ),
    },
    {
        "name": "maintainer_domain",
        "regex": re.compile(r"\blinuxprophet\b|\bLinux\s+Prophet\b", re.IGNORECASE),
        "example": "domain whitelist: linuxprophet.org",
        "message": "operator org name / email domain; these come from env, DB, or operator config",
    },
    {
        "name": "institution",
        "regex": re.compile(
            r"\bASU\b|\bArizona\s+State\b|\basu\.edu\b|\basu-sol\b"
            r"|\bADHS\b|\bTGen\b|\bNAU\b|\bDecision\s+Theater\b"
        ),
        "example": "institutions (ASU, ADHS, CDC)",
        "message": "institutional affiliation; JACKPOT is operator-agnostic (Critical Rule 55)",
    },
    {
        "name": "named_cluster",
        "regex": re.compile(r"\bSol\s+(?:HPC|cluster|supercomputer)\b|\bSol\s+federation\b"),
        "example": "Sol HPC batchspawner",
        "message": (
            "named institutional HPC cluster; say `the institutional HPC cluster` "
            "or name it in operator config"
        ),
    },
    {
        "name": "operator_path",
        "regex": re.compile(r"/scratch/otero\b|~/ASU/"),
        "example": "/scratch/otero/sequences/",
        "message": "operator-specific filesystem path; use a placeholder or an env var",
    },
    {
        "name": "state_agency",
        "regex": re.compile(r"\bArizona\s+DHS\b|\bArizona\s+Department\s+of\s+Health\b"),
        "example": "Human-readable name (e.g. 'Arizona DHS')",
        "message": (
            "named public health agency; use a neutral placeholder "
            "(`Example Public Health Agency`) or a generic STLT descriptor"
        ),
    },
    {
        "name": "commercial_lab",
        "regex": re.compile(
            r"\bSonora\s+Quest\b|\bLabCorp\b|Laboratory\s+Corporation\s+of\s+America"
        ),
        "example": "Seeded values: 'Sonora Quest Laboratories'",
        "message": (
            "real commercial sequencing lab; sequencing_lab is not a static enum "
            "(Critical Rule 5) \u2014 seed values live in the sequencing_labs table"
        ),
    },
)


class Violation:
    __slots__ = ("path", "line", "message")

    def __init__(self, path: str, line: int, message: str) -> None:
        self.path = path
        self.line = line
        self.message = message

    def __str__(self) -> str:
        return f"  {self.path}:{self.line}: {self.message}"


def check_file(path: Path, rel: str | None = None) -> list[Violation]:
    """Scan one file. `rel` is the name used in output and allowlist lookup."""
    name = rel if rel is not None else str(path)
    if name in ALLOWLIST or path.suffix.lower() in SKIP_SUFFIXES:
        return []
    try:
        text = path.read_text(encoding="utf-8")
    except (UnicodeDecodeError, OSError):
        return []  # binary or unreadable: nothing to scan
    out: list[Violation] = []
    for i, line in enumerate(text.splitlines(), 1):
        if SUPPRESS_MARKER in line or COPYRIGHT_LINE.search(line):
            continue
        for entry in DENYLIST:
            m = entry["regex"].search(line)
            if m:
                out.append(Violation(name, i, f'{entry["message"]} ("{m.group(0).strip()}")'))
    return out


def tracked_files(root: Path) -> list[str]:
    try:
        out = subprocess.run(
            ["git", "ls-files", "-z"],
            cwd=root,
            capture_output=True,
            text=True,
            check=True,
        ).stdout
    except (subprocess.CalledProcessError, FileNotFoundError):
        return []
    return [r for r in out.split("\0") if r]


def main(argv: list[str]) -> int:
    root = Path.cwd()
    targets = [(Path(a), a) for a in argv] if argv else [(root / r, r) for r in tracked_files(root)]

    violations: list[Violation] = []
    scanned = 0
    for path, rel in targets:
        if not path.is_file():
            continue  # deleted/renamed in the staged set, or a submodule
        scanned += 1
        violations.extend(check_file(path, rel))

    if violations:
        print(f"Operator-identity guard: {len(violations)} violation(s).\n")
        for v in violations:
            print(v)
        print(
            "\nThese values belong in env vars, DB tables seeded by `jackpot init`, "
            "or operator config files — never in the source tree (Critical Rule 55).\n"
            "If a line legitimately names a third party, end it with `operator-ok`."
        )
        return 1

    print(f"Operator-identity guard: clean ({scanned} files).")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
