# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2024-present Glen Otero
"""`jackpot_analysis` imports the standard library and itself, and nothing else.

ADR-0019: analysis packages import nothing from the backend. The detection
research tree already enforces its half with a syntax-tree walk over `core/`;
this is the mirror image the ADR says JACKPOT needs. Without it the rule is a
sentence in a document, and the first `from backend.database import ...` written
for convenience passes every test in the repository.

Two tiers. The `backend` ban covers every file under `analysis/`, tests
included — a test that reaches into the platform makes the package untestable
outside it, which is the portability half of ADR-0019's argument. The
standard-library allowlist is the shipped package's, because the wheel is what
has to install with no dependency resolution at all.

Per Critical Rule 74 this file carries a canary and a file-count floor. A walk
that matches no files asserts nothing, and prints exactly what a clean tree
prints. The canary goes through `_violations`, the same function the file checks
call, rather than through the allowlist or the node set: asserting on those
stays green with the loop that consumes them gutted.

The allowlist carries no anti-rot test on purpose. It is a cap on what the
package may reach, not a registry keyed to something outside itself, so an entry
nothing currently imports grants a permission rather than hiding a dead rule —
the denylist exemption in Rule 74.
"""

from __future__ import annotations

import ast
import pathlib
import tomllib

import pytest

ANALYSIS = pathlib.Path(__file__).resolve().parents[1]
PACKAGE = ANALYSIS / "jackpot_analysis"

# What `site_anomaly.py` and its siblings may import. Agreed with the maintainer:
# the scoring is arithmetic over frequency vectors and dates, and that is all it
# needs. `collections.abc` is listed as itself so a bare `import collections` is
# not admitted by it.
PACKAGE_ALLOWED = frozenset(
    {
        "__future__",
        "collections.abc",
        "dataclasses",
        "datetime",
        "jackpot_analysis",
        "math",
        "statistics",
        "typing",
    }
)

# Tests additionally read their own tree and run under pytest. Everything else
# the package is held to still applies, including the `backend` ban.
TESTS_ALLOWED = PACKAGE_ALLOWED | {"ast", "pathlib", "pytest", "tomllib"}


def _python_files(root: pathlib.Path) -> list[pathlib.Path]:
    return sorted(root.rglob("*.py"))


def _import_targets(source: str) -> set[str]:
    """Every module name `source` imports, dotted and absolute.

    A relative import is reported as the package itself: `analysis/` is not
    nested under anything, so `from .x import y` cannot reach outside
    `jackpot_analysis` whatever its level.
    """
    targets: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            targets.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            targets.add("jackpot_analysis" if node.level else (node.module or ""))
    return targets


def _permits(allowed: frozenset[str] | set[str], module: str) -> bool:
    return any(module == entry or module.startswith(entry + ".") for entry in allowed)


def _violations(source: str, allowed: frozenset[str] | set[str]) -> set[str]:
    """The modules `source` imports that `allowed` does not permit."""
    return {module for module in _import_targets(source) if not _permits(allowed, module)}


def _backend_targets(source: str) -> set[str]:
    """The modules `source` imports that reach the platform."""
    return {module for module in _import_targets(source) if _permits({"backend"}, module)}


def test_the_walk_found_files() -> None:
    """Guard the guard. `rglob` over a moved or renamed directory returns nothing,
    and every assertion below then holds vacuously while printing a pass.

    A floor rather than `> 0`: a half-empty walk fails the same way, less visibly.
    """
    found = _python_files(ANALYSIS)
    assert len(found) >= 4, (
        f"only {len(found)} Python files under {ANALYSIS} — the walk is broken, "
        "not the tree. Expected at least the package's two modules and these tests."
    )
    assert PACKAGE / "site_anomaly.py" in found


@pytest.mark.parametrize("path", _python_files(ANALYSIS), ids=lambda p: p.name)
def test_no_file_imports_the_backend(path: pathlib.Path) -> None:
    reached = _backend_targets(path.read_text(encoding="utf-8"))
    assert not reached, (
        f"{path} imports {sorted(reached)}. ADR-0019: analysis packages import "
        "nothing from the backend. The adapter that needs platform code lives in "
        "`backend` and calls this package, not the other way round."
    )


@pytest.mark.parametrize("path", _python_files(PACKAGE), ids=lambda p: p.name)
def test_the_package_imports_only_the_allowlist(path: pathlib.Path) -> None:
    outside = _violations(path.read_text(encoding="utf-8"), PACKAGE_ALLOWED)
    assert not outside, (
        f"{path} imports {sorted(outside)}, which is outside the agreed allowlist "
        f"{sorted(PACKAGE_ALLOWED)}. jackpot-analysis declares zero dependencies; "
        "an import outside the standard library makes that declaration false."
    )


@pytest.mark.parametrize("path", _python_files(ANALYSIS / "tests"), ids=lambda p: p.name)
def test_the_tests_import_only_the_allowlist(path: pathlib.Path) -> None:
    outside = _violations(path.read_text(encoding="utf-8"), TESTS_ALLOWED)
    assert not outside, (
        f"{path} imports {sorted(outside)}, outside {sorted(TESTS_ALLOWED)}. The "
        "package's tests run wherever the package does, so they carry the same "
        "dependency budget."
    )


def test_the_package_declares_no_dependencies() -> None:
    """The allowlist is about imports; this is about what `uv sync` would install.

    Both are needed: a declared dependency nothing imports yet is the first half
    of the move this check exists to stop, and an import with no declaration is
    the second.
    """
    config = tomllib.loads((ANALYSIS / "pyproject.toml").read_text(encoding="utf-8"))
    assert config["project"]["dependencies"] == [], (
        "analysis/pyproject.toml declares "
        f"{config['project']['dependencies']}. jackpot-analysis has no dependencies "
        "by design (ADR-0019) — a dependency here is a decision, not a detail."
    )
    for table in ("optional-dependencies",):
        assert table not in config["project"], (
            f"analysis/pyproject.toml grew a [project.{table}] table. An extra is a "
            "dependency a reader of `dependencies = []` will not see."
        )
    assert "dependency-groups" not in config, (
        "analysis/pyproject.toml grew a [dependency-groups] table. Dev tooling for "
        "this package comes from the workspace root."
    )


def test_the_check_can_actually_fail() -> None:
    """Canary, through `_violations` and `_backend_targets` themselves.

    Both the forbidden case and a permitted one, so a function that answers
    "everything is a violation" fails here too.
    """
    reaching = "from backend.database import execute_query\n"
    assert _violations(reaching, PACKAGE_ALLOWED) == {"backend.database"}
    assert _backend_targets(reaching) == {"backend.database"}
    assert _backend_targets("import backend\n") == {"backend"}

    clean = "import math\nfrom collections.abc import Mapping\nfrom . import site_anomaly\n"
    assert _violations(clean, PACKAGE_ALLOWED) == set()
    assert _backend_targets(clean) == set()

    # A near miss: `collections.abc` being allowed must not admit its parent, and a
    # name that merely starts with an allowed one is not a submodule of it.
    assert _violations("import collections\n", PACKAGE_ALLOWED) == {"collections"}
    assert _backend_targets("import backends\n") == set()
