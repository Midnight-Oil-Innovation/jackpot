> **Status:** Canonical — architectural decision record.
<!-- last_verified: 2026-10-11 -->
<!-- verified_by: backfill -->
<!-- verified_against: f10e83b -->

# Compose profiles name infrastructure, not operators

ADR-0002 settled how many install scenarios exist: four (A self-hosted
commodity, B HPC, C single-org cloud, D CI test), with federation,
multi-tenancy and Indigenous data sovereignty as runtime configurations
applied to one of them. `schema/jackpot_scenarios/scenarios.py` was not
changed to match for five months, and shipped seven (A–F plus T). Both
sides were mechanized and each enforced the opposite answer:
`scripts/check_docs.py` denylists the phrase "seven install scenarios" <!-- drift-ok -->,
while
`schema/tests/test_scenarios.py::test_seven_scenarios_present` asserted
`len(ALL_SCENARIOS) == 7`. `B-SCENARIO-TAXONOMY-SPLIT` landed the registry
side; that test was replaced rather than amended, and the per-axis guards
below are what hold the two in agreement now.

Resolving that is `B-SCENARIO-TAXONOMY-SPLIT`. This ADR settles the question
the split cannot answer by itself: the registry carries a second enumeration,
`ComposeProfile`, whose five names are not install scenarios, were never
decided anywhere, and include one — `tribal` — that names a category of
operator.

## Decision

Four axes, orthogonal. Each has exactly one home, and nothing is a scenario
unless the infrastructure differs.

| Axis | Answers | Values | Lives in |
|---|---|---|---|
| Install scenario | What infrastructure is this? | A, B, C, D | ADR-0002, `architecture.md` §3, `ScenarioCode` |
| Compose profile | Which `docker-compose.yml` services start? | `laptop`, `ci`, or none | `docker-compose.yml`, `ComposeProfile` |
| Operator identity | Who is running it? | state, tribal, local, territorial | `docs/deploy/stlt/` — docs only, zero code |
| Policy posture | What governance does it enforce? | a policy preset (`care` was approved 2026-10-11 and then re-gated on measurement — `B-SOVEREIGNTY-POLICY-PRESET`), or defaults | ADR-0006, `architecture.md` §22 |

A compose profile is added **when a service set differs** — never because a
category of operator differs.

> **Amended by ADR-0027** (`docs/adr/0027-parapet-support-is-an-optional-extra.md`,
> 2026-12-30), which adds a fifth axis: optional extra, answering which optional
> backend set is installed. ADR-0026 settles how policy presets are named.

## Why two profiles

`docker-compose.yml` gates five services on five profile names. The names
resolve to three distinct service sets:

| Services started | Profile names claiming it |
|---|---|
| postgres, api, ui, minio, minio_init | `laptop` |
| postgres, api, ui | `single-org`, `multi-tenant`, `tribal` |
| postgres, api, minio, minio_init | `ci` |

So three sets, five names, and the three names sharing the middle row are held
by exactly these registry entries: B and C and E (`single-org`), D
(`multi-tenant`), T (`tribal`). Every one of them is a cloud deployment —
`storage_backend: gcs`, `database_engine: cloud-sql`, `pipeline_executor:
gcp_batch` — or an entry this taxonomy retires. A cloud install deploys
through Helm and Terraform, which read no `COMPOSE_PROFILES` variable. The
middle row's whole purpose was to describe a stack whose Postgres and object
storage are managed services, which is the same thing as not running compose
at all; activating it would start a Postgres container the application is
configured not to use.

Two profiles survive, and they are the two that measurably differ: `laptop`
(everything, including container-local MinIO) and `ci` (same, minus the UI).
`compose_profile` becomes `ComposeProfile | None`, and B and C carry `None` —
their deploy path is not compose, and saying so in the type is better than
naming a profile nobody activates.

## Why `tribal` is deleted rather than renamed to `stlt`

STLT — state, tribal, local, territorial — is the right acronym for the
operator axis. It is CDC-standard usage (OSTLTS, the North Star
Architecture), it is already expanded in `docs/governance_alignment.md`, and
`docs/deploy/stlt/` already carries five operator guides under it.

That is the point: the operator axis already has a home, and it is a
documentation axis. Ask what services an `stlt` profile would start and there
is no answer that depends on STLT: a Tribal epidemiology center on a single
server starts what `laptop` starts, the same center on GKE starts nothing
through compose at all. The service set is decided by the install scenario,
one axis over. A profile named for an audience would have to pick one of
those sets and be wrong for the other half of its own audience. What actually
differs between a Tribal Nation health department and a university lab on the
same infrastructure is which policy preset is applied and which guide they
followed — the other two axes.

The same argument retires Scenario T. Its nine field deltas against the
cloud baseline were three CARE policy flags and six "self-hosted, not cloud"
values — a policy posture plus Scenario A, which is exactly what ADR-0006
concluded when it superseded T, four months after T was written.

## Letters

