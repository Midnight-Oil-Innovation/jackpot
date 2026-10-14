"""The one required status check has to be producible by any PR it gates.

`development`'s ruleset requires exactly one check -- "Backend + workspace
tests" -- with `bypass_actors: []` and strict mode on. GitHub does not count a
check that never ran as satisfied; it stays pending. So a `paths:` filter on
the `pull_request` trigger makes that check unreachable for any diff outside
the filter, and such a PR can never merge. #286 (49 lines of
`.github/dependabot.yml`) is the anchor: every check that ran was green and
there was no way to clear the one that did not.

Critical Rule 48 is why this parses with a duplicate-key-rejecting loader
rather than `yaml.safe_load`: PyYAML takes duplicate mapping keys silently
(last wins) and GitHub's own validator rejects them, so a file that loads here
can still fail at 0s elapsed in Actions.
"""

import os
import subprocess
from pathlib import Path

import pytest
import yaml

WORKFLOW = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "test.yml"
REQUIRED_CHECK = "Backend + workspace tests"


def _git(cwd, *args):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)


def _head(repo: Path) -> str:
    result = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, text=True
    )
    return result.stdout.strip()


def _commit(repo: Path, message: str) -> None:
    _git(repo, "add", ".")
    _git(repo, "-c", "user.email=t@t.t", "-c", "user.name=t", "commit", "-qm", message)


def _run_filter_script(repo: Path, base_sha: str, head_sha: str) -> dict[str, str]:
    """Run the real `changes` job filter script against a real git repo.

    This is the oracle for the path-filter logic (Critical Rule 73): rather
    than asserting on the shell text, build an actual repo and let the exact
    script from the workflow decide, the same way Actions would.
    """
    script = next(
        step["run"]
        for step in _load(WORKFLOW.read_text())["jobs"]["changes"]["steps"]
        if step.get("id") == "filter"
    )
    output_file = repo / "github_output"
    output_file.write_text("")
    subprocess.run(
        ["bash", "-c", script],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
        env={
            "PATH": os.environ["PATH"],
            "BASE_SHA": base_sha,
            "HEAD_SHA": head_sha,
            "GITHUB_OUTPUT": str(output_file),
        },
    )
    return dict(line.split("=", 1) for line in output_file.read_text().splitlines() if line)


class _NoDuplicateKeys(yaml.SafeLoader):
    pass


def _construct_mapping(loader, node, deep=False):
    seen = set()
    for key_node, _ in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in seen:
            raise ValueError(f"duplicate key {key!r} at {key_node.start_mark}")
        seen.add(key)
    return yaml.SafeLoader.construct_mapping(loader, node, deep)


_NoDuplicateKeys.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_mapping)


def _load(text: str) -> dict:
    parsed = yaml.load(text, Loader=_NoDuplicateKeys)
    # `on:` is YAML 1.1 truthy, so SafeLoader hands it back as the bool True.
    parsed["on"] = parsed.pop(True, parsed.get("on"))
    return parsed


@pytest.fixture(scope="module")
def workflow() -> dict:
    return _load(WORKFLOW.read_text())


def test_the_required_check_is_a_job_name_in_this_workflow(workflow):
    names = {job.get("name") for job in workflow["jobs"].values()}
    assert REQUIRED_CHECK in names, (
        f"ruleset 15891850 requires {REQUIRED_CHECK!r}; this workflow defines "
        f"{sorted(n for n in names if n)}. A required check no job produces "
        "blocks every PR."
    )


def test_pull_request_trigger_has_no_paths_filter(workflow):
    pull_request = workflow["on"]["pull_request"]
    assert "paths" not in pull_request and "paths-ignore" not in pull_request, (
        "a path filter on the pull_request trigger makes the required check "
        f"{REQUIRED_CHECK!r} unreachable for diffs outside it, and such a PR "
        "can never merge. Filter the push trigger instead."
    )


def _aggregator(workflow: dict) -> dict:
    return next(job for job in workflow["jobs"].values() if job.get("name") == REQUIRED_CHECK)


def test_the_aggregator_runs_unconditionally_and_needs_the_filtered_jobs(workflow):
    aggregator = _aggregator(workflow)
    assert aggregator.get("needs"), (
        f"{REQUIRED_CHECK!r} must `needs:` the filtered jobs, or it reports before "
        "they run and is not actually gating anything"
    )
    assert "changes" in aggregator["needs"], (
        f"{REQUIRED_CHECK!r} must also `needs: changes` -- if the job computing "
        "the path filter itself fails, test/cli-test/pipelines-test are all "
        "`skipped`, and an aggregator that only checks its own direct test jobs "
        "sees nothing but skips and reports green with zero tests run"
    )
    assert "lint" in aggregator["needs"], (
        f"{REQUIRED_CHECK!r} must also `needs: lint` -- pre-commit runs "
        "unconditionally (it is repo-wide, not path-filtered) and a failure "
        "there has to fail the required check same as any other job"
    )
    assert "always()" in aggregator.get("if", ""), (
        f"{REQUIRED_CHECK!r} must run with `if: always()` -- otherwise it is skipped "
        "(not run) whenever a dependency is skipped, and the required check is "
        "unreachable again, just with the filter one hop further down"
    )


