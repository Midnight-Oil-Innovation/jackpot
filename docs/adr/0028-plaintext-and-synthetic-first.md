> **Status:** Canonical — architectural decision record.
<!-- last_verified: 2026-12-30 -->
<!-- verified_by: manual -->
<!-- verified_against: e4081d0 -->

# Protected analytics are built in plaintext on synthetic data first

Any cross-site or privacy-protected analysis is built in this order:

1. the plaintext computation, as a plain function with tests,
2. the query gateway and the release layer around it, still in plaintext,
3. a two-site plaintext federation run,
4. the protected backend, accepted only when it matches the plaintext result.

Every step before production partners runs on synthetic data.

`docs/pipeline_spec.md` §8 states the same order for the cryptWWDB and PARAPET
work: gateway first, multi-site analytics second, synthetic data first. This
ADR makes it the rule for every protected analysis.

## Why

Most disclosure risk sits in what is released, not in how inputs travel
(ADR-0022). The gateway, the population threshold and the release mechanism
can be built, demonstrated and audited with no cryptography in the system.

A protected computation with no plaintext reference cannot be checked. Hand
assembled cryptography fails silently, and the plaintext oracle (ADR-0018
contract 5) is the control for that.

Federation problems, such as mismatched normalization, clock alignment and
site identity, show up in a plaintext two-site run. Finding them under
encryption costs far more.

## Consequences

Real partner data never enters the repository, including data supplied with
reference implementations. Fixtures come from a synthetic generator that
reproduces the real topology and value ranges.

A protected backend is not started until steps 1 to 3 exist for that
analysis. This is an ordering rule inside a workstream; it does not by itself
schedule the workstream against other work.

The benchmark for any protected analysis includes the plaintext result as
ground truth.

## Considered options

Starting with the encrypted implementation, as the published reference code
does, was rejected. It produces a demonstration whose correctness and
disclosure properties cannot be examined separately.