The `D` letter collides: ADR-0002's D is the CI test scenario, the registry's
D is hosted multi-tenant SaaS. Retirement mapping, by measured field delta:

| ADR scenario | From registry | Note |
|---|---|---|
| A self-hosted commodity | A | Scaling up a self-hosted install is `replica_count`, not a new scenario |
| B HPC | — | Had no registry predecessor; added by `B-SCENARIO-B-HPC` as `PipelineExecutor` `slurm` plus `ScenarioDefaults.container_engine` and `local_storage_root` |
| C single-org cloud | B, C | They differ in two fields — `replica_count` and backup retention. Agency scale is a setting |
| D CI test | F | |
| deleted | D, E, T | Hosted SaaS, multi-agency federation, and sovereignty are runtime configuration per ADR-0002 |

No alias shim maps a retired letter to a surviving one. Per
`access_model.md` §10 JACKPOT is pre-production with no installed base, so a
shim would exist only to keep a stale `jackpot init --scenario T` <!-- drift-ok -->
working, and
the cost of that is a second taxonomy to read. `get_scenario()` raises
`KeyError` listing the valid codes; the retired letters are named in this
table and nowhere in code.

## Consequences

- `ScenarioCode` becomes `Literal["A", "B", "C", "D"]` and the registry holds
  four entries. `test_seven_scenarios_present` is replaced, not amended.
- Three guards land with the refactor, because every claim in this ADR is one
  a future edit can silently falsify (Critical Rule 74): `ComposeProfile`
  members must equal the profile keys `docker-compose.yml` actually uses;
  every `ScenarioDefaults` field must have a reader outside `schema/tests/`;
  `ScenarioCode` members must equal `SCENARIO_REGISTRY` keys.
- `detector.py::_infer_code` loses its `operator_type == "t"` branch. Operator
  type still drives which STLT guide and which policy preset `jackpot init`
  recommends — it stops choosing a scenario.
- The CARE fields are **deleted with T**, not moved into the preset. That
  reverses this ADR's original sequencing, on the 2026-10-11 Go: measured
  against the preset's own gate, none of the four fields names a module that
  reads it, and two of them — `auto_publish_to_insdc` and
  `consent_workflow_enabled` — have no feature to read them at all. T is not
  the only home for the policy defaults either, since
  `B-CARE-CLAIMS-RECONCILE` re-keyed the governance defaults table off
  scenario letters onto policy toggles. So T is deletable now;
  `B-SOVEREIGNTY-POLICY-PRESET` carries the per-field measurement and waits
  on a primitive with real enforcement (`B-CARE-NO-AUTO-PUBLISH`).

The second guard is the one worth keeping, and running it by hand on
2026-10-11 is what reversed the sequencing above. `ScenarioDefaults` declares
four CARE fields, and `auto_publish_to_insdc`, `care_principles_enforced` and
`consent_workflow_enabled` have no reader anywhere outside the test that
asserts T sets them. A field whose only consumer is an assertion that it
exists is a claim that something enforces it, and that is how Scenario T
survived its own retirement by five months.

Two details decide whether that guard can fire at all. It flags **seven**
fields, not three — `database_engine`, `database_pitr_enabled`,
`database_backup_retention_days` and `federation_peers` are unread too, being
cloud infrastructure Terraform provisions rather than enforcement claims, so
their disposition is per field: into `values.local.yaml`, or deleted. All seven
were deleted, and the reason differs by field, so here it is per field rather
than as one sweep:

| Field | Why deleted rather than moved |
|---|---|
| `auto_publish_to_insdc` | No feature reads it. There is nothing to publish automatically, so the field asserts a guarantee no code offers. `B-CARE-NO-AUTO-PUBLISH` builds the primitive |
| `care_principles_enforced` | A boolean standing in for the whole of ADR-0006. Nothing branches on it; the governance defaults it implied are the policy toggles `B-CARE-CLAIMS-RECONCILE` re-keyed the table onto |
| `consent_workflow_enabled` | No consent workflow exists to enable |
| `deletion_on_request` | The deletion path is unconditional — `backend/backend/deletion.py` has no flag check, so the field could only ever have been `True` |
| `database_engine` | Terraform decides this. `cloud-sql` vs local Postgres is a `values.local.yaml` concern, and the install already learns it from `STORAGE_*`/DB env wiring |
| `database_pitr_enabled`, `database_backup_retention_days` | Critical Rule 35 makes PITR non-negotiable and Terraform sets retention; a scenario default that nothing applies is a second, weaker answer to a question `gcs.tf` already settles |
| `federation_peers` | Peers live in the `federated_instances` table, written per-peer after install. A list in install-time defaults could not have been right for any peer added later — which is every peer |

Nothing in `values.local.yaml`, Helm or Terraform referenced any of the seven
by name, so no move was possible for any of them: there was no reader to move
them toward. And it
must match attribute access rather than a bare substring, because a substring
grep passes `federation_enabled` on the unrelated
`federated_instances.federation_enabled` column and passes
`deletion_on_request` on a docstring example — reporting clean on the exact
fields it exists to catch.
