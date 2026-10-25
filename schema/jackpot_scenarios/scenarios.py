"""
ScenarioDefaults — Pydantic model for the install-time config of a JACKPOT
deployment. One instance per scenario (A, B, C, D — ADR-0002); the
`jackpot init` CLI selects one and writes its values into instances/<name>/.

Every field here answers "what infrastructure is this?". Nothing else
belongs: federation, multi-org tenancy and CARE/sovereignty are runtime
policy applied to whichever shape an operator installed, which is why
B-SCENARIO-TAXONOMY-SPLIT (ADR-0017) deleted the old D (hosted multi-tenant
SaaS), E (federation member) and T (Tribal sovereignty) outright.

The letter D survives but does not mean what it used to: it is the CI test
harness now, which was registry F. So `RETIRED_SCENARIO_CODES` holds E, F and
T — F because its successor is a letter in use, E and T because they became
runtime configuration with no successor letter at all. A stale
`--scenario D` is the one retired spelling that cannot error: it resolves,
to a different scenario than the operator meant, which is the collision
ADR-0017 "Letters" exists to record.

The defaults are the most-restrictive-safe choice for each scenario:
- Cloud (C) defaults to OAuth + DLP + object storage + 2 replicas
- HPC (B) defaults to OAuth + institutional filesystem + Slurm + Apptainer,
  no compose profile
- CI (D) defaults to mock auth + filesystem storage + scheduler off
- Self-hosted commodity (A) is the least restrictive — it spans a single
  laptop through an agency datacenter, where scale is `replica_count`

Operators override defaults via `jackpot init` prompts. Any field listed
in `secret_field_names` flows through instances/<name>/secrets/ (0600
perms, gitignored) rather than .env.local.
"""

from __future__ import annotations

from enum import StrEnum
from typing import ClassVar, Literal

from pydantic import BaseModel, ConfigDict, Field

# Schema version of the ScenarioDefaults model itself. Bumped when the
# field set changes in a way `jackpot init reconfigure` needs to migrate.
# Decision 9 in the design lockdown.
CURRENT_SCHEMA_VERSION = "1.0"


# Four install-time infrastructure shapes. Federation, multi-org tenancy and
# CARE/sovereignty are NOT scenarios — architecture.md 3.6: "scenarios
# describe install-time infrastructure configurations; everything else is
# runtime policy". They were registry D, E and T until 2026-09-03; see
# B-SCENARIO-TAXONOMY-SPLIT.
ScenarioCode = Literal["A", "B", "C", "D"]
# Which docker-compose service set starts. Two members, because only two
# service sets differ: `laptop` (postgres, api, ui, minio) and `ci` (same
# minus the ui). `single-org`, `multi-tenant` and `tribal` all named one
# third set, and every scenario holding it was a cloud install — which
# deploys through Helm/Terraform and reads no COMPOSE_PROFILES. ADR-0017.
ComposeProfile = Literal["laptop", "ci"]
StorageBackend = Literal["local", "minio", "gcs", "s3"]


# Spelled lower-case like the other members; the backend vocabulary in
# `execution_profiles.executor_type` is the same word upper-cased (SLURM,
# GCP_BATCH), and `.upper()` is the whole mapping.
#
# An enum, unlike the Literals around it, so a member can be named
# (`PipelineExecutor.slurm`). `ScenarioDefaults` sets `use_enum_values`, so
# the stored field is the plain string: `.env.local`, TOML, JSON and the
# backend never see an enum member.
class PipelineExecutor(StrEnum):
    local = "local"
    slurm = "slurm"
    gcp_batch = "gcp_batch"
    aws_batch = "aws_batch"
    k8s_jobs = "k8s_jobs"


# Mirrors `execution_profiles.container_engine` (ContainerEngineEnum in
# backend/models_generated.py) spelling for spelling — one vocabulary, not
# a second one that needs translating.
ContainerEngine = Literal["DOCKER", "APPTAINER", "SINGULARITY", "NONE"]
AuthMethod = Literal["mock", "oauth", "sso"]