@pytest.fixture
def repo(tmp_path) -> Path:
    path = tmp_path / "repo"
    path.mkdir()
    _git(path, "init", "-q")
    (path / "README.md").write_text("placeholder\n")
    _commit(path, "init")
    return path


def test_the_filter_script_catches_a_file_that_moves_out_of_backend(repo):
    """Real-git oracle for the --no-renames fix (Critical Rule 73).

    A file moving out of backend/ into a path no filter covers must still
    mark `backend` changed -- backend/ lost a file. Default rename detection
    shows only the new path, which would hide exactly that.
    """
    (repo / "backend").mkdir()
    (repo / "backend" / "thing.py").write_text("line one\nline two\nline three\n")
    _commit(repo, "add")
    base = _head(repo)

    (repo / "docs").mkdir()
    _git(repo, "mv", "backend/thing.py", "docs/thing.py")
    (repo / "docs" / "thing.py").write_text("line one\nline two\nline three\nline four\n")
    _commit(repo, "move")

    outputs = _run_filter_script(repo, base, _head(repo))
    assert outputs["backend"] == "true", (
        "backend/thing.py moved out of backend/ -- that must count as a "
        f"backend change. Got outputs={outputs}"
    )


def test_the_filter_script_catches_a_non_ascii_backend_path(repo):
    """Real-git oracle for the core.quotePath=false fix (Critical Rule 73).

    git octal-quotes any path with a non-ASCII byte by default (e.g.
    `"backend/\\346\\227\\245....py"`), which the `backend/` pattern below
    would never match -- a change to a non-ASCII-named file would silently
    skip the backend job.
    """
    base = _head(repo)
    (repo / "backend").mkdir()
    (repo / "backend" / "日本語.py").write_text("a\n")
    _commit(repo, "add non-ascii backend file")

    outputs = _run_filter_script(repo, base, _head(repo))
    assert outputs["backend"] == "true", (
        "a non-ASCII-named file under backend/ must count as a backend "
        f"change. Got outputs={outputs}"
    )


def test_the_filter_script_runs_everything_when_the_base_is_unusable(repo):
    """Real-git oracle for the conservative-fallback fix (Critical Rule 73).

    A missing/zero base (first push to a branch, or `before` dropped by a
    force-push) must run every filtered job rather than silently guessing a
    parent and under-diffing.
    """
    outputs = _run_filter_script(repo, "0" * 40, _head(repo))
    assert outputs == {"backend": "true", "cli": "true", "pipelines": "true"}, outputs


def test_the_aggregator_treats_a_cancelled_dependency_as_a_failure(workflow):
    conditions = " ".join(step.get("if", "") for step in _aggregator(workflow)["steps"])
    assert "cancelled" in conditions, (
        f"{REQUIRED_CHECK!r} must fail when a dependency result is 'cancelled', not "
        "only 'failure' -- contains(needs.*.result, 'failure') alone passes a PR "
        "whose filtered job was cancelled. A step `name:` mentioning 'cancelled' "
        "does not count; it must be in a condition that actually runs."
    )


def test_the_check_can_see_a_filter_if_one_is_added():
    """Guard the guard -- Critical Rule 74.

    Both assertions above pass on an empty or malformed trigger block just as
    happily as on a correct one. This is the input they must reject.
    """
    poisoned = WORKFLOW.read_text().replace(
        "    branches: [development, main]\n",
        "    branches: [development, main]\n    paths:\n      - 'backend/**'\n",
        1,
    )
    assert poisoned != WORKFLOW.read_text(), "anchor line moved; fix this canary"
    with pytest.raises(AssertionError, match="unreachable"):
        test_pull_request_trigger_has_no_paths_filter(_load(poisoned))


def test_the_aggregator_canary_catches_a_missing_always():
    """Guard the guard -- Critical Rule 74.

    test_the_aggregator_runs_unconditionally_and_needs_the_filtered_jobs must
    reject an aggregator that lost `if: always()` -- that is the exact
    regression that made the required check unreachable in the first place,
    just one layer further down.
    """
    original = WORKFLOW.read_text()
    poisoned = original.replace("    if: always()\n", "", 1)
    assert poisoned != original, "anchor line moved; fix this canary"
    with pytest.raises(AssertionError, match="always"):
        test_the_aggregator_runs_unconditionally_and_needs_the_filtered_jobs(_load(poisoned))


def test_the_aggregator_canary_catches_a_missing_cancelled_check():
    """Guard the guard -- Critical Rule 74.

    test_the_aggregator_treats_a_cancelled_dependency_as_a_failure must reject
    an aggregator step that only checks for 'failure' -- that passes a PR
    whose filtered job was cancelled rather than failed.
    """
    original = WORKFLOW.read_text()
    poisoned = original.replace(
        "contains(needs.*.result, 'failure') || contains(needs.*.result, 'cancelled')",
        "contains(needs.*.result, 'failure')",
        1,
    )
    assert poisoned != original, "anchor line moved; fix this canary"
    with pytest.raises(AssertionError, match="cancelled"):
        test_the_aggregator_treats_a_cancelled_dependency_as_a_failure(_load(poisoned))
