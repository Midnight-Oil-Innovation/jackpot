> **Status:** Canonical — architectural decision record.
<!-- last_verified: 2026-12-30 -->
<!-- verified_by: manual -->
<!-- verified_against: e4081d0 -->

# Flower is the federated learning substrate

Federated model training in JACKPOT uses Flower. Decided 2026-12-30.

## Supersedes

`docs/architecture.md` names NVIDIA FLARE as the FL substrate (the May 2026
architecture decision) and lists it in the default ML stack.
`docs/federation.md` records the framework choice as "Resolved: NVIDIA FLARE"
and scopes `B-FED-PILLARIII-1` to validating FLARE. Both are superseded.
`B-FED-PILLARIII-1` is rescoped to validating Flower on a representative
workload.

## Why

The choice follows the tools JACKPOT intends to adopt, not a feature ranking.

- The PPFL evaluation testbed (FLTest) ships adapters for Flower and NVFlare
  only. An FL result that cannot run under it has no independent acceptance
  test.
- The planned DP-FL integration from OpenDP, with distributed Skellam noise,
  targets Flower.
- APPFL's real deployments depend on Globus Compute, and its hosted service
  runs the server on a public cloud. That conflicts with the sovereignty
  constraint on dependencies that need externally hosted infrastructure.
- Fed-BioMed has no FLTest adapter, and its secure aggregation does not
  tolerate dropouts.

The FLTest and OpenDP points come from the PDaSP project decks reviewed
2026-12-30 and should be rechecked before a spec depends on them.

## Consequences

The earlier design leaned on FLARE to supply differential privacy, secure
aggregation, private set intersection and homomorphic encryption in one
package. With Flower those are supplied separately: DP through the release
layer (ADR-0022), secure aggregation through Flower's own protocol, and
encrypted computation through the compute seam (ADR-0018 contract 4).

Differential privacy is mandatory for any federated training. Secure or
encrypted aggregation alone leaves insider membership inference open.

Federated statistics come first and need no FL framework. Sums of site-local
sufficient statistics are exact. Flower is used only when a model must be
trained across sites and beats the statistical baseline.

Flower sits behind the federation seam (`fl_aggregate`, `secure_aggregate`),
so the choice is reversible at the cost of one adapter.

Flower must pass `scripts/verify_licenses.py` before it is locked, like any
other dependency. The security level is semi-honest, the same as the rest of
the privacy stack.

## Considered options

NVIDIA FLARE has an FLTest adapter and mature provisioning, but it is not the
target of the OpenDP integration, and its encrypted aggregation shares one key
among clients. It remains the fallback if its provisioning or confidential
computing support is needed.
