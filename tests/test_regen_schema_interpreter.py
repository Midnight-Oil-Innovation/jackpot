"""scripts/regen_schema.py must not re-enter uv.

The schema-regen-check hook runs inside the srt sandbox, where `uv run`
panics before it reaches an interpreter (CLAUDE.md Rule 78). Both of the
subprocesses this script spawns used to start with `uv run`, and the hook
failed with a Rust panic that named neither the schema nor the hook.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
_SCRIPT = REPO_ROOT / "scripts" / "regen_schema.py"

_spec = importlib.util.spec_from_file_location("regen_schema", _SCRIPT)
regen_schema = importlib.util.module_from_spec(_spec)
assert _spec.loader is not None
# Registered before execution: the module defines a @dataclass, and
# dataclasses resolves annotations through sys.modules[cls.__module__].
sys.modules["regen_schema"] = regen_schema
_spec.loader.exec_module(regen_schema)


class _Reporter:
    """Collects what the step reported instead of printing it."""

    def __init__(self) -> None:
        self.failures: list[tuple[str, str]] = []

    def step(self, *_args: object, **_kwargs: object) -> None: ...

    def ok(self, *_args: object, **_kwargs: object) -> None: ...

    def fail(self, name: str, message: str, **_kwargs: object) -> None:
        self.failures.append((name, message))


def test_validate_yaml_spawns_the_running_interpreter(monkeypatch):
    seen: list[list[str]] = []

    def fake_run(cmd, *_args, **_kwargs):
        seen.append(list(cmd))
        return True, "ok", ""

    monkeypatch.setattr(regen_schema, "run_subprocess", fake_run)
    reporter = _Reporter()

    assert regen_schema.step_validate_yaml(REPO_ROOT, reporter) is True
    assert reporter.failures == []
    assert seen[0][0] == sys.executable
    assert "uv" not in seen[0]


@pytest.mark.parametrize("tool", ["gen-pydantic", "gen-json-schema"])
def test_env_tool_prefers_the_interpreter_own_entry_point(tool):
    """Canary: these two entry points must exist beside sys.executable.

    If they stop being installed, _env_tool silently degrades to a bare name
    resolved from PATH — which inside the sandbox is the venv anyway, but
    outside it could be any other environment's copy.
    """
    resolved = regen_schema._env_tool(tool)

    assert resolved == str(Path(sys.executable).parent / tool)
    assert Path(resolved).exists()


def test_env_tool_falls_back_to_the_bare_name(monkeypatch, tmp_path):
    """A venv-less PATH install still gets a command to run."""
    monkeypatch.setattr(sys, "executable", str(tmp_path / "python"))

    assert regen_schema._env_tool("gen-pydantic") == "gen-pydantic"
