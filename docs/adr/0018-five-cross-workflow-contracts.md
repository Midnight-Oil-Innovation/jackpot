> **Status:** Canonical — architectural decision record.
<!-- last_verified: 2026-12-30 -->
<!-- verified_by: manual -->
<!-- verified_against: e4081d0 -->

# Five contracts connect the wastewater, detection, federation and privacy workflows

JACKPOT now carries four workstreams that were designed separately: chemical
and flow wastewater analysis (the cryptWWDB successor), metagenomic screening
and anomaly detection, cross-site federation, and privacy-enhancing
computation. They stay separate modules. They meet at exactly five contracts,
and a module may depend on another only through one of them.

## Decision

1. **Site key.** Every wastewater sample carries a stable collection-site key,
   and every feature row and measurement row copies it. Per-site baselines,
   sewershed topology and site adapters all key on it.
   (`docs/pipeline_spec.md` §8 rule 2.)
2. **Tidy tables through one read path.** Results and features are one row per
   sample per measure, numeric, with site and date. Chemistry, flow, k-mer
   features and screening counts share the shape. Every read goes through one
   backend module behind the API. (`docs/pipeline_spec.md` §8 rules 1 and 6.)
3. **Gateway verdict.** Every cross-site request, whatever the analysis,
   receives one of five verdicts: plain, DP-protected, encrypted, enclave,
   deny. Validity refusals, such as mismatched normalization between sites,
   are distinct from privacy refusals. Verdicts are durable and audited.
4. **Compute seam.** A protected computation runs behind a hook with a
   versioned wire format. The analysis does not know which backend ran it.
   The seam supports multi-round protocols.
5. **Plaintext oracle.** Every protected computation has a plaintext reference
   implementation, and CI compares the two. The pre-registered detection
   harness plays the same role for detector changes.

## What is built and what is not

Contracts 1 and 2 are the active work in issue #451. Contract 3 is `[DESIGNED]`:
`policy_checker.py` provides the access predicate, repeated-query detection and
a verdict audit trail, but its decision is binary. That assessment comes from
the PET and WBE strategy document, which is outside this repository. Contract 4 is `[DESIGNED]`: the `he_compute` hook is
single-shot today, and no backlog item exists for it yet. Contract 5 exists for the plaintext
mass balance and is `[DESIGNED]` for everything else.

One known gap sits under contract 1. Real sewershed topology needs a flow
fraction and effective dates on the upstream association, because one outfall
can split between two downstream areas. That attribute was not found in
`docs/wastewater_schema.yaml` and must be checked against the schema before
the topology spec is written.

## Consequences

Each spec cites the contracts it touches and lists what remains open. A
workflow that needs a sixth touch point amends this ADR first; it does not add
a private connection between two modules.

Modularity here means interfaces and import rules. It does not mean a plugin
registry. A seam is built when its second consumer exists.

## Not decided here

Deployment profile names, the choice of encryption library, and the protocol
for private time equality (ADR-0025) are outside this record.
