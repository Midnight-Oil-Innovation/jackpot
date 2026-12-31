> **Status:** Canonical — architectural decision record.
<!-- last_verified: 2026-12-30 -->
<!-- verified_by: manual -->
<!-- verified_against: e4081d0 -->

# Analysis packages import nothing from the backend

The wastewater analysis package and the detection core are separate packages.
JACKPOT imports them. Neither imports anything from `backend`.

`docs/pipeline_spec.md` §8 rule 5 states this for the cryptWWDB and PARAPET
work. This ADR extends it to the detection core and makes it a standing rule
for any future analysis package.

## Why

**Licensing.** The detection module is licensed Apache-2.0 while the platform
is AGPL-3.0 (ADR-0001). That split holds only if the permissive package never
imports platform code.

**Portability.** `docs/pipeline_spec.md` §8 rules 3 and 4 require detection to
read features, not reads, and to be plain functions with no database or
FastAPI imports. A package with no backend dependency can run unchanged inside
a site adapter, on a cluster, or in a research repository.

**Pace.** Research artifacts must not inherit migrations, API surface or
multi-tenancy concerns, or the research pace becomes the platform pace.

## Consequences

The detection research tree already enforces its half: `core/` may import only
the standard library, NumPy, Pandera and itself, checked by a test that parses
each file's syntax tree. JACKPOT needs the mirror image: a CI check that no
analysis package lists `backend` as a dependency or imports from it.

Scoring functions take feature rows and return scores. Persistence, access
control, audit and the gateway stay in the platform and wrap the package.

## Supersedes

Earlier documents place this work inside the backend tree:
`docs/cryptwwdb_integration.md` puts the encrypted backend at
`backend/backend/immune/sec/he_backend.py`, and backlog entries reference
`backend/backend/wbe/`. Those locations are superseded. Platform-side code
that remains in `backend` is the adapter that calls the package, not the
analysis itself.

## Considered options

Building inside `backend` and extracting later was rejected. Extraction after
the fact is the expensive direction, and the license split would be violated
in the interim.