# Names of fields that hold or generate SECRET values. These flow through
# instances/<name>/secrets/ (with 0600 perms) rather than .env.local.
# Per Decision 5 + Decision 7: secrets are NEVER slurped from `gh api`
# and are preserved by default on rerun unless --regenerate-secrets is
# explicitly passed.
SECRET_FIELD_NAMES: frozenset[str] = frozenset(
    {
        "secret_key",
        "google_oauth_client_secret",
        "ncbi_api_key",
        "jackpot_api_token",
        "federation_private_key",
    }
)


class ScenarioDefaults(BaseModel):
    """The install-time config defaults for one scenario.

    Every field has a default that's safe for the named scenario. Operators
    override by typing different values at the `jackpot init` prompts;
    overrides land in instances/<name>/jackpot.toml's `[operator]` block.
    """

    # `validate_default` so the "local" default is stored as the string too,
    # not as the enum member that `use_enum_values` would otherwise leave.
    model_config = ConfigDict(
        frozen=True, extra="forbid", use_enum_values=True, validate_default=True
    )

    # — Identity (required at install time, no scenario default; B.2.3
    #   `configure` prompts for these) —
    host_organization_name: str = Field(
        default="",
        description=(
            "The deploying operator's display name. Required for all "
            "real deploys; defaults to placeholder for laptop / CI."
        ),
    )
    host_organization_email: str = Field(
        default="",
        description="The operator's contact email for audit-log attribution.",
    )
    deployment_url: str = Field(
        default="",
        description=(
            "The public-facing URL of the JACKPOT API "
            "(e.g. https://api.your-jackpot-instance.org). "
            "Empty for laptop / CI."
        ),
    )
    cors_origins: list[str] = Field(
        default_factory=list,
        description="Whitelist of frontend origins the API will accept CORS from.",
    )

    # — Backend behaviour —
    dlp_enabled: bool = False
    """Cloud DLP scanner runs on every metadata write."""

    scheduler_enabled: bool = True
    """Background APScheduler jobs (scrubber queue, access-request expiry)."""

    # — Compose / Helm shape —
    compose_profile: ComposeProfile | None = "laptop"
    """Which compose services run (Decision 2: docker-compose `profiles:`
    keys map to this). None when the deploy path is not compose at all —
    B installs systemd units, C deploys through Helm."""

    replica_count: int = 1
    """Number of API pod replicas (Helm chart only; ignored for laptop)."""

    storage_backend: StorageBackend = "local"
    """Object-storage flavour the backend talks to."""

    local_storage_root: str | None = None
    """Absolute mount path the `local` storage backend writes under
    (`LOCAL_STORAGE_ROOT`). Only meaningful when `storage_backend` is
    `local`; None lets `jackpot init` fall back to its own default. B
    sets it because its storage is a mounted institutional filesystem,
    which `storage_backend` — an enum of backend kinds — cannot spell."""

    pipeline_executor: PipelineExecutor = PipelineExecutor.local
    """Where Nextflow runs."""

    container_engine: ContainerEngine | None = None
    """Container runtime the install is built around. None means the
    scenario does not fix one (A takes whichever the operator's host
    has). B fixes APPTAINER because cluster policy forbids the
    alternative."""

    # — Auth shape —
    auth_method: AuthMethod = "mock"
    """Which authenticator the install uses.

    There is deliberately no `oauth_provider` companion. It existed until
    B-SCENARIO-TAXONOMY-SPLIT and named an IdP (`okta`, `auth0`) that no
    code could reach: `backend/config.py` declares `google_oauth_client_id`
    and `google_oauth_redirect_url`, and `backend/auth/oauth.py` is the only
    implementation. A field whose value nothing can act on reads as
    multi-IdP support and is not (ADR-0017). Adding a second IdP brings the
    field back, next to the code that branches on it.
    """

    # — Buckets (operator-overridable; defaults follow `jackpot-<env>-*`
    #   convention) —
    bucket_sequences: str = "jackpot-sequences"
    bucket_raw: str = "jackpot-raw"
    bucket_staging: str = "jackpot-staging"
    bucket_datasets: str = "jackpot-datasets"
    bucket_submissions: str = "jackpot-submissions"
    bucket_work: str = "jackpot-work"
    bucket_results: str = "jackpot-results"

    # — Rate limiting (sane defaults; see backend.config.Settings for the
    #   live values) —
    rate_limit_enabled: bool = True
    rate_limit_auth: str = "5/minute"
    rate_limit_ingest: str = "60/minute"

    # — Class-level metadata used by versioning + the registry —
    schema_version: ClassVar[str] = CURRENT_SCHEMA_VERSION

    @property
    def secret_field_names(self) -> frozenset[str]:
        """Field names whose values must flow through instances/<name>/secrets/.

        Static for now (defined at module level); a future ScenarioDefaults
        subclass could extend it if a scenario adds scenario-specific
        secrets (e.g. a scenario-specific signing key)."""
        return SECRET_FIELD_NAMES


