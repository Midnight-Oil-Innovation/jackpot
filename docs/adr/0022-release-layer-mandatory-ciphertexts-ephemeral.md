> **Status:** Canonical — architectural decision record.
<!-- last_verified: 2026-12-30 -->
<!-- verified_by: manual -->
<!-- verified_against: e4081d0 -->

# Protected results pass a release layer, and ciphertexts do not outlive the query

Two rules apply to every protected computation, whichever backend runs it.

1. **The release layer is mandatory.** Any aggregate that leaves a site passes
   a population threshold, a differential-privacy mechanism, or both, before
   release. Encryption does not waive this.
2. **Ciphertexts are ephemeral per query.** A ciphertext is never persisted at
   the evaluating party. Retention there is bounded by short-lived storage and
   by agreement.

## Why the release layer is not optional

Encryption protects inputs. It does not protect outputs. In the two-party mass
balance, the requesting municipality knows its own load, so the decrypted
result reveals the counterpart's boundary load exactly. An exact load
attributable to a small catchment is the disclosure encryption does not touch.
The same holds for any shared detection aggregate.

Repeated queries make this worse: differencing two results over nearby
populations isolates a small group. The gateway's repeated-query detection and
the per-principal budget are therefore part of the release layer, and the same
mechanism defends federated discovery queries against membership inference.

## Why ciphertexts are ephemeral

ADR-0013 defines deletion as a lifecycle that ends with content physically
gone, and ADR-0007 makes Authority to Control a design constraint. A
ciphertext held by another party is outside the owner's control, and once
aggregated under a collective key it cannot be selectively removed. If
ciphertexts persist, deletion-on-request cannot be honored for any sample that
entered a protected computation.

## Consequences

The audit trail records the verdict, the parties, and hashes of inputs and
outputs. It does not retain ciphertexts.

`DPBudgetLedger` already exposes `record_query`, `remaining` and `history`,
delegating to the `dp_noise` and `track_dp_budget` hooks. A vetted DP library
sits behind those hooks; no noise mechanism is hand-written.

The privacy budget is charged to the human principal on whose behalf a query
runs, so an automated session cannot exhaust it in a loop (capability map §9).

Enforcement must be mechanical, for the reason ADR-0013 gives. The acceptance
test for any protected computation includes a check that the evaluator's
storage is empty after the query completes.

Key rotation under a collective key means a new key ceremony. Because nothing
is persisted under the old key, rotation does not require re-encryption.

## Considered options

Persisting ciphertexts for later audit or reuse was rejected for the deletion
conflict above. Treating encryption as sufficient protection for results was
rejected because it leaves the output disclosure unaddressed.
