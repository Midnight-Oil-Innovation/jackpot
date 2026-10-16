"""scripts/run-py picks the pre-warmed venv, and falls back to uv without it.

The script exists because `uv run python` cannot start inside the srt sandbox
(CLAUDE.md Rule 78), so every pre-commit hook routes through it. Both branches
are exercised against stub interpreters in a temporary tree: the real .venv and
the real uv would each pass for the wrong reason.
"""

import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[1]
RUN_PY = REPO / "scripts" / "run-py"


def _stub(path: Path, marker: str) -> None:
    """A fake interpreter that prints who it is and echoes its arguments.

    One argument per line rather than `$*`: a space inside an argument would
    otherwise be indistinguishable from the separator, and the assertion
    would pass for a command the script never ran.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    body = 'for a in "$@"; do printf \'arg:%s\\n\' "$a"; done'
    path.write_text(f'#!/bin/sh\necho "{marker}"\n{body}\n')
    path.chmod(0o755)


def _args(proc: subprocess.CompletedProcess[str]) -> list[str]:
    """The argv the stub interpreter was handed."""
    return [line[4:] for line in proc.stdout.splitlines() if line.startswith("arg:")]


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    """A repo-shaped directory holding a copy of the real script."""
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    shutil.copy2(RUN_PY, scripts / "run-py")
    return tmp_path


def _run(
    tree: Path,
    *args: str,
    uv_marker: str | None = None,
    cwd: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    """Invoke the copied script with PATH holding only a stub uv, if any.

    Every test goes through here: a real uv on the tester's PATH would let a
    fallback assertion pass for the wrong reason, and its absence would fail
    one that should hold.
    """
    bin_dir = tree / "fake-bin"
    bin_dir.mkdir(exist_ok=True)
    if uv_marker is not None:
        _stub(bin_dir / "uv", uv_marker)
    env = dict(os.environ, PATH=f"{bin_dir}:/usr/bin:/bin")
    return subprocess.run(
        [str(tree / "scripts" / "run-py"), *args],
        capture_output=True,
        text=True,
        env=env,
        cwd=cwd or tree,
    )


def test_it_runs_the_venv_interpreter_when_one_is_there(tree):
    _stub(tree / ".venv" / "bin" / "python", "VENV")
    proc = _run(tree, "-c", "pass", uv_marker="UV")
    assert proc.returncode == 0, proc.stderr
    assert "VENV" in proc.stdout
    assert "UV" not in proc.stdout, "a usable .venv must not fall through to uv"


def test_it_falls_back_to_uv_without_a_venv(tree):
    proc = _run(tree, "-c", "pass", uv_marker="UV")
    assert proc.returncode == 0, proc.stderr
    assert "UV" in proc.stdout
    assert "VENV" not in proc.stdout


def test_the_fallback_runs_uv_run_python_not_bare_uv(tree):
    """Rule 7 still holds off the venv path: the interpreter comes from uv run."""
    proc = _run(tree, "-c", "pass", uv_marker="UV")
    assert _args(proc) == ["run", "python", "-c", "pass"]


def test_it_passes_its_arguments_through_on_the_venv_path(tree):
    _stub(tree / ".venv" / "bin" / "python", "VENV")
    proc = _run(tree, "scripts/gen_status.py", "--check", uv_marker="UV")
    assert _args(proc) == ["scripts/gen_status.py", "--check"]


def test_a_venv_without_an_executable_interpreter_falls_back(tree):
    """A half-built .venv is a fallback, not a crash."""
    python = tree / ".venv" / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.write_text("not executable\n")
    proc = _run(tree, "-c", "pass", uv_marker="UV")
    assert proc.returncode == 0, proc.stderr
    assert "UV" in proc.stdout


def test_it_finds_the_venv_from_any_working_directory(tree):
    """pre-commit runs hooks from the repo root; a shell may not."""
    _stub(tree / ".venv" / "bin" / "python", "VENV")
    elsewhere = tree / "deep" / "nested"
    elsewhere.mkdir(parents=True)
    proc = _run(tree, "-c", "pass", uv_marker="UV", cwd=elsewhere)
    assert proc.returncode == 0, proc.stderr
    assert "VENV" in proc.stdout


def test_it_fails_loudly_when_neither_interpreter_exists(tree):
    """No venv and no uv is a broken environment, not a silent no-op."""
    proc = _run(tree, "-c", "pass")
    assert proc.returncode != 0
    assert "uv" in proc.stderr


def test_every_pre_commit_hook_routes_through_the_script():
    """The reason the script exists: no hook may call uv directly.

    Canary: the config must still hold hooks that invoke it, so a renamed
    entry key cannot make this pass by matching nothing (Critical Rule 74).
    """
    config = yaml.safe_load((REPO / ".pre-commit-config.yaml").read_text())
    entries = [
        hook["entry"] for repo in config["repos"] for hook in repo["hooks"] if "entry" in hook
    ]
    ours = [e for e in entries if "scripts/" in e]
    assert ours, "no hook runs a repo script — the guard would match nothing"
    assert [e for e in ours if not e.startswith("scripts/run-py ")] == []
    # A future hook could reach uv without naming a repo script at all.
    assert [e for e in entries if e.split()[:1] == ["uv"]] == []
