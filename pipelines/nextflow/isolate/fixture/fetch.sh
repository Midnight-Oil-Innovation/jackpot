#!/usr/bin/env bash
# Fetch the isolate pipeline's fixture: the first 150,000 read pairs (about 31x)
# of public run SRR7706409, a Staphylococcus aureus MRSA isolate (BioSample
# SAMN09847863, BioProject PRJNA480016, Illumina MiSeq 2x300). NCBI's assembly of
# the same BioSample (GCA_003721195.1) is 2.88 Mb. It is ST8 and carries mecA and
# blaZ among other AMR genes.
#
# The accession was verified against the ENA portal (691,221 pairs, paired WGS):
#
#   curl -sS -G https://www.ebi.ac.uk/ena/portal/api/filereport \
#     --data-urlencode accession=SRR7706409 --data-urlencode result=read_run \
#     --data-urlencode fields=run_accession,sample_accession,study_accession,scientific_name,instrument_model,library_layout,library_strategy,read_count,fastq_md5,fastq_ftp
#
# The reads are too large to commit, so they are cut here and ignored by git.
set -euo pipefail

cd "$(dirname "$0")"
lines=$((150000 * 4))
url=https://ftp.sra.ebi.ac.uk/vol1/fastq/SRR770/009/SRR7706409

md5() {
    gunzip -c "$1" | python3 -c 'import hashlib,sys; print(hashlib.file_digest(sys.stdin.buffer, "md5").hexdigest())'
}

for mate in 1 2; do
    name=SRR7706409_R${mate}.fastq.gz
    # head closes the pipe early, so curl and gunzip "fail" by design. A real
    # failure shows up as a short file.
    { curl -sS --retry 5 --retry-connrefused "$url/SRR7706409_${mate}.fastq.gz" | gunzip -c || true; } 2>/dev/null |
        head -n "$lines" | gzip -n >"$name.part"
    got=$(gunzip -c "$name.part" | wc -l | tr -d ' ')
    [[ "$got" == "$lines" ]] || { echo "$name: got $got of $lines lines; run again" >&2; exit 1; }
    mv "$name.part" "$name"
done

# md5 of the decompressed cut, which does not depend on the gzip used.
for mate in 1 2; do
    name=SRR7706409_R${mate}.fastq.gz
    case $mate in
        1) want=8cd2e0c4dfce4086becf93ad7605503c ;;
        2) want=fe7638fbaaa3aa6449fb726d9d2fe6ec ;;
    esac
    got=$(md5 "$name")
    echo "$got  $name"
    [[ "$got" == "$want" ]] || { echo "$name: md5 differs from $want" >&2; exit 1; }
done
