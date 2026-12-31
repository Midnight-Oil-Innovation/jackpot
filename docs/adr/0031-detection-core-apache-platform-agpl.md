> **Status:** Canonical — architectural decision record.
<!-- last_verified: 2026-12-30 -->
<!-- verified_by: manual -->
<!-- verified_against: e4081d0 -->

# The detection core is Apache-2.0 and the platform is AGPL-3.0

The detection core, meaning the detector and featurizer interfaces and the
evaluation harness, is licensed Apache-2.0. The JACKPOT platform remains
AGPL-3.0 (ADR-0001).

This records a decision made outside the repository. Sole ownership of both
codebases is what makes the split possible.

## Why

The detection core is meant to be adopted by others: a benchmark that third
parties run their own detectors against, and an interface a proposal can
promise is free of copyleft obligations. A permissive license serves that.
The platform's reasons for AGPL-3.0 are unchanged.

## Consequences

**Imports point one way.** The Apache-2.0 core never imports platform code
(ADR-0019). The platform may import the core, since Apache-2.0 code can be
used in an AGPL-3.0 work.

**The core has its own dependency gate.** It denies GPL and AGPL dependencies
and warns on weak-copyleft ones, so the core stays permissive. That is a
stricter gate than the platform's, and it is separate from
`scripts/verify_licenses.py`.

**Copyleft tools stay outside the core.** A screening tool under a GPL-family
license cannot be a dependency of the core. It runs as a separate process in
the platform's pipeline (ADR-0021), and only its output rows reach the
detector.

**The split depends on ownership.** It holds while one owner holds the rights
to both codebases. Accepting outside contributions to either side requires an
arrangement that preserves that, decided before the first such contribution.

**Model weights are licensed separately from code.** Each embedding model is
checked on its own terms before adoption, as `docs/THIRD_PARTY_LICENSES.md`
already does.

## Considered options

Licensing the detection core AGPL-3.0 with the platform was rejected because
it limits adoption of the benchmark. Relicensing the platform permissively
was rejected for the reasons in ADR-0001.
