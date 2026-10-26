"""Guards for the four-scenario taxonomy (ADR-0002, ADR-0017).

Three claims this repo makes in prose, each of which a future edit can
falsify without anything going red:

1. `ComposeProfile`'s members are the profile keys `docker-compose.yml`
   actually gates services on.
2. Every `ScenarioDefaults` field has a reader somewhere in the
   application — a field nothing consumes is a claim that something
   enforces it.
3. `ScenarioCode`, `SCENARIO_REGISTRY` and ADR-0002's letters agree.

Each guard carries a canary per Critical Rule 74, asserted **through the
guard's own entry point** rather than against a pattern object: a scan
that stops being able to find anything reports exactly what success
reports. Guard 3 needs none — it is a set comparison against a literal,
which cannot match nothing.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import get_args

import pytest
import yaml
from jackpot_scenarios.scenarios import (
    SCENARIO_REGISTRY,
    ComposeProfile,
    ContainerEngine,
    PipelineExecutor,
    ScenarioCode,
    ScenarioDefaults,
    get_scenario,
)

REPO_ROOT = Path(__file__).resolve().parents[1]

#: Where a field's consumers may live. Tests are excluded on purpose: an
#: assertion that a field exists is not a consumer, and that is exactly
#: how four CARE fields survived five months of having no implementation
#: (ADR-0017 "Consequences").
READER_ROOTS = ("backend", "cli", "scripts", "frontend", "schema/jackpot_scenarios")

#: Fields the registry declares but nothing reads, with the reason each
#: is allowed to stay. Empty, and meant to stay that way — a new entry
#: here is a decision, not a formality.
UNREAD_FIELD_ALLOWLIST: dict[str, str] = {}


# ----------------------------------------------------------------- helpers


def compose_profile_keys(compose_text: str) -> set[str]:
    """Every profile name any service in a compose file gates itself on."""
    doc = yaml.safe_load(compose_text)
    found: set[str] = set()
    for service in (doc.get("services") or {}).values():
        found.update(service.get("profiles") or [])
    return found


def _is_test_path(path: Path) -> bool:
    return path.name.startswith("test_") or "tests" in path.parts


def source_files() -> list[Path]:
    """Non-test Python under READER_ROOTS."""
    out: list[Path] = []
    for root in READER_ROOTS:
        base = REPO_ROOT / root
        if not base.is_dir():
            continue
        out.extend(p for p in base.rglob("*.py") if not _is_test_path(p))
    return out


def read_field_names(tree: ast.AST) -> set[str]:
    """Field names one module reads, by the three shapes code uses.

    Attribute access (`defaults.storage_backend`), literal subscript
    (`values["storage_backend"]`) and literal `.get("storage_backend")`.
    Deliberately NOT matched: keyword arguments, which are how the
    registry *writes* its own defaults — counting those would make every
    field self-reading and the guard vacuous. Equally deliberately not a
    substring search: `federation_enabled` appears as a column on the
    unrelated `federated_instances` table and `deletion_on_request` in a
    docstring example, so a grep reports clean on the exact fields this
    exists to catch (ADR-0017).
    """
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            names.add(node.attr)
        elif (
            isinstance(node, ast.Subscript)
            and isinstance(node.slice, ast.Constant)
            and isinstance(node.slice.value, str)
        ):
            names.add(node.slice.value)
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "get"
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str)
        ):
            names.add(node.args[0].value)
    return names


def fields_with_readers(paths: list[Path]) -> set[str]:
    """Every ScenarioDefaults field name read by any of `paths`."""
    declared = set(ScenarioDefaults.model_fields)
    found: set[str] = set()
    for path in paths:
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError:  # pragma: no cover — a broken file is its own failure
            continue
        found |= read_field_names(tree) & declared
    return found


# -------------------------------------------- guard 1: compose profiles


def test_compose_profile_members_match_the_compose_file() -> None:
    declared = set(get_args(ComposeProfile))
    actual = compose_profile_keys((REPO_ROOT / "docker-compose.yml").read_text())
    assert declared == actual, (
        f"ComposeProfile declares {sorted(declared)}; docker-compose.yml gates on "
        f"{sorted(actual)}. A profile in the type that no service claims starts "
        f"nothing; a profile in the compose file the type omits cannot be selected."
    )


def test_compose_profile_scan_can_see_a_profile() -> None:
    """Canary: the extractor finds profiles, through its real entry point."""
    found = compose_profile_keys(
        "services:\n  api:\n    profiles: ['laptop', 'canary']\n  db: {}\n"
    )
    assert found == {"laptop", "canary"}


# ------------------------------------------- guard 2: every field read


def test_every_scenario_defaults_field_has_a_reader() -> None:
    declared = set(ScenarioDefaults.model_fields)
    unread = declared - fields_with_readers(source_files()) - set(UNREAD_FIELD_ALLOWLIST)
    assert not unread, (
        f"ScenarioDefaults fields nothing outside the tests reads: {sorted(unread)}. "
        f"Wire it up, delete it, or add it to UNREAD_FIELD_ALLOWLIST with a reason — "
        f"a field whose only consumer is an assertion that it exists reads as an "
        f"enforced policy and is not one (ADR-0017)."
    )


def test_the_reader_scan_found_real_source_files() -> None:
    """Canary: an empty file list would make the guard above vacuous."""
    paths = source_files()
    assert len(paths) > 50, len(paths)
    assert any(p.name == "writers.py" for p in paths)


@pytest.mark.parametrize(
    ("snippet", "expected"),
    [
        ("x = defaults.storage_backend", True),  # attribute
        ('x = values["storage_backend"]', True),  # literal subscript
        ('x = values.get("storage_backend")', True),  # literal .get
        ("ScenarioDefaults(storage_backend='local')", False),  # a write, not a read
        ("for name in fields: out[name] = getattr(d, name)", False),  # generic loop
    ],
)
def test_reader_scan_matches_reads_and_not_writes(snippet: str, expected: bool) -> None:
    """Canary: each shape the guard claims to match, and each it must not.

    The generic case is the one that matters. `_serialise_defaults_block`
    iterates the model's fields by name, so a scan that counted it would
    mark every field read forever — silently, since a vacuous pass and a
    real pass print the same thing.
    """
    found = "storage_backend" in read_field_names(ast.parse(snippet))
    assert found is expected


# --------------------- guard: one vocabulary with execution_profiles


def test_container_engine_vocabulary_is_the_execution_profiles_enum() -> None:
    """B-SCENARIO-B-HPC: the registry's engine names are the backend enum's,
    member for member. A drift means `jackpot init` could seed a value
    `execution_profiles` would reject. Lives here, not in schema/tests,
    because it imports `backend` and the schema package must test alone."""
    from backend.models_generated import ContainerEngineEnum

    assert set(get_args(ContainerEngine)) == {m.value for m in ContainerEngineEnum}


@pytest.mark.parametrize("code", sorted(SCENARIO_REGISTRY))
def test_every_scenario_executor_is_an_execution_profiles_executor_type(code: str) -> None:
    """The registry spells executors lower-case (`gcp_batch`); the backend
    spells the same word upper-case. `.upper()` must land on a real
    `executor_type`, read from the scenario rather than retyped here, or a
    scenario could name an executor no profile can express. It covers the
    executors scenarios use, not every `PipelineExecutor` member:
    `k8s_jobs` is spelled `KUBERNETES` in the backend and no scenario
    selects it yet."""
    from backend.models_generated import ExecutorTypeEnum

    backend_types = {m.value for m in ExecutorTypeEnum}
    executor = get_scenario(code).defaults.pipeline_executor
    assert executor.upper() in backend_types, (
        f"Scenario {code} uses executor {executor!r}; execution_profiles has no "
        f"{executor.upper()!r} (it has {sorted(backend_types)})."
    )


#: `PipelineExecutor` members whose `.upper()` is not an `ExecutorTypeEnum`
#: value, with the member each should become. No scenario selects these, so
#: the test above cannot see them; this is the whole known gap, written down.
#: PR #385 review 01c92796: fixing it is a rename in schema/, after which the
#: entry is deleted (the anti-rot assertion below fails until it is).
UNMAPPED_EXECUTORS = {"k8s_jobs": "KUBERNETES"}


def test_every_unmapped_executor_is_named_and_still_unmapped() -> None:
    """The scenario-driven test only covers executors a scenario selects, so
    a new `PipelineExecutor` member with no backend spelling would pass it.
    Walk the enum itself: anything unmapped must be in `UNMAPPED_EXECUTORS`
    (no new drift), and everything in it must still be unmapped (Rule 74
    anti-rot) with a real backend target."""
    from backend.models_generated import ExecutorTypeEnum

    backend_types = {m.value for m in ExecutorTypeEnum}
    unmapped = {m.value for m in PipelineExecutor if m.value.upper() not in backend_types}
    assert unmapped == set(UNMAPPED_EXECUTORS), (
        f"PipelineExecutor members with no ExecutorTypeEnum spelling: {sorted(unmapped)}; "
        f"expected exactly {sorted(UNMAPPED_EXECUTORS)}."
    )
    assert set(UNMAPPED_EXECUTORS.values()) <= backend_types


# ----------------------------------------------- guard 3: the letters


def test_scenario_code_registry_and_adr_0002_agree() -> None:
    assert set(get_args(ScenarioCode)) == set(SCENARIO_REGISTRY) == {"A", "B", "C", "D"}
    assert [s.code for s in SCENARIO_REGISTRY.values()] == ["A", "B", "C", "D"]
