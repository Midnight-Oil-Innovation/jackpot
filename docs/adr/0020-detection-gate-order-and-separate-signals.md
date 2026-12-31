> **Status:** Canonical — architectural decision record.
<!-- last_verified: 2026-12-30 -->
<!-- verified_by: manual -->
<!-- verified_against: e4081d0 -->

# Detection evidence is ordered by gates, and each signal is stored separately

Detection evaluates evidence in a fixed order: screening, then novelty, then
tolerance, then budget. The order is stated in `docs/pipeline_spec.md` §3.8.
The platform does not combine signals into one fused score.

That section names the tolerance and budget stages without defining them.
Their definitions are an open item for the detection spec, not part of this
record.

Every signal is stored as its own column in the per-sample feature table, so
any combination rule can be computed and evaluated later without rerunning a
pipeline.

## Decision details

- **Unit of scoring is the sample.** Reads and contigs are ranked within a
  flagged sample for analyst triage. At 95% specificity a sample-level score
  yields one false alarm in twenty samples; the same operating point applied
  per read is not triage.
- **Screening flags and never blocks.** commec runs first on assembled
  contigs. SeqScreen is second.
- **A sample enters a site baseline only by an approved, audited action.**
  That action is the provenance record for the fit and the defense against a
  poisoned baseline.
- **The claim is limited.** The first version flags samples unusual for their
  site. It does not claim to detect unknown pathogens.

## Supersedes

The score-fusion design in `docs/immune_detection_core_redesign.md` §2 (DCA
fusion) is superseded as the platform's ordering of evidence.
`docs/pipeline_spec.md` §3.8 already says so; this ADR makes it durable.

## Consequences

Whether fusion beats the gate order is a research question, not a platform
assumption. Because signals are stored separately, the research study can
compare a fused score against the gate order on the same rows, with fusion
parameters fit on a development split and frozen before test.

A one-class detector does not hold its nominal false-positive rate on a small
baseline. The platform therefore needs a baseline-readiness check per site,
and shows that a baseline is immature instead of showing a score until the
check passes. The sample count at which it passes is not yet calibrated on
real embeddings.

## Considered options

Shipping fusion as the default was rejected: its parameters would be hand-set
constants with no benchmark behind them, and a single fused number hides which
signal fired.
