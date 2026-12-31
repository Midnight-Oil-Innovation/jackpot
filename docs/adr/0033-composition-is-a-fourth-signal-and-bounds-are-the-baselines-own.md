> **Status:** Canonical — architectural decision record.
<!-- last_verified: 2026-12-31 -->
<!-- verified_by: manual -->
<!-- verified_against: 0e04bf0 -->

# Composition is a fourth signal, and every bound is the baseline's own leave-one-out maximum

`docs/pipeline_spec.md` §3.8 named three things detection's first version
scores: unclassified fraction, a k-mer outlier score, and the trajectory of
both. It now names four. The fourth is composition — a taxon absent from the
site's approved baseline, at an abundance above the baseline's own leave-one-out
maximum.

The reason is a measurement, not a preference. On the fixture
(`pipelines/nextflow/metagenomics/fixture/README.md`) the spiked sample, 2.0% of
its read pairs swapped for simulated *Vibrio cholerae*, sits at Hellinger
distance 0.015 from the baseline mean 6-mer vector, while the baseline's own
leave-one-out distances have a median of 0.015 and a maximum of 0.055. Mixing
*V. cholerae* 6-mer frequencies in at 20% of reads reached only 0.040. At k = 6
the spike is inside ordinary baseline variation, so a detector built from the
vector, the unclassified fraction and their trends flags nothing. Bracken
separates it cleanly: *V. cholerae* is 6.9% of classified reads, the top species
of the spiked sample, and listed in no baseline sample.

That is the failure mode this record exists to prevent, and it is worse than a
missing feature: a detector built from the vector alone reads as built and
detects nothing. ADR-0032 keeps the k = 21 sketch stored and unscored in v1 for
the control arm; composition is what carries v1.

## Decision details

- **Bounds are the baseline's own leave-one-out maxima, not constants.** Each
  signal's bound is the largest value that same statistic takes *within* the
  baseline, with the member being measured left out of what it is measured
  against. A bound is therefore a property of the site, fit from the site's own
  approved history, and a sample exceeding one is a sample outside everything
  the site has shown. A site whose members each name a few taxa the others miss
  has a high composition bound and a new sample has to clear it, with no cutoff
  typed in. `MIN_MEMBERS` is the only hand-set number in
  `analysis/jackpot_analysis/site_anomaly.py`.

- **The readiness floor is 8, knowingly uncalibrated, with the rate published
  beside every score.** Under exchangeability a fresh draw from the same
  distribution is the largest of `n + 1` values with probability `1 / (n + 1)`,
  so eight members give a nominal 11% false alarms per signal. Nominal because
  the rank argument needs exchangeable, tie-free statistics, and a member's
  leave-one-out score is not exchangeable with a new sample's score against the
  full baseline; the real rate is unmeasured. ADR-0020 states a 95%
  specificity operating point, which inverts to `n >= 19`. Eight is less than
  half of that. It is the number anyway because the only real wastewater series
  available is ten samples (PRJEB34633) and the spiked fixture is built from the
  tenth, so scoring it honestly leaves nine at most; a floor of 19 would make
  every baseline in the repository immature and leave the scoring path
  unexercised by anything but synthetic input. `Baseline.false_alarm_per_signal`
  is a stored field, returned by the API and rendered on the page, rather than a
  comment, because the honest reading of a thin baseline is a number a reader can
  see. Raising the floor is a one-constant change once a calibration exists.

- **No abundance floor for "absent from the baseline", and the risk that
  leaves.** "Absent" means listed in no approved member's profile at all, at any
  abundance. No measurement sets a floor, and inventing a cutoff would be exactly
  the hand-tuned threshold the rest of the design avoids. The risk is real: one
  member listing the taxon at a trace level silences the signal for every later
  sample, so a single Bracken false-positive read of *V. cholerae* in one
  baseline sample would hide the spike. The measurement that settles it is the
  abundance distribution of taxa appearing in exactly one of the ten PRJEB34633
  samples; if that tail sits cleanly below some percentile, that percentile is
  the floor, and it is fit from the site's own data like every other bound here.

- **The composition is snapshotted onto the approval row, and a trigger there
  would have been wrong.** Migration `b7d40e1f9a25`'s triggers end an approval
  when what was approved changes — the sample's id, lab, site or collection date,
  its archiving or deletion, or the run's k-mer vector and unclassified fraction.
  Composition is defended the other way round: `site_baseline.approve` copies
  Bracken's species lines onto the entry, because a result reload rewrites
  `taxonomic_profile` wholesale and a trigger watching it would end every
  approval on every reload. Migration `c3a8e2b61f47` carries the reasoning. The
  fit therefore reads the snapshot and never the live profile, while the sample
  being *scored* is read live, which is correct for both: a baseline is what an
  approver approved, and a score is of what the newest run measured.

- **A baseline is shown whole or not at all.** Every figure a fit produces — the
  member count, each bound, the false-alarm rate, and which species the
  composition signal reports missing — is a statistic *of* the baseline's
  members, and a lab's standing approvals are not all readable by every caller
  who can read one sample at the site. `GET /api/v1/pipelines/site-baseline`
  filters membership through the caller's own per-run access and can do so row by
  row because it returns rows; a fit is not row-wise. So a baseline with any
  member the caller cannot read is withheld entirely: the response carries
  `lab_id`, `site`, `mature: false` and a reason, and every signal of that lab's
  samples comes back unevaluated. Fitting from the readable subset was rejected
  as worse than refusing — it makes a sample's score a function of who is
  looking, so two analysts comparing notes on one sample disagree about whether
  it was unusual and neither is wrong.

## Consequences

Composition is the signal that fires on the fixture, so it is also the signal a
poisoned baseline silences most cheaply: one approved sample carrying a trace
call of the taxon of interest. The approval path of ADR-0020 (approved, audited,
and ended by trigger when what was approved changes) is what stands between an
attacker and that, and the no-floor decision above raises what it is worth.

Four signals are reported per sample, each with its own value, bound and
`exceeds`, and none is combined with another (ADR-0020). A reader who wants one
verdict composes it and owns the composition. The per-signal false-alarm rate is
per signal, so a reader looking at four of them is not looking at an 11% rate.

The two trajectory bounds are the one place "leave-one-out" is loose: a step is a
statistic of a *pair*, so their bound is the largest value over the baseline's
own consecutive pairs rather than over single members held out. The `1 / (n + 1)`
argument is the leave-one-out construction's and does not transfer to those two
unexamined, so `false_alarm_per_signal` overstates its own applicability there.
The measurement that settles it is the step distribution across the PRJEB34633
series — the same one the abundance floor waits on.

## Considered options

A hand-set abundance threshold for "novel taxon" was rejected for the reason
above: it would be the one constant with no measurement behind it in a module
whose whole construction is bounds fit from the site.

Summing abundance across novel taxa, rather than taking the maximum, was
rejected. Bracken's species list has a long tail of taxa appearing in one sample
and nowhere else; a sum lets that tail accumulate past any bound while no single
taxon is remarkable, which scores sequencing noise and buries the one real step.
*V. cholerae* at 6.9% is one taxon, and fifty tail taxa at 0.1% each must not
reach it.

Raising `MIN_MEMBERS` to 19 to match ADR-0020's stated specificity was rejected
for this version: it buys a calibrated-looking number at the cost of every
baseline in the repository being immature and the scoring path untested against
real reads. Publishing the uncalibrated rate next to every score was taken as
the honest alternative.
