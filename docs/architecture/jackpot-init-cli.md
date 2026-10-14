# `jackpot init` CLI — Architecture & Design Lockdown

> **Status:** Canonical — `jackpot init` design lockdown; implementation shipped as Phase B of P0e.
<!-- last_verified: 2026-10-11 -->
<!-- verified_by: backfill -->
<!-- verified_against: e70585b -->

**Source:** Chat working sessions 2026-05-01 plus Phase 22 review log items 9, 10, 11

---

## Purpose

`jackpot init` is JACKPOT's operator-bootstrap CLI. It turns a freshly-cloned `Midnight-Oil-Innovation/jackpot` monorepo into a configured, runnable JACKPOT deployment for one of the four install scenarios (A self-hosted commodity / B HPC / C single-org cloud / D CI test), with federation, multi-tenancy, and Indigenous data sovereignty layered on as runtime policy rather than as scenarios of their own.

The scenario letters below are the pre-consolidation set this document was written against (A laptop / B single-org cloud / C multi-lab agency / D hosted SaaS / E federation member / F CI test / T Tribal-sovereignty), `--scenario` no longer accepts them: `B-SCENARIO-TAXONOMY-SPLIT` landed the four-scenario registry, and a retired letter now produces an error naming its successor or the runtime setting that replaced it. See `docs/architecture.md` §3 and §22 for the canonical taxonomy and the sovereignty-as-runtime-policy model, `B-SCENARIO-TAXONOMY-SPLIT` for the consolidation itself, and ADR-0017 for the compose-profile axis — which **supersedes Decision 2's scenario-letter-keyed `profiles:` keys**. Profiles name service sets (`laptop`, `ci`), never scenarios and never operator categories, so there is no `COMPOSE_PROFILES=A,T`.

The CLI is **the only place** in JACKPOT where operator-specific values (host organization name, GCP project ID, OAuth client, scenario defaults, federation policy, etc.) are *learned*. Production code is operator-agnostic per Critical Rule 55; `jackpot init` learns operator values via prompts, GitHub vars detection, or scenario-default inference, and writes them into per-instance config files that production code reads at runtime.

---

## Locked decisions (2026-05-01)

The 9 architectural decisions below were resolved in chat working sessions before B.2 implementation began. Each constrains a chunk of code that can't be easily refactored later.

### 1. Instance directory location

**Decision:** Two distinct concepts in two distinct locations.

- **`instances/<name>/`** at the repo root for everything `jackpot init` writes (per-instance config, generated secrets, seed SQL, per-instance compose env vars).
- **`~/.cache/jackpot/`** for cross-instance state (CLI auth tokens, federation peer public keys received from other operators, downloaded reference data artifacts cached across instances).

**Rationale:** Repo-rooted instance dirs keep "git clone → jackpot init → docker compose up" simple — no absolute paths in compose contexts, no env-var gymnastics, no cross-checkout collision risk for users who maintain a single dev tree. XDG-style cache home holds the things that genuinely outlive any one instance.

**Implication for writers:** `ScenarioDefaults` model has both `instance_dir: Path` and `cross_instance_state_dir: Path` fields, populated at instantiation.

**Gitignore strategy:**

```
# instances/.gitignore
*
!.gitignore
!ci/
!ci/**
```

Everything is ignored except `instances/ci/` (per Decision 4, which is committed and pinned).

### 2. Compose mechanism

**Decision:** Single canonical `docker-compose.yml` with `profiles:` keys per service. `jackpot init` writes `COMPOSE_PROFILES` to `instances/<name>/.env.local`.

**Rationale:** Docker Compose profiles are the feature designed for exactly this. Per-scenario generated compose files would duplicate the service definitions 7 times and create N×M maintenance burden whenever a service config changes.

**Service-to-scenario matrix** (initial):

| Service | A self-hosted | B HPC | C cloud | D CI |
|---|---|---|---|---|
| postgres | ✓ | ✓ | – (Cloud SQL) | ✓ |
| api | ✓ | ✓ | ✓ | ✓ |
| ui | ✓ | ✓ | ✓ | – |
| minio | ✓ | – (institutional FS) | – (GCS) | ✓ |
| jupyter (BYOP) | ✓ | ✓ | ✓ | – |
| consent_workflow | – | – | – | – |
| federation_relay | – | – | – | – |
| pipelines_runner | ✓ | ✓ | ✓ | ✓ |

