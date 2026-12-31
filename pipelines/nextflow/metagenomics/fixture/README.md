# Metagenomics fixtures

Three public series, fetched by `fetch.sh <series>` and described one row per run in
`series.tsv`. No reads are committed: they land in `fixture/<series>/`, which git ignores.
Every accession was checked against the ENA portal on 2026-12-30 (the command is in
`fetch.sh`), and each cut is checked against the md5 of its decompressed text.

Upload a sample with the series' `site` value as `wwtp_name` and the `collected` date as
`date_collected`: that pair is the collection-site key and date the pipeline copies onto
every abundance row.

| Series | Run(s) | What it is | Use |
|---|---|---|---|
| `mock` | ERR2984773 | Even mock community, 8 bacteria and 2 yeasts, MiSeq 2x151, study PRJEB29504 | The composition has a known answer |
| `copenhagen` | ERR3562861 to ERR3562870 | Lynetten plant, Copenhagen, DNA shotgun, NextSeq 550 | The primary wastewater series |
| `la` | 12 runs, SRR31712291 to SRR31712310 | Hyperion plant, Los Angeles, RNA-seq | The RNA control |

## mock: ERR2984773

BioSample SAMEA5157164, sample title `in732_0_even_community_shotgun`, `WGS`, `METAGENOMIC`,
8,785,731 pairs in the full run. The first 250,000 pairs are used.

Measured here with the pipeline's own database (Kraken2 standard-8, 2026-10-22): 12.8%
of pairs unclassified, and all eight bacteria present, at 8.1% to 18.8% of Bracken's
estimate (Salmonella enterica 18.8, Pseudomonas aeruginosa 16.0, Bacillus spizizenii 11.9,
Enterococcus faecalis 11.9, Listeria monocytogenes 11.4, Limosilactobacillus fermentum 10.9,
Staphylococcus aureus 10.4, Escherichia coli 8.1). The yeasts are not in a bacterial,
archaeal and viral database. Kraken2's own species counts are skewed by the capped
database (L. fermentum takes about 8% of reads); assert on presence, or use Bracken.

Not verified: the vendor product and the intended abundances. The title says "even"; the
spread above is what the database gives, not a statement about the mix.

## copenhagen: PRJEB34633, Lynetten plant

- **Site:** Rensningsanlæg Lynetten (RL), Copenhagen, 55.695 N 12.6147 E in ENA for all ten
  runs; the paper gives 55°41′42″N 12°36′53″E and says RL covers roughly the urban city
  centre.
- **Population served:** "roughly 300,000 people" per catchment (Brinch et al. 2020).
- **Plant influent, not a sewer line:** each sample was drawn "from the main flow pipe of
  the inlet", over 12 hours by slowly filling a bottle. It is a half-day fill, not a 24-hour
  composite.
- **Library:** Illumina Nextera XT DNA, all sequenced in-house. The study has 171 NextSeq 550
  and 106 MiSeq runs; the MiSeq runs have about a tenth of the depth, so only NextSeq 550 runs
  are used here. The change of platform "was circumstantial and was not part of the experiment
  design".
- **Series:** ten consecutive samples, 2015-11-20 to 2016-01-05, 23 to 44 million pairs each.
  The first 1,000,000 pairs of each are used, which is one tile of one lane, not a random
  sample.
- **Measured:** ERR3562861, 1,000,000 pairs: 62.8% of pairs unclassified, 0.14% of pairs
  Homo sapiens (1,306 of 966,893 pairs that survived trimming).
- **Citation:** Brinch C, et al. "Long-term temporal stability of the resistome in sewage from
  Copenhagen." mSystems 5:e00841-20 (2020), PMC7577296, CC BY 4.0. Data: ENA PRJEB34633.
- **Not LA, and 2015 to 2016.** A baseline-stability study, so it holds no known anomaly: a
  spiked sample has to be made in silico.

## la: PRJNA1198001, Hyperion plant influent

- **Site:** Hyperion Water Reclamation Plant, Los Angeles; 33.924223 N 118.431516 W in ENA.
- **Population served:** "approximately 4 million residents" (Grimm et al. 2026).
- **Plant influent, not a sewer line:** "1 L 24-h composite influent wastewater samples were
  collected once weekly", 20 of them, 2023-12-03 to 2024-04-14.
- **It is RNA-seq, a metatranscriptome, not DNA shotgun.** ENA labels it `RNA-Seq`, `cDNA`,
  `METAGENOMIC`. It is part of CASPER (Coalition for Agnostic Sequencing of Pathogens from
  Environmental Reservoirs, SecureBio), an RNA-virus-oriented protocol. Use it as the control
  that exercises the RNA path, and say "metatranscriptome" where it is described. Composition
  of an RNA library is mostly rRNA and viral RNA, and means something different from a DNA
  profile.
- **Only the 12 samples through 2024-02-19 are used.** The instrument changes from NovaSeq
  6000 to NovaSeq X on 2024-02-25, and in 50,000-pair checks unclassified reads rose from 62%
  to 82% to 90% across the break. A baseline spanning it would score the platform change as an
  anomaly. `tests/test_metagenomics_fixture.py` fails if a later sample is added.
- **One run per sample.** ENA holds a second run (SRR319...) of each library; it is the same
  sample.
- **Human reads are not masked.** 0.7% to 2.2% of pairs in the 50,000-pair checks; 0.5% in
  the 1,000,000-pair cut of SRR31712310 measured here (4,901 of 977,320 pairs that survived
  trimming went to Homo sapiens, 6,221 after Bracken). The catchment is about 4 million
  people. Host-deplete before storing anything derived from the reads.
- **Measured:** SRR31712310 (2023-12-03), 1,000,000 pairs: 81.0% of pairs unclassified.
  The 50,000-pair check of the same run gave 78.2%, so these figures move with the cut.
- **Cut:** the first 1,000,000 pairs of runs of 0.7 to 1.4 billion pairs: one tile.
- **Licence:** the data paper is CC BY-NC-ND 4.0. SecureBio states no data licence for the
  sequences. This is why the reads are fetched and not committed.
- **Citation:** Grimm SL, Rothman JA, Bradshaw WJ, Langlois K, Steele JA, Griffith JF,
  Kaufman JT, Whiteson KL. "Deep metatranscriptomic sequencing data of wastewater from Los
  Angeles, USA, 2023-2024." Sci Data 13:158 (2026), doi 10.1038/s41597-025-06475-7,
  PMC12873240. Data: BioProject PRJNA1198001.

## Rejected

PRJNA875025 (a university campus, Boulder CO). Its samples come from building-scale sewers
serving about 190 residents each. That is where sewage surveillance stops being
population-scale and becomes a question about identifiable groups, which this project's
data-sovereignty claims rule out. Do not use it.

## What was checked, and what was carried over

Checked directly: every run's listing, instrument, date and md5 on the ENA portal; the
population and sampling statements and the licences, in the full text of the two papers;
the mock community, ERR3562861 and SRR31712310 measurements above, by running this pipeline.

Carried over from earlier recon and not repeated: the Los Angeles unclassified and human
percentages for the other runs (50,000-pair checks of six runs), including the rise across
the platform change, the description of CASPER, and the
Copenhagen site-to-run mapping, which rests on matching the paper's coordinates to ENA's.
