#!/usr/bin/env python3
"""scripts/gen_status.py — emit docs/STATUS.md from the live repo. Never hand-edit STATUS.md.

Two modes, and the split matters:

  (default)  Write the whole file, volatile header included (HEAD sha, UTC
             generation time). Used by `make status` and CI.
  --check    Compare only the STABLE body against what is on disk. Unchanged =>
             leave the file alone and exit 0. Changed => rewrite it and exit 1.

The volatile parts bracket the stable one: the header above BODY_MARK (HEAD sha,
generation time) and the verification table below FOOTER_MARK (ages by the
clock). --check reads neither.

Why: pre-commit fails a commit whenever a hook MODIFIES a file, regardless of
exit code. A header carrying a timestamp differs on every run, so the default
mode in the pre-commit hook would fail every commit forever, re-stage, and fail
again. --check touches nothing unless a real fact moved. The HEAD sha is also
the parent commit at pre-commit time, which is the second reason it is written
by `make status` and CI rather than by the hook.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from datetime import UTC, date, datetime
from pathlib import Path

import yaml
from jackpot_scenarios.scenarios import SCENARIO_REGISTRY

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_docs import (  # noqa: E402
    BASELINE_FILE,
    load_baseline,
    parse_header_class,
    parse_header_meta,
)

ACTIVE_STATUSES = ("open", "blocked", "blocked_external")
OUT = Path("docs/STATUS.md")


def sh(cmd: str, default: str = "unknown") -> str:
    try:
        out = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=180)
        return (out.stdout or "").strip() or default
    except Exception:
        return default


def test_count() -> str:
    out = sh('uv run pytest --collect-only -q -o addopts="" 2>/dev/null', "")
    m = re.search(r"(\d+)\s+tests?\s+collected", out)
    if not m:
        print("warning: could not parse test count from pytest output", file=sys.stderr)
        return "unknown"
    return m.group(1)


def alembic_head() -> str:
    versions = Path("backend/db/migrations/versions")
    if not versions.is_dir():
        return "unknown"
    revs, downs = {}, set()
    pat_r = re.compile(r"^revision(?:\s*:\s*[^=]+)?\s*=\s*['\"]([0-9a-fA-F]+)['\"]", re.M)
    pat_d = re.compile(r"^down_revision(?:\s*:\s*[^=]+)?\s*=\s*['\"]([0-9a-fA-F]+)['\"]", re.M)
    for f in versions.glob("*.py"):
        text = f.read_text(encoding="utf-8", errors="replace")
        if m := pat_r.search(text):
            revs[m.group(1)] = f.name
        if m := pat_d.search(text):
            downs.add(m.group(1))
    heads = [r for r in revs if r not in downs]
    return heads[0] if len(heads) == 1 else "FORKED"


def active_queue() -> list[str]:
    """Active backlog entries, id + phase + status only.

    Deliberately no `title`: STATUS.md is a Reference doc, so check_docs applies
    the drift and denylist rules to it. Copying free-text titles in would make a
    generated file the second home for prose the guard then polices — the exact
    defect CLAUDE.md opens with.
    """
    path = Path("active_backlog.yaml")
    if not path.is_file():
        return ["(active_backlog.yaml not found)"]
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        return [f"(active_backlog.yaml did not parse: {exc.__class__.__name__})"]
    sessions = data.get("sessions") or []
    active = [e for e in sessions if isinstance(e, dict) and e.get("status") in ACTIVE_STATUSES]
    head = [f"{len(active)} active of {len(sessions)} entries.", ""]
    if not active:
        return head + ["(no active entries)"]
    return head + [
        "| id | phase | status |",
        "|---|---|---|",
        *(f"| {e.get('id', '?')} | {e.get('phase', '-')} | {e['status']} |" for e in active),
    ]


def canon_verification(today: date) -> list[str]:
    """Canonical docs and how stale their last verification is."""
    try:
        listing = subprocess.run(
            ["git", "ls-files", "-z"], capture_output=True, text=True, check=True
        ).stdout.split("\0")
    except (OSError, subprocess.CalledProcessError):
        return ["(git unavailable)"]
    rows = ["| doc | last_verified | age_days | verified_by |", "|---|---|---|---|"]
    for rel in sorted(p for p in listing if p.endswith(".md")):
        if rel.startswith("docs/archived/"):
            continue
        if "/" in rel and not rel.startswith("docs/"):
            continue  # markdown beside source documents code, not project state
        f = Path(rel)
        if not f.is_file() or parse_header_class(f) != "canonical":
            continue
        meta = parse_header_meta(f)
        raw = meta.get("last_verified", "")
        try:
            age = str((today - date.fromisoformat(raw)).days)
        except ValueError:
            raw, age = raw or "unset", "-"
        rows.append(f"| {rel} | {raw} | {age} | {meta.get('verified_by', 'unset')} |")
    return rows


def body() -> list[str]:
    """The stable half: everything that changes only when a fact changes."""
    return [
        f"python_version: {sys.version_info.major}.{sys.version_info.minor}",
        "schema_version: v5.0",
        # Derived, never a literal: it read 'scenario_count: 4' from ADR-0002
        # while the registry held seven, so the one generated artifact that
        # could have surfaced that split was asserting the ADR's number as a
        # constant. See B-SCENARIO-TAXONOMY-SPLIT.
        f"scenario_count: {len(SCENARIO_REGISTRY)}",
        f"alembic_head: {alembic_head()}",
        f"test_count: {test_count()}",
        f"lint_baseline: {len(load_baseline(BASELINE_FILE))}",
        "",
        "## Active queue (`active_backlog.yaml`)",
        "",
        *active_queue(),
        "",
    ]


def footer() -> list[str]:
    """The volatile tail: the verification table, which ages by the clock.

    `age_days` is wall-clock arithmetic, so it changes on a day when no fact
    about the repo changed. In the compared body it would make `--check` rewrite
    STATUS.md and exit 1 on the first commit of every new day -- the
    always-dirty failure the header split exists to prevent, reintroduced below
    the fold. It lives here, past FOOTER_MARK, and refreshes with `make status`
    and CI for the same reason head_sha does.
    """
    return [
        FOOTER_MARK,
        "",
        *canon_verification(datetime.now(UTC).date()),
        "",
    ]


BODY_MARK = "python_version:"
FOOTER_MARK = "## Canonical docs — verification age"


def split_body(text: str) -> str:
    """The stable slice of an existing STATUS.md: between the two marks."""
    i = text.find(BODY_MARK)
    if i < 0:
        return ""
    j = text.find(FOOTER_MARK, i)
    return text[i:j] if j >= 0 else text[i:]


def render(stable: list[str]) -> str:
    header = [
        "# JACKPOT STATUS (generated by `make status` — do not hand-edit)",
        "<!-- status: reference -->",
        "",
        f"head_sha: {sh('git rev-parse --short HEAD')}",
        f"generated_at: {datetime.now(UTC).strftime('%Y-%m-%dT%H:%M:%SZ')}",
        "",
    ]
    return "\n".join(header + stable + footer()) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description="generate docs/STATUS.md")
    ap.add_argument(
        "--check",
        action="store_true",
        help="leave STATUS.md untouched when the stable facts are unchanged; "
        "rewrite it and exit 1 when one moved (for pre-commit)",
    )
    args = ap.parse_args()

    stable = body()
    if (
        args.check
        and OUT.is_file()
        and split_body(OUT.read_text(encoding="utf-8")) == "\n".join(stable) + "\n"
    ):
        print("docs/STATUS.md: facts unchanged.")
        return 0
    Path("docs").mkdir(exist_ok=True)
    OUT.write_text(render(stable))
    print("wrote docs/STATUS.md")
    return 1 if args.check else 0


if __name__ == "__main__":
    raise SystemExit(main())
