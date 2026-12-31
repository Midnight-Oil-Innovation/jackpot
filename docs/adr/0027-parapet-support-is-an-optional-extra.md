> **Status:** Canonical — architectural decision record.
<!-- last_verified: 2026-12-30 -->
<!-- verified_by: manual -->
<!-- verified_against: e4081d0 -->

# PARAPET support is an optional extra, not a profile or a scenario

Support for the PARAPET testbed is packaged as an optional extra named
`parapet`. It is not a compose profile and not an install scenario. The
default install has no name of its own (ADR-0026).

## Decision

An optional extra is three things that travel together:

1. a Python extra that carries the testbed-specific dependencies,
2. deploy assets kept in one directory, `backend/deploy/parapet/`,
3. backend selection through the existing hook configuration.

This adds a fifth axis to the four in ADR-0017.

| Axis | Answers | Values |
|---|---|---|
| Optional extra | Which optional backend set is installed? | `parapet`, or none |

A PARAPET deployment is install scenario B or C with the `parapet` extra.
Which one depends on whether the testbed schedules work with Slurm or with
Kubernetes, and that is not confirmed. A policy preset can be applied to it
like any other deployment.

## Rules

- Every dependency specific to the extra lives under the extra. Core CI runs
  the full suite with no extras installed and fails if any core module imports
  an extra's dependency.
- Null hooks remain the default in every deployment.
- Nothing in core branches on the extra's name. The extra changes which
  backend a hook resolves to; it does not add `if parapet` paths.
- The extra is not declared in the scenario registry until a module reads the
  declaration. ADR-0017 removed seven fields that nothing read, and the same
  guard applies here.
- A second testbed or partner environment is another extra, not a new value
  on any other axis.

## What is known, as of 2026-12-30

- The PARAPET work is funded.
- The deployment is HPC, with CPU and GPU servers.
- A Cornami FHE acceleration platform is available on the testbed.
- No dates or deliverables are decided.

## What is not known

- **The scheduler and the identity system.** They decide the install scenario
  and the identity adapter. The working assumption is that the testbed follows
  San Diego State University's existing research cluster. That cluster's
  public documentation describes a Kubernetes environment with federated login
  through CILogon, which would make this scenario C, not B. Confirm with the
  testbed team.
- **How the accelerator is programmed.** Cornami's published material
  (arXiv:2510.16025) describes a compiler-based stack for the CGGI and CKKS
  schemes, not a drop-in backend for an existing encryption library. If that
  holds, the accelerated arm needs the mass-balance circuit expressed through
  that stack, and it is unknown whether joint decryption is supported there.
  This must be confirmed with the testbed before the extra's encryption
  backend is specified.
- **Whether enclave nodes are available**, which decides if the gateway's
  enclave verdict can be exercised on the testbed.

The contents of the extra are specified in its own spec once these are
answered. This ADR fixes only the packaging and the rules.

## Consequences

The compute seam and its versioned wire format (ADR-0018 contract 4,
ADR-0021) are what make a testbed-specific backend possible without touching
the analysis. No encryption library is assumed for the extra.

Testbed deployments start with synthetic data only.

There is no single switch that turns a deployment into a PARAPET deployment.
The three parts above are applied by a documented procedure, and they can
drift apart. The extra's spec includes a check that the installed extra, the
deploy assets and the hook configuration agree.

## Considered options

**A profile.** Rejected. In this repository a profile is a compose profile
with two guarded values (ADR-0017), and an HPC deployment does not use compose
at all, so it would be a profile nobody activates. A second meaning for the
same word would be misread.

**A fifth install scenario.** Rejected. The infrastructure is already
scenario B or C. ADR-0002 fixed the scenario set at four so that
cross-cutting capabilities stop minting new ones.
