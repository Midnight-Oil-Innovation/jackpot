#!/usr/bin/env bash
# Fetch a metagenomics fixture series, one at a time:  fetch.sh mock|copenhagen|la
#
# The first N read pairs of each run listed for the series in series.tsv are cut
# from ENA by streaming, so the full files (2 to 90 GB) are never downloaded.
# The cut is checked against the md5 of its decompressed text recorded in
# series.tsv. No reads are committed: they land in fixture/<series>/, which git
# ignores.
#
# Series, and what each is for (README.md has the provenance and the citations):
#   mock        ERR2984773, a ZymoBIOMICS even mock community (8 bacteria, 2 yeasts),
#               Illumina MiSeq 2x151, from study PRJEB29504.
#   copenhagen  PRJEB34633, the Lynetten plant of Copenhagen, ~300,000 people.
#               DNA shotgun, NextSeq 550 runs only, 10 consecutive samples.
#   la          PRJNA1198001, Hyperion plant influent, Los Angeles, ~4 million
#               people. RNA-seq (a metatranscriptome, not DNA shotgun), only the 12
#               samples of one platform (NovaSeq 6000, to 2024-02-19). Its reads are
#               NOT human-masked (0.7 to 2.2% of pairs are human): host-deplete
#               before anything derived from them is kept.
#
# Every accession was checked against the ENA portal:
#
#   curl -sS -G https://www.ebi.ac.uk/ena/portal/api/filereport \
#     --data-urlencode accession=<PROJECT or RUN> --data-urlencode result=read_run \
#     --data-urlencode fields=run_accession,sample_accession,study_accession,instrument_model,library_layout,library_strategy,library_source,library_selection,read_count,fastq_bytes,fastq_md5,fastq_ftp,collection_date,location \
#     --data-urlencode format=tsv
#
# ENA's FTP drops parallel connections, and sometimes stalls one, so this fetches
# serially, gives up on a transfer that stays under 10 kB/s for 30 s, and tries each
# file three times.
#
# FETCH_RECORD=<file> appends the cut md5s to <file> instead of checking them,
# for the maintainer who changes a series.
set -euo pipefail

series=${1:?usage: fetch.sh mock|copenhagen|la}
cd "$(dirname "$0")"
mkdir -p "$series"

md5() {
    gunzip -c "$1" | python3 -c 'import hashlib,sys; print(hashlib.file_digest(sys.stdin.buffer, "md5").hexdigest())'
}

found=0
while IFS=$'\t' read -r s run _ _ _ _ pairs dir _ _ want1 want2; do
    [[ "$s" == "$series" ]] || continue
    found=1
    lines=$((pairs * 4))
    for mate in 1 2; do
        name="$series/${run}_R${mate}.fastq.gz"
        # A file already here is checked, not fetched again.
        for attempt in 1 2 3; do
            [[ -f "$name" ]] && break
            # head closes the pipe early, so curl and gunzip "fail" by design. A
            # real failure (ENA drops connections) shows up as a short file.
            { curl -sS --retry 5 --retry-connrefused --speed-time 30 --speed-limit 10000 "https://$dir/${run}_${mate}.fastq.gz" | gunzip -c || true; } 2>/dev/null |
                head -n "$lines" | gzip -n >"$name.part"
            got=$(gunzip -c "$name.part" | wc -l | tr -d ' ')
            if [[ "$got" == "$lines" ]]; then
                mv "$name.part" "$name"
            else
                echo "$name: got $got of $lines lines (attempt $attempt of 3)" >&2
                rm -f "$name.part"
            fi
        done
        [[ -f "$name" ]] || { echo "$name: could not be fetched; run again" >&2; exit 1; }
        sum=$(md5 "$name")
        if [[ -n "${FETCH_RECORD:-}" ]]; then
            printf '%s\t%s\n' "${run}_R${mate}" "$sum" >>"$FETCH_RECORD"
        else
            want=$want1
            [[ $mate == 2 ]] && want=$want2
            echo "$sum  $name"
            [[ "$sum" == "$want" ]] || { echo "$name: md5 differs from $want" >&2; exit 1; }
        fi
    done
done < <(tail -n +2 series.tsv)
[[ $found == 1 ]] || { echo "no series named $series in series.tsv" >&2; exit 1; }
