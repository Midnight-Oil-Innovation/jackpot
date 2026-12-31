> **Status:** Canonical — architectural decision record.
<!-- last_verified: 2026-12-30 -->
<!-- verified_by: manual -->
<!-- verified_against: e4081d0 -->

# Reference-free k-mer comparisons use k of 21 or more

Any comparison of samples by shared k-mer content, without a reference
database, uses k of at least 21. This sets the floor for the classical control
arm in detection evaluation.

The decision originates in the PET and WBE strategy appendix, which is outside
this repository.

## Why

Project notes record a 2026 benchmark on simulated communities in which
reference-free k-mer dissimilarity at k of 21, 26 and 31 matched or exceeded a
reference-based profiler against ground truth, and degraded sharply at k of
16. The citation should be verified against the primary source before it is
used externally.

The consequence for evaluation is direct. A control arm run at small k is a
weak baseline, and a comparison against it favors whatever it is compared
with. The benchmark rule in ADR-0030 requires baselines that can win.

## Scope

This rule covers comparisons by shared k-mer content. A composition vector at
small k, which counts every possible k-mer of length 3 to 5, is a different
feature. It describes overall sequence composition, it may be stored and used
by a detector, and it is not a substitute for the control arm.

## Consequences

At k of 21 the space of possible k-mers is far too large for a dense vector,
so the comparison works on a sketch, not on a fixed-length frequency vector.

`docs/pipeline_spec.md` §3.8 specified one fixed-length k-mer frequency vector
per sample. That wording fits a small-k composition vector and cannot carry
the k of 21 or more content this ADR requires, so §3.8 is amended to add the
sketch.

## Stored representations

Decided 2026-12-30: the metagenomics pipeline stores both, per sample, computed
from the host-depleted reads.

| Representation | What it is | What it feeds |
|---|---|---|
| Small-k composition vector | Normalized counts of every k-mer at a small k, a fixed-length row | The one-class detector and the site baseline |
| Sketch at k of 21 | A FracMinHash subsample of the 21-mers present | The k-mer control arm, global novelty search, private similarity search |

Both are written in the first pipeline pass. Features are captured once, so
leaving one out would mean rerunning the pipeline over every sample later.

Two parameters are pinned in the pipeline before that pass and recorded with
each feature: the k of the composition vector (3 to 5) and the sketch's
sampling rate. Changing either later makes old and new features incomparable.

The sketching tool is not fixed here. It passes the dependency gate like any
other tool.
