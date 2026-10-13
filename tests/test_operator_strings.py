"""Canary and wiring checks for scripts/check_operator_strings.py.

The guard is a denylist over every tracked file. Its failure mode is silence:
a typo'd pattern, a narrowed regex, or a `for entry in DENYLIST` loop that
stops being consulted all produce the same output a clean repo does. Critical
Rule 74 is the rule; these are its canaries.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]

_SCRIPT = REPO_ROOT / "scripts" / "check_operator_strings.py"
_spec = importlib.util.spec_from_file_location("check_operator_strings", _SCRIPT)
assert _spec and _spec.loader
guard = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = guard
_spec.loader.exec_module(guard)


@pytest.mark.parametrize("entry", guard.DENYLIST, ids=lambda e: e["name"])
def test_every_pattern_still_fires_through_the_guard(entry, tmp_path):
    """Each example must trip `check_file`, not merely match its own regex.

    Asserting `entry["regex"].search(entry["example"])` would prove the regex
    object still works while the guard went silent around it — the mistake the
    first version of `tests/test_check_docs.py` made, inside the
    implementation of the rule against making it. Going through `check_file`
    covers the pattern and the wiring together.
    """
    doc = tmp_path / "candidate.md"
    doc.write_text(entry["example"] + "\n")

    found = guard.check_file(doc, "candidate.md")

    assert found, (
        f"{entry['example']!r} no longer trips the guard — {entry['name']} is "
        "disarmed and the repo would look clean either way"
    )


def test_the_tracked_file_walk_actually_finds_something():
    """`tracked_files` against the real repo.

    Everything the guard checks comes from this list. An empty return — a git
    invocation change, a cwd assumption, a missing binary — makes the guard
    report clean over nothing, which is indistinguishable from a pass.
    """
    found = guard.tracked_files(REPO_ROOT)

    assert found, "tracked_files returned nothing; the walk is broken"
    assert "CLAUDE.md" in found, sorted(found)[:20]


def test_allowlisted_paths_are_skipped(tmp_path):
    """The allowlist is the guard's one deliberate hole; it must stay narrow."""
    doc = tmp_path / "NOTICE"
    doc.write_text(guard.DENYLIST[0]["example"] + "\n")

    assert not guard.check_file(doc, "NOTICE")
    assert guard.check_file(doc, "docs/some_other_doc.md"), (
        "the same content must fail outside the allowlist, or the allowlist "
        "check is masking a dead pattern"
    )


def test_copyright_attribution_and_the_inline_escape_are_exempt(tmp_path):
    """Legal attribution and explicit third-party prose stay legal."""
    doc = tmp_path / "x.py"
    doc.write_text(
        "# Copyright (c) 2024-present Glen Otero\n# a partner at ASU reviewed this  operator-ok\n"
    )

    assert not guard.check_file(doc, "x.py")


def test_the_live_repo_is_clean():
    """The guard over the real tree.

    This is the assertion that makes the scrub stick: a name reintroduced
    anywhere under version control fails here, not only at the pre-commit hook
    a developer can skip with `--no-verify`.
    """
    violations: list[guard.Violation] = []
    for rel in guard.tracked_files(REPO_ROOT):
        violations.extend(guard.check_file(REPO_ROOT / rel, rel))

    assert not violations, "\n".join(str(v) for v in violations[:25])