class Scenario(BaseModel):
    """A named install scenario — couples the code (A/B/C/D) with
    its default ScenarioDefaults and a human-readable name + description.
    The detector returns one of these."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    code: ScenarioCode
    name: str
    description: str
    defaults: ScenarioDefaults


# ── Four-scenario registry (ADR-0002) ───────────────────────────────────

SCENARIO_A = Scenario(
    code="A",
    name="Self-hosted commodity infrastructure",
    description=(
        "Standard servers, not HPC and not managed Kubernetes. Spans a "
        "single bioinformatician on a laptop through an agency datacenter "
        "running JACKPOT across several Linux servers — scale is a replica "
        "setting, not a different scenario (architecture.md 3.2)."
    ),
    defaults=ScenarioDefaults(
        host_organization_name="Local Dev Lab",
        host_organization_email="dev@example.org",
        deployment_url="http://localhost:8000",
        cors_origins=["http://localhost:8501"],
        compose_profile="laptop",
        replica_count=1,
        storage_backend="minio",
        pipeline_executor=PipelineExecutor.local,
        auth_method="mock",
        scheduler_enabled=True,
    ),
)

SCENARIO_B = Scenario(
    code="B",
    name="HPC cluster",
    description=(
        "University or institutional HPC. Apptainer is the container "
        "runtime — forced by cluster policy, not a preference "
        "(architecture.md 3.1) — storage is institutional Lustre/GPFS "
        "mounted as a filesystem path rather than object storage, execution "
        "is Slurm (PBS through an execution profile), and services run as "
        "systemd units. Operated by an RC team, on the institution's own "
        "Postgres and its own backup schedule."
    ),
    defaults=ScenarioDefaults(
        host_organization_name="Research Computing",
        host_organization_email="rc@example.org",
        deployment_url="http://localhost:8000",
        cors_origins=["http://localhost:8501"],
        # No compose profile: an HPC install runs systemd units, and a
        # cluster that forces Apptainer is not running docker-compose.
        compose_profile=None,
        replica_count=1,
        # Institutional parallel filesystem, mounted. Not object storage:
        # an HPC operator has Lustre or GPFS and no S3 endpoint. `local` is
        # the backend kind that reads a mount; the path is `local_storage_root`.
        # A placeholder mount point — the operator edits it to wherever the
        # RC team provisioned their allocation.
        storage_backend="local",
        local_storage_root="/mnt/jackpot-data",
        # Slurm because dispatching to the cluster is the point of this
        # install. Run time stays per-run through execution_profiles
        # (Critical Rule 59); this is only what `jackpot init` seeds.
        pipeline_executor=PipelineExecutor.slurm,
        container_engine="APPTAINER",
        auth_method="oauth",
        scheduler_enabled=True,
    ),
)

SCENARIO_C = Scenario(
    code="C",
    name="Single-organisation cloud",
    description=(
        "Cloud-native Kubernetes (GKE/EKS/AKS) run by an org's IT or cloud "
        "operations team. Object storage, cloud IdP, and managed Postgres "
        "with point-in-time recovery — provisioned by Terraform, which owns "
        "the engine and retention settings rather than this registry. "
        "Multi-org tenancy is a runtime configuration of this scenario, not "
        "a separate one (architecture.md 3.6)."
    ),
    defaults=ScenarioDefaults(
        host_organization_name="Example Organization",
        host_organization_email="admin@example.org",
        deployment_url="https://jackpot.example.org",
        cors_origins=["https://jackpot.example.org"],
        # No compose profile: Helm and Terraform deploy this, and neither
        # reads COMPOSE_PROFILES. Scale is `replica_count`, below.
        compose_profile=None,
        replica_count=2,
        storage_backend="gcs",
        pipeline_executor=PipelineExecutor.gcp_batch,
        auth_method="oauth",
        dlp_enabled=True,
        scheduler_enabled=True,
    ),
)

SCENARIO_D = Scenario(
    code="D",
    name="CI / e2e test harness",
    description=(
        "Not an operator-facing install: configuration is generated "
        "programmatically by the test harness rather than through the "
        "interactive jackpot init flow (architecture.md 3.5). Local "
        "containers, filesystem storage, mock auth, no cloud dependency."
    ),
    defaults=ScenarioDefaults(
        host_organization_name="CI Test Organization",
        host_organization_email="ci@example.org",
        deployment_url="http://localhost:8000",
        cors_origins=["http://localhost:8501"],
        compose_profile="ci",
        replica_count=1,
        storage_backend="local",
        pipeline_executor=PipelineExecutor.local,
        auth_method="mock",
        # No scheduler, no DLP: the harness drives jobs itself.
        scheduler_enabled=False,
        dlp_enabled=False,
    ),
)


#: What the pre-2026-09-03 letters became. No compatibility shim — per
#: access_model.md 10 there is no installed base — but the retired letters
#: are still in committed docs and in instances/ci/README.md, so a person
#: who types one deserves the answer rather than "unknown scenario".
RETIRED_SCENARIO_CODES: dict[str, str] = {
    "E": (
        "E (Federation member) is not a scenario. Federation services ship in "
        "every install; a peer goes live when its `federated_instances` row "
        "sets `federation_enabled` (written directly today — "
        "B-FEDERATION-PEERS-CLI). "
        "Install the infrastructure shape that matches you (A, B or C)."
    ),
    "F": "F (CI test harness) is now D.",
    "T": (
        "T (Tribal sovereignty) is not a scenario. CARE enforcement, "
        "deletion-on-request and consent workflow are runtime policy on any "
        "scenario — usually A. See architecture.md 22."
    ),
}


def retired_code_hint(code: str) -> str | None:
    """Explain a retired scenario letter, or None if it was never one."""
    return RETIRED_SCENARIO_CODES.get(code.strip().upper())


ALL_SCENARIOS: tuple[Scenario, ...] = (
    SCENARIO_A,
    SCENARIO_B,
    SCENARIO_C,
    SCENARIO_D,
)


SCENARIO_REGISTRY: dict[ScenarioCode, Scenario] = {s.code: s for s in ALL_SCENARIOS}


def get_scenario(code: str) -> Scenario:
    """Look up a scenario by code (`A`, `B`, `C` or `D`).

    Raises KeyError on unknown code. Codes are upper-case single letters.
    """
    code_upper = code.strip().upper()
    if code_upper not in SCENARIO_REGISTRY:
        valid = ", ".join(sorted(SCENARIO_REGISTRY))
        message = f"Unknown scenario {code!r}. Valid codes: {valid}"
        hint = retired_code_hint(code_upper)
        if hint:
            message = f"{message}. {hint}"
        raise KeyError(message)
    return SCENARIO_REGISTRY[code_upper]  # type: ignore[index]
