"""`jackpot init` and the deploy path must name this deployment's JWT identity.

`backend/config.py` defaults `jwt_issuer` and `jwt_audience` to
`DEV_JWT_ISSUER`/`DEV_JWT_AUDIENCE` and `validate_for_production` refuses to
boot on them for any `ENV` but local — tests/test_jwt_hardening.py covers that
refusal. Nothing covered the other half: that anything generating a deployment's
config actually sets them. It did not, so every non-local deployment the repo
knows how to produce — scenario C's `ENV=gcp`, the Helm chart, the staging env
example — was one `helm upgrade` away from a pod that exits on boot.

Guard tests here carry a canary per Critical Rule 74: each one also asserts the
neighbouring key it scans for, so a renamed section or a restructured file fails
loudly instead of passing vacuously.
"""

from __future__ import annotations

import os
import pathlib
import shutil
import subprocess

import pytest
import yaml
from jackpot.init.writers import render_env_local, render_values_local_yaml
from jackpot_scenarios.scenarios import SCENARIO_REGISTRY

from backend.config import DEV_JWT_AUDIENCE, DEV_JWT_ISSUER, Settings

REPO = pathlib.Path(__file__).resolve().parents[1]
CODES = ["A", "B", "C", "D"]
JWT_KEYS = ["JWT_ISSUER", "JWT_AUDIENCE"]


def generated_env(code: str) -> dict[str, str]:
    """The `.env.local` `jackpot init configure` writes, as a dict."""
    text = render_env_local(
        scenario=SCENARIO_REGISTRY[code],
        operator_overrides={},
        instance_dir=pathlib.Path("my-instance"),
    )
    return dict(
        line.split("=", 1)
        for line in text.splitlines()
        if "=" in line and not line.lstrip().startswith("#")
    )


def generated_helm_env(code: str) -> dict[str, str]:
    """The `env:` block of the `values.local.yaml` overlay init writes, which is
    what scenario C's `helm upgrade --values` actually deploys."""
    text = render_values_local_yaml(
        scenario=SCENARIO_REGISTRY[code],
        operator_overrides={},
    )
    return yaml.safe_load(text)["env"]


@pytest.fixture(scope="module")
def helm() -> str:
    """A missing helm is a skip on a laptop and a failure in CI -- the chart
    guard is the only thing standing between a forgotten value and a
    crashlooping pod, so CI may not pass by not looking (Critical Rule 74)."""
    path = shutil.which("helm")
    if path is None:
        if os.environ.get("CI"):
            pytest.fail("helm is missing on this runner, so the chart guard went unverified")
        pytest.skip("helm not installed")
    return path


def test_a_fresh_scenario_a_init_boots(monkeypatch):
    """The whole generated environment, through the real Settings loader."""
    env = generated_env("A")
    assert env["ENV"] == "local", "scenario A is the laptop/commodity case"
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    Settings().validate_for_production()


@pytest.mark.parametrize("code", CODES)
def test_every_scenario_names_its_own_jwt_identity(code: str):
    env = generated_env(code)
    assert env["JWT_ISSUER"] not in ("", DEV_JWT_ISSUER)
    assert env["JWT_AUDIENCE"] not in ("", DEV_JWT_AUDIENCE)


@pytest.mark.parametrize("code", CODES)
def test_every_scenario_names_its_identity_in_the_helm_overlay(code: str):
    """`values.local.yaml` is a second producer of the same deployment: the
    chart fails to render without these, so an overlay missing them is a
    scenario C deploy that never starts."""
    env = generated_helm_env(code)
    assert env["JACKPOT_API_URL"], "canary: the overlay's env block moved"
    for key in JWT_KEYS:
        assert env[key] not in ("", DEV_JWT_ISSUER, DEV_JWT_AUDIENCE)


@pytest.mark.parametrize("code", CODES)
def test_a_generated_config_boots_once_deployed(code: str):
    """Scenario C resolves to `ENV=gcp`, and B or D can be deployed with any
    non-local ENV. The placeholder check fires for all of them."""
    env = generated_env(code)
    Settings(
        env="prod",
        jwt_issuer=env["JWT_ISSUER"],
        jwt_audience=env["JWT_AUDIENCE"],
    ).validate_for_production()


def test_the_placeholder_identity_still_blocks_a_deployed_boot():
    """The other half of the pair above: the generated values are only worth
    generating while config.py still refuses the DEV_* ones."""
    with pytest.raises(RuntimeError, match="jwt_issuer"):
        Settings(
            env="prod",
            jwt_issuer=DEV_JWT_ISSUER,
            jwt_audience=DEV_JWT_AUDIENCE,
        ).validate_for_production()


def test_the_staging_deploy_passes_both_to_helm():
    """Operator-specific values reach the chart through `--set` only (Critical
    Rule 55), so a value absent there is absent from the deployment. The scan is
    narrowed to the `helm upgrade` invocation -- a `--set` that drifted into a
    comment or another step would not reach the chart."""
    text = (REPO / ".github/workflows/deploy-staging.yml").read_text()
    _, _, after = text.partition("helm upgrade --install")
    command, _, _ = after.partition("--wait")
    assert "--set env.JACKPOT_API_URL=" in command, "canary: the helm upgrade step moved"
    for key in JWT_KEYS:
        assert f"--set env.{key}=" in command


def test_the_production_runbook_names_both():
    """Production's values file is operator-created and untracked, so the only
    place the requirement can live is the runbook."""
    text = (REPO / "docs/deploy/production-deploy.md").read_text()
    assert "values-production.yaml" in text, "canary: the runbook's values section moved"
    for key in JWT_KEYS:
        assert f"env.{key}" in text


def test_the_staging_env_example_sets_both():
    text = (REPO / "deploy/docs/.env.staging.example").read_text()
    assert "\nJACKPOT_API_URL=" in text, "canary: the example's keys moved"
    for key in JWT_KEYS:
        assert f"\n{key}=" in text


@pytest.mark.parametrize("missing", JWT_KEYS)
def test_the_chart_refuses_to_render_without_the_jwt_identity(helm: str, missing: str):
    """An operator values file that forgets either one should fail at
    `helm upgrade`, not as a pod that boots, exits, and backs off. Each key is
    dropped on its own so a guard that stops covering one of them fails here."""
    chart = REPO / "deploy/helm/jackpot-api"

    def render(keys: list[str]) -> subprocess.CompletedProcess[str]:
        sets = [arg for key in keys for arg in ("--set", f"env.{key}=https://api.example.org")]
        return subprocess.run(
            [helm, "template", "t", str(chart), *sets],
            capture_output=True,
            text=True,
        )

    proc = render([key for key in JWT_KEYS if key != missing])
    assert proc.returncode != 0
    assert missing in proc.stderr
    ok = render(JWT_KEYS)
    assert ok.returncode == 0, ok.stderr
