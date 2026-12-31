> **Status:** Canonical — architectural decision record.
<!-- last_verified: 2026-12-30 -->
<!-- verified_by: manual -->
<!-- verified_against: e4081d0 -->

# The unknown-detection claim is gated by a pre-registered bar

No proposal, paper, document or interface may state that JACKPOT detects
unknown pathogens until the detection-validation harness passes a bar that was
registered before the evaluation ran.

`docs/immune_detection_core_redesign.md` §3 states this rule and defines the
harness (`B-IMMUNE-VAL-1`, depending on `B-AMAND-1`). This ADR makes the rule
durable and extends it to the platform's own wording.

## Decision details

- **Until the bar is passed, the claim is the limited one.** The platform
  flags samples unusual for their site (ADR-0020). It says nothing stronger.
- **The bar is fixed in advance.** Endpoints, the operating point, the
  baselines and the analysis plan are registered before any detector is fit
  to real data. Changing them after seeing a result is a protocol violation.
- **A null result is reported as null.** A harness that finds no detection
  floor says so. Widening a parameter until a number appears is not allowed.
- **Baselines must be able to win.** The comparison includes a classical
  k-mer arm that meets ADR-0032 and at least one published method.

## Why

Claims of unknown-pathogen detection are easy to make after the fact on
curated data and hard to check. A fixed bar is what makes the claim checkable,
and it is the first thing a reviewer asks for. It also protects the project
from the likely outcome that a favored method does not beat a simple one:
with a registered protocol that is a finding, not a failure.

## Consequences

The validation harness has a second use as a regression gate. A detector that
is re-fit or regenerated is checked against the same corpus so that a change
cannot silently degrade detection (`B-IMMUNE-DRIFT-1`).

Marketing, proposals and documentation are in scope. A capability statement
that outruns the evidence is a defect to be fixed in the text.

The specific examples in the redesign document, such as the detector and the
false-positive rate, are illustrations. The registered protocol fixes the
actual values.

## Considered options

Reporting performance on a development corpus while the benchmark is built was
rejected. It is exactly the uncheckable claim this rule exists to prevent.
