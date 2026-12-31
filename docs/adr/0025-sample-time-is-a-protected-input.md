> **Status:** Canonical — architectural decision record.
<!-- last_verified: 2026-12-30 -->
<!-- verified_by: manual -->
<!-- verified_against: e4081d0 -->

# Sample time is a protected input in cross-site mass balance

In the cross-site wastewater mass balance, each party's sample time is a
protected input. It is not revealed to the other parties. Decided 2026-12-30.

## Consequences

**The computation needs a private equality test.** Loads may be combined only
when the two samples cover the same period, and the parties must establish
that without disclosing the times.

**The published check does not meet this requirement.** The reference
implementation computes a tag from the two times and decrypts it to branch on
the result, so the comparing party must hold the secret key. Measured on
2026-12-30 with TenSEAL 0.3.18 and synthetic values: the tag reports a match
whenever either time is zero, and it fails to report a match for equal
realistic timestamps (an epoch-day value such as 19333 leaves a nonzero
residue after rounding). It works only for small toy integers.

**One leak is inherent.** When the times do not match, the result is zero, so
the requester learns whether the times matched. What stays hidden is the other
party's actual time value. This is accepted.

**The gateway cannot align requests on a public period index.** Time alignment
happens inside the protected computation, not before it.

## Open

Which protocol provides the equality test is not decided. It depends on the
trust assumption (whether two of the three parties may collude) and on the
construction chosen for the encrypted computation. Both are open questions
with the cryptography collaborator. The spec for the encrypted mass balance
lists them as open items and does not start implementation of this step until
they are answered.

## Considered options

Aligning on a public period index was rejected by this decision. It would
remove the equality step and its cost entirely, at the price of revealing that
both parties sampled on a given day.
