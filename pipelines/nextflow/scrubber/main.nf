// JACKPOT scrubber: remove human read pairs with bowtie2 against T2T-CHM13v2.0.
//
// --input    CSV samplesheet with columns sample,fastq_1,fastq_2
// --outdir   where scrub/ is written
// --refdata  reference data directory (`jackpot refdata fetch human-chm13v2`);
//            the runner sets it, a launch parameter cannot
//
// A pair is kept only if neither mate aligns. Local alignment, so a short human
// stretch is enough; it also costs the odd non-human pair. On 50,000 human
// pairs, 0.21% stayed, against 0.64% with end-to-end alignment.
// The bowtie2 index is built from
// the installed FASTA on the first run and kept beside it.
//
// The end-to-end test and its human spike: tests/test_scrubber_run.py.

params.input = null
params.outdir = null
params.refdata = null

// The image is bowtie2 2.5.5 and samtools 1.24, one tag for both architectures.
// Not a param: a launch parameter must not choose what runs.

process INDEX_HOST {
    container 'community.wave.seqera.io/library/bowtie2_htslib_samtools_pigz:6b1d52d30298d2b2'
    cpus 4
    memory '8 GB'
    storeDir "${params.refdata}/human-chm13v2/bowtie2"

    input:
    path fasta

    output:
    path 'host*.bt2'

    script:
    // Fixed settings: bowtie2-build sizes itself by trying allocations, and
    // inside a memory-limited container it is killed instead of refused.
    """
    bowtie2-build --noauto --bmaxdivn 32 --dcv 1024 --threads ${task.cpus} ${fasta} host
    """
}

process SCRUB {
    tag "${sample}"
    container 'community.wave.seqera.io/library/bowtie2_htslib_samtools_pigz:6b1d52d30298d2b2'
    cpus 4
    memory '5 GB'
    publishDir "${params.outdir}/scrub", mode: 'copy'

    input:
    tuple val(sample), path(r1, stageAs: 'in_R1.fastq.gz'), path(r2, stageAs: 'in_R2.fastq.gz')
    path index

    output:
    path "${sample}_R{1,2}.clean.fastq.gz"
    path "${sample}.scrub.json"

    script:
    // -f 12: read and mate both unmapped. -F 2304: primary records only.
    """
    set -o pipefail
    bowtie2 --very-sensitive-local --mm -p ${task.cpus} -x host -1 ${r1} -2 ${r2} 2> bowtie2.log \\
        | samtools fastq -f 12 -F 2304 -n -0 /dev/null -s /dev/null \\
            -1 ${sample}_R1.clean.fastq.gz -2 ${sample}_R2.clean.fastq.gz -
    total=\$((\$(gzip -dc ${r1} | wc -l) / 4))
    kept=\$((\$(gzip -dc ${sample}_R1.clean.fastq.gz | wc -l) / 4))
    # bowtie2 must have seen every pair, or "removed" would count unread ones.
    grep -qx "\$total reads; of these:" bowtie2.log
    version=\$(bowtie2 --version | awk 'NR==1 {print \$NF}')
    printf '{"read_pairs_in": %d, "read_pairs_out": %d, "read_pairs_removed": %d, "tool": "bowtie2", "tool_version": "%s"}\\n' \\
        \$total \$kept \$((total - kept)) \$version > ${sample}.scrub.json
    """
}

workflow {
    samples = channel.fromPath(params.input, checkIfExists: true)
        .splitCsv(header: true)
        .map { row ->
            // The sample name reaches shell text above, so it is restricted here too.
            assert row.sample ==~ /[A-Za-z0-9][A-Za-z0-9._-]*/
            tuple(row.sample, file(row.fastq_1, checkIfExists: true), file(row.fastq_2, checkIfExists: true))
        }
    fasta = file("${params.refdata}/human-chm13v2/*_genomic.fna.gz", checkIfExists: true)

    INDEX_HOST(fasta)
    SCRUB(samples, INDEX_HOST.out.collect())
}
