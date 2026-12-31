> **Status:** Canonical — architectural decision record.
<!-- last_verified: 2026-12-30 -->
<!-- verified_by: manual -->
<!-- verified_against: e4081d0 -->

# Detection federates features, alerts and sketches, not fitted models

What crosses a site boundary for detection is, in order of confidence: alerts,
aggregated annotation profiles, and sketches. Fitted background models do not
federate until cross-site transfer has been demonstrated.

## Why

Normal is specific to a location. A background model fit at one site may not
transfer to another, and whether it does is an empirical question the
detection research has not yet answered. Until it is answered, federated model
averaging is not merely unbuilt; it may be the wrong design.

Alerts, profiles and sketches are smaller, easier to govern, and meaningful
without a shared model. `docs/pipeline_spec.md` §8 rule 3 already requires
detection to read features, not reads, so a site can compute features locally
and share only those or a protected aggregate of them.

This decision originates in the capability map, the project steering
document, which is outside this repository.

## Consequences

Everything that federates goes through the gateway and the release layer
(ADR-0018, ADR-0022). An alert attributable to a small catchment carries the
same disclosure risk as a mass load.

Per-contig screening hits never federate. Only aggregated counts leave a site
(ADR-0023).

A pooled multi-site baseline starts as federated statistics: sums of site
local sufficient statistics, which are exact and need no FL framework. Model
training across sites (ADR-0024) is considered only after a site-recognition
test shows the sites are similar enough for a shared model, and only if it
beats the statistical baseline.

The site background model is still recorded as an auditable object at each
site, with the provenance of the approved samples it was fit on (ADR-0020).
It is local.

## Considered options

Federated averaging of detector models from the start was rejected for the
transfer reason above.
