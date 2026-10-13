"""The schema version is one fact, so every place that publishes it must agree.

Three sources used to disagree in the open: the LinkML schema's `version:` key
said 4.4, the schema's own prose header said v4.1, and `docs/STATUS.md`
published v5.0 from a string literal in `scripts/gen_status.py` -- two lines
under a comment arguing that a literal like it is exactly this bug. Nothing
compared them, so nothing failed.

`/health` now reports `schema_version` to the outside world, which makes the
disagreement a published one. This test is the comparison that was missing.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml
from jackpot_schema import SCHEMA_YAML_PATH, schema_version

REPO_ROOT = Path(__file__).resolve().parents[1]
STATUS_FILE = REPO_ROOT / "docs" / "STATUS.md"


def _status_schema_version() -> str:
    """The version `docs/STATUS.md` publishes, without its display `v`."""
    for line in STATUS_FILE.read_text(encoding="utf-8").splitlines():
        m = re.match(r"^schema_version:\s*v?(\S+)\s*$", line.strip())
        if m:
            return m.group(1)
    pytest.fail(f"no `schema_version:` line in {STATUS_FILE}")


def test_status_publishes_the_schema_s_own_version() -> None:
    """STATUS.md is generated, so this fails when the generator drifts.

    It is the pairing that matters: `scripts/gen_status.py` must derive this
    from the schema rather than carry its own copy of the number.
    """
    assert _status_schema_version() == schema_version()


def test_the_schema_prose_header_agrees_with_its_version_key() -> None:
    """The header is the first thing a reader of the schema sees.

    It is prose, so no generator touches it and nothing but this test notices
    when a version bump leaves it behind -- which is how it came to claim
    v4.1 while the key said 4.4.
    """
    described = yaml.safe_load(SCHEMA_YAML_PATH.read_text(encoding="utf-8"))["description"]
    m = re.search(r"\bSchema v(\d+\.\d+)\b", described)
    assert m, "schema description no longer states `Schema v<major>.<minor>`"
    assert m.group(1) == ".".join(schema_version().split(".")[:2])


@pytest.mark.asyncio
async def test_health_reports_the_schema_s_own_version(client) -> None:
    """Closes the loop: what we publish over HTTP is what the schema says."""
    body = (await client.get("/health")).json()
    assert body["schema_version"] == schema_version() == _status_schema_version()
