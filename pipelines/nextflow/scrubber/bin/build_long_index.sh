#!/usr/bin/env bash
# Build the minimap2 index Hostile looks for beside its FASTA.
#
#     build_long_index.sh NAME.fa.gz THREADS MIN_GIB    writes NAME.mmi
#
# Refuses when /proc/meminfo shows less than MIN_GIB, where the build would be killed
# without a word. In a container that is the VM's memory, not the task's limit.
# Nextflow checks the host's instead, so on a Mac it starts tasks the VM cannot hold.
set -euo pipefail
fasta=$1 threads=$2 min_gib=$3
index=${fasta%.fa.gz}.mmi

total_kib=$(awk '$1 == "MemTotal:" {print $2}' /proc/meminfo)
if ((total_kib < min_gib * 1024 * 1024)); then
    cat >&2 <<MESSAGE
Not enough memory to build $index, which scrubbing long reads needs: containers here
have $((total_kib / 1024)) MiB and the build needs $min_gib GiB. Either give Docker more
memory (16 GiB or more for its VM), or build the index on a larger machine with
    minimap2 -x map-ont -d $index $fasta
and put it beside $fasta in the reference data directory.
MESSAGE
    exit 1
fi
minimap2 -x map-ont -t "$threads" -d "$index" "$fasta"
