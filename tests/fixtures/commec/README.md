> **Status:** Reference — provenance of the commec fixtures used by `tests/test_commec_screening.py`.

# commec fixtures

Real output of commec 2.1.0 (`quay.io/biocontainers/commec:2.1.0--pyhdfd78af_0`) on three real contigs, not hand-written
JSON: the tests assert against the shape and the status strings the tool itself emits.

- `contigs.fa.gz` (gzipped: the secrets hook reads DNA as keys): contigs `RIXP01000009.1`, `RIXP01000011.1` and `RIXP01000020.1` of NCBI assembly GCA_003721195.1
  (SPAdes assembly of *Staphylococcus aureus* CFBR-487, SRR7706409, the isolate pipeline's fixture), 60,643 bp.
- `windows.full.output.json`: the same windows with every stage run (no skip switches), 2,639 s on a shared 4-CPU VM. Two
  flagged windows, one passing; flags in it were raised by the biorisk, protein taxonomy and low-concern stages.
- `windows.skip-tx.output.json`: `commec screen --skip-tx` on those contigs after `split_contigs.py`, databases fetched
  with `jackpot refdata fetch commec` (biorisk 1.3, best_match 1.0, low_concern 1.1, control_lists 1.1). Taxonomy was
  skipped on purpose: it is the real example of a run that exits 0, writes a plausible result and did not run every
  stage. Two of its windows are flagged (a hemolysin-3 and a virulence-factor biorisk match), the third passes.
  The tests derive the other cases from this file by changing statuses.

Regenerate with:

    python3 pipelines/nextflow/modules/split_contigs.py <(zcat contigs.fa.gz) windows.fa
    commec screen -d ~/.jackpot/refdata/commec --skip-tx -o out/ windows.fa    # out/windows.output.json
