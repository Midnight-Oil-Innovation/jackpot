"""scripts/gen_status.py — the header/body/footer split that `--check` rests on.

STATUS.md is generated, so there is nothing to test about its facts. What can
break silently is the split: `--check` compares only the stable body, and if
either mark stops appearing in the file, `split_body` returns the empty string
or swallows the volatile tail, and the pre-commit hook rewrites STATUS.md on
every commit forever. That failure looks like noise, not a bug, which is why it gets
a test (Critical Rule 74).
"""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
_SCRIPT = REPO_ROOT / "scripts" / "gen_status.py"

_spec = importlib.util.spec_from_file_location("gen_status", _SCRIPT)
gen_status = importlib.util.module_from_spec(_spec)
assert _spec.loader is not None
_spec.loader.exec_module(gen_status)

STATUS = (REPO_ROOT / "docs" / "STATUS.md").read_text(encoding="utf-8")


def test_split_body_recovers_exactly_what_render_was_given():
    stable = ["python_version: 3.12", "", "## Section", "text"]

    assert gen_status.split_body(gen_status.render(stable)) == "\n".join(stable) + "\n"


def test_split_body_finds_the_mark_in_the_real_file():
    """Canary. An empty return here is what makes `--check` rewrite forever."""
    assert gen_status.split_body(STATUS).startswith(gen_status.BODY_MARK)


def test_header_carries_head_sha_and_a_utc_timestamp():
    assert re.search(r"^head_sha: [0-9a-f]{7,}$", STATUS, re.M)
    assert re.search(r"^generated_at: \d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$", STATUS, re.M)


def test_header_is_volatile_and_therefore_outside_the_body():
    body = gen_status.split_body(STATUS)

    assert "head_sha:" not in body
    assert "generated_at:" not in body


def test_status_reports_the_active_queue_and_the_verification_ages():
    assert "## Active queue (`active_backlog.yaml`)" in STATUS
    assert "## Canonical docs — verification age" in STATUS
    assert re.search(r"^lint_baseline: \d+$", STATUS, re.M)


def test_split_body_finds_the_footer_mark_in_the_real_file():
    """Canary for the second mark. Lose it and the volatile tail rejoins the body."""
    assert gen_status.FOOTER_MARK in STATUS
    assert gen_status.FOOTER_MARK not in gen_status.split_body(STATUS)


def test_the_body_does_not_move_when_only_the_clock_does():
    """The regression that made `--check` fail on the first commit of every day.

    `age_days` in the verification table is wall-clock arithmetic. While it sat
    in the compared body, a new day was indistinguishable from a changed fact:
    CI's "STATUS block is current" step failed on every PR until someone
    regenerated, and the pre-commit hook rewrote the file it is supposed to
    leave alone. The header split exists to keep volatile data out of the
    comparison; this asserts the footer half of it.
    """
    import datetime as dt

    real = dt.datetime

    class Tomorrow(real):
        @classmethod
        def now(cls, tz=None):
            return real.now(tz) + dt.timedelta(days=400)

    today = gen_status.body()
    gen_status.datetime = Tomorrow
    try:
        assert gen_status.body() == today
    finally:
        gen_status.datetime = real


def test_the_verification_table_is_in_the_footer_not_the_body():
    body = gen_status.split_body(STATUS)

    assert "age_days" not in body
    assert "age_days" in STATUS


def test_test_count_runs_the_current_interpreter_not_uv(monkeypatch):
    """status-regen runs inside the sandbox, where `uv run` cannot start.

    The command is built as a shell string, so nothing else checks which
    interpreter it names (Rule 78).
    """
    seen: list[str] = []

    def fake_sh(cmd: str, default: str = "unknown") -> str:
        seen.append(cmd)
        return "41 tests collected"

    monkeypatch.setattr(gen_status, "sh", fake_sh)

    assert gen_status.test_count() == "41"
    assert sys.executable in seen[0]
    assert "uv run" not in seen[0]


def test_a_parked_entry_stays_in_the_active_queue(tmp_path, monkeypatch):
    """`blocked_decision` is waiting on a human, which is the queue's point.

    A session that hits a design decision parks its entry as
    `blocked_decision` with the question in `decision_needed`. Leaving that
    status out of ACTIVE_STATUSES drops the entry out of the only generated
    view of the backlog, so the one item that needs a person is the one item
    STATUS.md stops mentioning.
    """
    (tmp_path / "active_backlog.yaml").write_text(
        "sessions:\n"
        "  - id: B-ONE\n"
        "    phase: test_phase\n"
        "    status: blocked_decision\n"
        "    decision_needed: pick a storage backend\n"
        "  - id: B-TWO\n"
        "    phase: test_phase\n"
        "    status: shipped\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)

    lines = gen_status.active_queue()

    assert lines[0].startswith("1 active of 2 entries")
    assert any("B-ONE" in line and "blocked_decision" in line for line in lines)
