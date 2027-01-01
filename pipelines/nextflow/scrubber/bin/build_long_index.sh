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

# Nextflow stages the FASTA as a link to the reference data directory. One step only:
# the FASTA there may be a link too, and the index belongs beside that link.
refuse() {
    cat >&2 <<MESSAGE
Not enough memory to build $index, which scrubbing long reads needs: $1
Either run this with more memory (for Docker on a Mac, 16 GiB or more for its VM), or
build the index on a larger machine with
    minimap2 -x map-ont -d $index $fasta
and put it in $(dirname "$(readlink "$fasta")").
MESSAGE
    exit 1
}

# No /proc/meminfo: macOS without a container, where Nextflow's own check is right.
if [[ -r /proc/meminfo ]]; then
    total_kib=$(awk '$1 == "MemTotal:" {print $2}' /proc/meminfo)
    if ((total_kib < min_gib * 1024 * 1024)); then
        refuse "there are $((total_kib / 1024)) MiB here and the build needs $min_gib GiB."
    fi
fi

status=0
minimap2 -x map-ont -t "$threads" -d "$index" "$fasta" || status=$?
if ((status == 137)); then  # SIGKILL: other processes had the memory, or the limit is too low
    refuse "the build was killed, most likely for using more than it was allowed."
fi
exit "$status"
