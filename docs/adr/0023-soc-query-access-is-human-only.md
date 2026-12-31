> **Status:** Canonical — architectural decision record.
<!-- last_verified: 2026-12-30 -->
<!-- verified_by: manual -->
<!-- verified_against: e4081d0 -->

# Sequence-of-concern query access is granted to human principals only

Any capability that permits querying sequence-of-concern reference data, or
per-contig screening hits, is grantable only to a `HUMAN` principal.
`permit()` denies it structurally on principal kind, not on the absence of a
grant.

`docs/access_model.md` §2.1 defines three principal kinds: `HUMAN`,
`PEER_INSTANCE` and `SERVICE`. An AI agent session runs as a `SERVICE`
principal, so this rule excludes agents and federation peers by construction.

## Why

A sequence-of-concern database is an information hazard in aggregate. An agent
that reads sample metadata can be prompt-injected through that metadata. An
agent holding query access could then enumerate the dataset at machine speed,
one sequence at a time. A rate limit slows that down. Denial on principal kind
removes it.

The capability map (§3, §7, §9) states the same rule and adds three
properties this ADR adopts: the query capability has no export counterpart, it
is scoped to an institution, and every use is audited.

## What this does not restrict

A screening pipeline runs as a `SERVICE` principal and writes flags through
`pipeline:write_results`. That is writing results, not querying the reference
data, and it is unaffected.

Sample-level counts per concern category are ordinary feature rows. They
follow the normal access rules, and they cross a site boundary only through
the gateway and the release layer (ADR-0018, ADR-0022).

## Consequences

No such capability exists yet. When one is introduced, it is added with the
kind restriction in the same change, with a test that a `SERVICE` or
`PEER_INSTANCE` principal is denied even when a grant row exists.

Per-contig hits are never included in a federated response. Only aggregated
counts leave a site.

## Considered options

A per-principal rate limit was rejected as the only control: it bounds the
speed of enumeration, not the fact of it.