(Adjust during implementation as the actual service inventory crystallizes.)

**Implication for writers (revised by ADR-0017):** a profile name describes a *service set*, never a scenario or an audience, so the profile keys are `laptop` and `ci` — the only two sets that measurably differ — and B and C carry no profile at all, because their deploy paths (systemd units; Helm/Terraform) read no `COMPOSE_PROFILES` variable. `jackpot init` therefore omits the variable entirely for those two rather than writing the name of a profile nobody activates. The original form of this decision keyed `profiles:` on the scenario letter and had `jackpot init` emit a comma-separated list (`COMPOSE_PROFILES=A,T`); that collapsed the moment a letter was retired, and the letter-shaped profile names outlived the letters by five months. `consent_workflow` and `federation_relay` keep their "–" in every column above for the same reason the retired letters went: they are runtime configuration of some scenario, and neither service exists yet.

**Watch out for:** Compose profiles require docker-compose **v2.6+** (the `required: false` on `depends_on` entries — used to let cloud profiles resolve cleanly when minio isn't activated — landed in v2.6.0). Document the minimum version in the install prerequisites.

### 3. GitHub vars integration

**Decision:** Hybrid — detect when `gh` is installed and authed, slurp existing GitHub repo vars from `gh api repos/$REPO/actions/variables`, present each as `value found in GitHub: X — use this? [Y/n]`. Never auto-write. Never slurp secrets.

**Rationale:** Operators who have GitHub repo vars set up are the same ones running CI/CD against `Midnight-Oil-Innovation/jackpot` — they're not the laptop-only or air-gapped users. So `gh api` integration is a strict UX improvement for some ops and never invoked for others. Confirmation per-value protects against silent population of wrong values.

**Module:** `cli/jackpot/init/github_vars.py` with the detect+confirm loop. Falls through to typed-fresh prompts when `gh` is unavailable or unauthenticated.

**Hard constraint:** Secrets (OAuth client secrets, JWT signing keys, federation private keys) are NEVER slurped from `gh api`. GitHub's `gh api repos/X/actions/secrets` endpoint doesn't return values anyway (only names), so this is enforced by GitHub's security model — but be explicit in the prompt-pattern code that the only acceptable origins for secrets are: (a) freshly generated by `jackpot init`, or (b) typed by the operator at the prompt.

### 4. Commit `instances/ci/`

**Decision:** Commit `instances/ci/`. Hard rule (now Critical Rule 56): zero secrets, zero PII, zero real operator-specific values.

**Rationale:** CI is the only scenario where reproducibility matters more than flexibility. All other scenarios are real deployments with operator-specific values. Scenario D (the CI harness — registry letter F until ADR-0017) has no real operator — it's the synthetic test environment. Committing it gives a known-good "this exact set of values produces a green CI run" snapshot, doubles as living documentation of the CI scenario's defaults, and lets new contributors study the canonical CI config.

**The committed `instances/ci/`** uses synthetic-only values:

- `mock_user_email = "ci@example.org"`
- `host_organization_name = "CI Test Organization"`
- A randomly-generated-but-fixed JWT signing key (committed; CI is the only scenario where a known-fixed key is acceptable because there's no real auth to compromise)
- Synthetic seed data for the integration test fixtures
- `OAUTH_PROVIDER=mock` (no real OAuth)
- `STORAGE_BACKEND=minio_local` (no GCS, no AWS)
- `JACKPOT_DLP_ENABLED=false`
- No NCBI/GISAID submission, no federation

**CLI behavior:** `jackpot init` MUST refuse to overwrite `instances/ci/` files. Developers reproducing CI locally use a different name: `jackpot init --scenario D --instance-name ci-local` produces `instances/ci-local/` (gitignored) without touching the committed `instances/ci/`.

**Critical Rule 56** (added to CLAUDE.md 2026-05-01) formalizes the no-secrets-no-PII rule.

### 5. Federation keypair generation

**Decision:** Local ed25519 keypair generation for P0e. Document migration path to central CA in P1 or later. A sovereignty-policy deployment uses local-keypair regardless of what the broader network does — that is a property of the policy posture, not of a scenario letter.

**Rationale:** JACKPOT doesn't have a federation network yet. Federation is aspirational — there are no production peer instances to federate with. Building central-CA infrastructure now is premature optimization for a feature with zero users.

**P0e implementation** (`cli/jackpot/init/secrets.py`):

1. For every scenario except D (CI), generate an ed25519 keypair via `nacl.signing.SigningKey.generate()`. The gate used to whitelist the two federation-shaped letters; federation is runtime configuration of any install now, and an unused ed25519 key costs 64 bytes, so the only exclusion is the one scenario whose directory is committed (Critical Rule 56)
2. Public key written to `instances/<name>/secrets/federation_public_key.pem` (committable to private operator repos if desired)
3. Private key written to `instances/<name>/secrets/federation_private_key.pem` with 0600 perms (NEVER committed; the gitignore strategy in Decision 1 handles this)
4. Operator manually shares public keys with peers out-of-band (secure channel: encrypted email, in-person, signed message)
5. Each instance maintains a `federated_peers` table seeded with peer public keys
6. Federation messages signed with private key, verified with peer's known public key

**Federation protocol design** supports BOTH auth modes simultaneously:

```python
# Conceptual — actual schema lands in P0b
class FederatedPeer(Base):
    peer_id: UUID
    auth_mode: Literal["local_keypair", "ca_cert"]
    public_key: Optional[bytes]      # populated when auth_mode == "local_keypair"
    cert_pem: Optional[bytes]         # populated when auth_mode == "ca_cert"
    cert_revoked_at: Optional[datetime]  # populated by CA revocation events
    # ... other fields
```

This means an instance pinned to `local_keypair` mode for sovereignty reasons remains fully federatable with instances that adopted the CA. The peer relationship records which auth mode is used; both code paths execute as needed.

**Migration trigger** (recorded as B-FED-1 in todo.md): "Investigate central CA approach for federation peer authentication. Triggered when federation membership exceeds 5 instances OR when a peer revocation event becomes necessary. CA implementation deferred to P1 or P2."

### 6. Migration → seed data overwrite

**Decision:** Option (b). `jackpot init` generates `instances/<name>/seed.sql` for the operator to apply via `jackpot init bootstrap`.

**Rationale:** The right layering is Alembic owns schema (DDL, Critical Rule 2); seed scripts own initial data (DML); `jackpot init` owns operator-config (which seeds to apply, with what operator names). Option (a) — `jackpot init` directly UPDATEs the DB — couples the CLI to migration internals, breaks atomicity if interrupted, and violates the layering. Option (c) — leave examples in place for operator UI rename — fails for production deploys (operator forgets, ships with "Example Org") and doesn't update audit logs or historical references.

**Implementation** (`cli/jackpot/init/writers.py`):

```python
def write_seed_sql(scenario: ScenarioDefaults, instance_dir: Path) -> None:
    """Generate idempotent seed SQL for the operator to apply post-alembic."""
    seed_sql = textwrap.dedent(f"""
        -- Generated by `jackpot init` on {datetime.now(timezone.utc).isoformat()}
        -- Scenario: {scenario.name}
        -- Apply with: psql -f {instance_dir}/seed.sql
        --   or via:  jackpot init bootstrap

        UPDATE organizations
        SET name = '{scenario.host_organization_name}',
            display_name = '{scenario.host_organization_display_name}'
        WHERE name = 'Example Org';

        UPDATE labs
        SET name = '{scenario.host_lab_name}'
        WHERE name = 'Example Lab';

        -- ... etc
    """)
    (instance_dir / "seed.sql").write_text(seed_sql)
```

**`jackpot init bootstrap` orchestrates:**

```python
def bootstrap(instance_dir: Path) -> None:
    """Apply alembic migrations + seed.sql + run validation."""
    run("alembic", "upgrade", "head", env=instance_dir / ".env.local")
    run("psql", "-f", str(instance_dir / "seed.sql"))
    run("jackpot", "init", "validate", "--instance", instance_dir.name)
```

**Production scenario guard:** For scenarios B and C — Option C ("leave examples in place") is FORBIDDEN. The CLI refuses to bootstrap a production-ish scenario without operator names provided. Scenario A MAY proceed with a WARNING when the operator opts to keep examples.

### 7. Idempotency

**Decision:** `jackpot init` re-runs preserve secrets by default. Add `--regenerate-secrets` flag with per-secret confirmation prompts when the operator explicitly wants to regenerate.

**Rationale:** Secrets like JWT signing keys, federation private keys, and OAuth client secrets are not safe to silently regenerate. Doing so would invalidate live deployments. But operators do legitimately need to rotate secrets (after a compromise, periodic security policy, etc.), so the capability exists behind an explicit flag.

**Implementation** (`cli/jackpot/init/writers.py`):

```python
def is_secret_path(path: Path) -> bool:
    """Detect files that should never be silently overwritten."""
    return any(part == "secrets" for part in path.parts) or path.name in {
        "federation_private_key.pem",
        "jwt_signing_key.txt",
        "oauth_client_secret.txt",
    }

def write_with_idempotency_check(
    path: Path,
    content: str,
    *,
    regenerate_secrets: bool,
) -> None:
    if path.exists() and is_secret_path(path):
        if not regenerate_secrets:
            return  # silently preserve
        # Prompt before overwriting
        if not confirm(f"Regenerate {path}? Existing value will be lost."):
            return
    path.write_text(content)
```

**`reconfigure` subcommand** (subcommand 5 from the layout) handles "I want to add a new feature to my running instance without reinit" — it reads the existing `jackpot.toml`, computes a diff against current scenario defaults, and writes only the new/changed fields.

### 8. Scenario registry + detector location

**Decision:** Co-locate scenarios + detector under existing `schema/` workspace member. Both `jackpot_schema/` and `jackpot_scenarios/` become Python packages exposed via `schema/pyproject.toml`. Workspace members list stays at 3 (`backend`, `cli`, `schema`).

**Rationale:** uv workspace members each need their own `pyproject.toml`. Putting `jackpot_scenarios/` inside the existing `schema/` workspace member keeps the workspace structure simple while making scenarios available to backend, CLI, and CI workflows via `from jackpot_scenarios import ...`. If `jackpot_scenarios/` ever needs different dependencies than `jackpot_schema/` (e.g., scenarios need pynacl for keypair gen but schema doesn't), splitting them into separate workspace members later is the right move. For P0e, both are pure Python with pydantic only, so co-location is fine.

**Layout:**

```
schema/                              ← workspace member (one pyproject.toml)
├── pyproject.toml                   ← jackpot-schema package, exposes both subpackages
├── jackpot_schema/                  ← Python package: SCHEMA_YAML_PATH etc.
│   └── __init__.py
├── jackpot_scenarios/               ← Python package: scenarios + detector
│   ├── __init__.py
│   ├── scenarios.py                 ← ScenarioDefaults pydantic models for A–D
│   ├── detector.py                  ← question-asking logic, returns scenario id
│   └── versioning.py                ← jackpot.toml schema_version migration logic
└── tests/
```

**`schema/pyproject.toml` updates:**

```toml
[project]
name = "jackpot-schema"
# ... existing metadata ...
dependencies = [
    "pydantic>=2",
    "pyyaml",
    # nothing scenario-specific yet; add when scenarios.py imports anything new
]

[tool.setuptools.packages.find]
where = ["."]
include = ["jackpot_schema*", "jackpot_scenarios*"]
```

**Cross-consumer access:**

- Backend: `from jackpot_scenarios import ScenarioDefaults, Scenario`
- CLI: `from jackpot_scenarios.detector import detect`
- CI workflows: `jackpot init scenario-info D --json` (subprocess, returns JSON for non-Python consumers)

### 9. Versioning of scenario defaults

**Decision:** `schema_version` field in `jackpot.toml`. `jackpot init reconfigure` detects version delta and produces a migration plan.

**Rationale:** When JACKPOT 5.1 ships and the sovereignty-policy defaults change (new mandatory CARE Principle field, etc.), existing instances need a way to know they're on an older schema. Same pattern as `alembic upgrade` for the DB.

**`jackpot.toml` shape:**

```toml
[meta]
schema_version = "1.0"
created_at = "2026-05-15T08:32:00Z"
created_by_jackpot_version = "5.0.0"
last_reconfigured_at = "2026-05-15T08:32:00Z"

[scenario]
name = "T"
defaults = "tribal_sovereignty"

[operator]
host_organization_name = "Example Tribal Health Department"
# ... etc
```

**Reconfigure flow:**

```bash
jackpot init reconfigure --instance my-tribal-instance
# Output:
#   Detected jackpot.toml schema_version: 1.0
#   Current jackpot scenario schema_version: 1.2
#
#   Changes between 1.0 and 1.2:
#     ADDED:    care_principle_consent_workflow_required (default: true under sovereignty policy)
#     ADDED:    federation_peer_revocation_endpoint (default: null)
#     DEPRECATED: legacy_admin_email (replaced by audit_admin_email)
#
#   Apply these changes? [Y/n]
```

**`schema/jackpot_scenarios/versioning.py`** holds the version-to-version migration logic. Each scenario's `ScenarioDefaults` model gets a `_schema_version: ClassVar[str]` field. When reconfigure runs, it loads the existing values, applies the migration functions in order (1.0 → 1.1 → 1.2), and writes the result.

### Bonus — Federation gradual opt-in

**Decision:** `jackpot init reconfigure --enable-federation` adds federation to an existing instance without re-init.

**Rationale:** Scenarios B and C are typically not federation participants today, but might want to be eventually. Forcing a full re-init when an operator decides to federate is bad UX.

**Behavior:**

- Generates federation keypair if one doesn't exist
- Adds the relevant compose profile to `COMPOSE_PROFILES` env var
- Seeds the empty `federated_peers` table (operators add real peers via the admin UI later)
- Updates `jackpot.toml` `[scenario]` block to record the federation opt-in

Existing operator config is preserved; only the federation-specific fields are added.

---

## Subcommand layout

Final shape:

```
jackpot init detect                 # B-STLT-4: ask 4-5 questions, propose scenario
jackpot init configure              # generate instance dir + write all files (no DB changes)
jackpot init secrets                # generate JWT key + federation keypair
jackpot init bootstrap              # alembic upgrade head + apply seed.sql + sanity check
jackpot init validate               # health checks against running stack
jackpot init scenario-info <X>      # print canonical defaults for scenario X (--json for machine-readable)
```

**Status note:** `jackpot init reconfigure` is described in Decisions
6 + 7 + 9 + the bonus-federation section above. It is **deferred to
P0f**. The underlying capability — re-run configure preserving
operator hand-edits and secrets — is already reachable today via
`jackpot init configure --no-overwrite-non-secrets`. The named alias
+ `schema_version` migration plan land in P0f when there's a real
schema_version delta to migrate from. The default `jackpot init`
no-arg umbrella that chains detect → configure → bootstrap → validate
is also deferred to P0f; for now operators run each subcommand
explicitly.

---

## File output contract

For instance `<name>` of scenario `<S>`:

```
instances/<name>/
├── jackpot.toml                    # canonical instance config (committed for instances/ci/, gitignored otherwise)
├── .env.local                      # docker-compose env vars (COMPOSE_PROFILES, secrets references)
├── values.local.yaml               # Helm values overlay (used for Scenario C deploys — Helm is the cloud path)
├── seed.sql                        # idempotent SQL to apply after alembic upgrade head
├── secrets/                        # 0700 perms; gitignored except for ci/ where contents are synthetic-only
│   ├── federation_private_key.pem  # only for E + T scenarios; 0600
│   ├── federation_public_key.pem   # the public counterpart, 0644
│   ├── jwt_signing_key.txt         # 0600
│   └── oauth_client_secret.txt     # 0600 (only when auth_mode == "real_oauth")
└── README.md                       # auto-generated: what scenario this is, when it was created, how to bootstrap
```

---

## Cross-references

- `docs/CLAUDE.md` — Critical Rule 55 (operator-agnostic), Critical Rule 56 (instances/ci/ no-secrets)
- `docs/jackpot_cdc_dmi_stlt_overview.md` — Section 6 (sovereignty-policy defaults), Section 8 (TEC federation)
- `docs/governance/care-principles-and-tribal-data-sovereignty.md` — the behavioral requirements of the sovereignty policy posture
- `todo.md` — B-STLT-4 (scenario detector), B-FED-1 (deferred central-CA federation)
- `docs/learnings.md` — Phase 22 entry; that review's action items 9 (CLI Rule 55), 11 (inherited Rule 55) and 14 (spec drift) all closed in P0e

---

## Implementation phases

P0e Phase B from the kickoff prompt:

1. **B.1 — Design lockdown** (this document, COMPLETE 2026-05-01)
2. **B.2 — Implementation:**
   - `schema/jackpot_scenarios/` workspace setup (Decision 8)
   - `cli/jackpot/init/` command modules
   - Compose refactor with profiles (Decision 2)
   - `instances/.gitignore` + Critical Rule 56 enforcement (Decision 4)
3. **B.3 — Tests** — at least one end-to-end test per scenario, B-STLT-4 detector unit tests, idempotency re-run tests
4. **B.4 — Documentation** — install quickstart, deploy guides per scenario, README updates

---

## B.1 sanity-check findings — 2026-05-01

Pre-B.2 codebase audit against the locked design. Four minor inconsistencies found, none requiring redesign — all addressed at the appropriate B.2 step.

### F1 — `schema/pyproject.toml` build backend

**Decision 8 sample uses setuptools** (`[tool.setuptools.packages.find]`); current `schema/pyproject.toml` uses **hatchling** (`[tool.hatch.build.targets.wheel]`). The equivalent hatchling syntax for exposing both subpackages is:

```toml
[tool.hatch.build.targets.wheel]
packages = ["jackpot_schema", "jackpot_scenarios"]
include  = ["schema/**/*.yaml", "schema/**/*.json"]
```

**Resolution:** Use the hatchling form during B.2 step "schema/jackpot_scenarios/ workspace setup". No design change needed — Decision 8's intent is the same.

### F2 — `schema/pyproject.toml` dependencies

Current `schema/pyproject.toml` declares `dependencies = []`. `jackpot_scenarios/` will need pydantic v2 for the `ScenarioDefaults` models.

**Resolution:** Add `dependencies = ["pydantic>=2"]` during B.2 step. If `versioning.py` later needs `tomli`/`tomllib` for `jackpot.toml` parsing on Python <3.11, add it then; for now Python 3.11+ ships `tomllib` in stdlib (per `requires-python = ">=3.11"`). <!-- drift-ok: floor from requires-python, not the project's current interpreter -->


### F3 — Compose service inventory

Current `docker-compose.yml` has 5 services: `postgres`, `minio`, `minio_init`, `api`, `ui`. Decision 2's service-to-scenario matrix mentions 8: the existing 4 (treating `minio_init` as part of `minio`) plus `jupyter`, `consent_workflow`, `federation_relay`, `pipelines_runner`. The latter four don't exist yet and are aspirational (consent_workflow gated on P0b sovereignty schema; federation_relay gated on an install actually having peers; jupyter is BYOP, P0f).

**Resolution:** During B.2 compose refactor, add `profiles:` keys to the 5 existing services only. The matrix in Decision 2 stays as future-state documentation; a comment in the compose file points to it. When the deferred services land, they get profiles at that time.

### F4 — Operator config knobs in `backend/config.py` not yet covered by `ScenarioDefaults`

Audited current `backend/backend/config.py` (32 fields) against the `ScenarioDefaults` sketch in the original design doc. Most are covered or implied. Two classes of fields warrant explicit handling:

**Secrets (must flow through `secrets/`, not `.env.local`):**
- `ncbi_api_key` — operator-supplied API key
- `jackpot_api_token` — service-to-service auth token
- `google_oauth_client_secret` — already implicitly secret per Decision 5

**Bucket names (scenario-defaulted, operator-overridable):**
- `storage_bucket_sequences`, `storage_bucket_raw`, `storage_bucket_staging`, `storage_bucket_datasets`, `storage_bucket_submissions`, `work_bucket`, `results_bucket` — 7 buckets total; defaults like `jackpot-staging-sequences` work for any operator but operators with naming-policy restrictions (e.g., org-prefix mandates) need to override.

**Resolution:** Add a `secrets:` block to `ScenarioDefaults` listing fields that route through `instances/<name>/secrets/` rather than `.env.local`. Add a `buckets:` sub-block (or a flat `bucket_*_name` set of fields) for the 7 bucket names so operators can override at install time.

### F5 — Gitignore compatibility (no finding)

Verified the existing root `.gitignore` doesn't conflict with the proposed `instances/.gitignore` from Decision 1. The root rule `*.env.local` would also block `instances/<name>/.env.local` (belt-and-suspenders). The per-directory `instances/.gitignore` adds the correct scoping for the rest. No changes needed to the root `.gitignore` for B.2.

### Net assessment

All 4 findings are implementation-time concerns. No Decision needs revision. B.2 proceeds.
