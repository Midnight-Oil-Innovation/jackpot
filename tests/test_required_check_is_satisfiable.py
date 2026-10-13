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

from pathlib import Path

import pytest
import yaml

WORKFLOW = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "test.yml"
REQUIRED_CHECK = "Backend + workspace tests"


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
