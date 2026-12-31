// JACKPOT scrubber: remove human read pairs with Hostile (bowtie2 underneath).
//
// --input          CSV samplesheet with columns sample,fastq_1,fastq_2
// --outdir         where scrub/ is written
// --hostile_index  directory holding the human-t2t-hla-argos985 index
//                  (`jackpot refdata fetch human-t2t-hla-argos985`); the runner
//                  sets it, a launch parameter cannot
//
// The index is T2T-CHM13v2.0 and the IPD-IMGT/HLA alleles, with the regions
// that match 985 FDA-ARGOS bacterial genomes masked. A pair is kept only if
// neither mate aligns. Local alignment, so a short human stretch is enough; it
// also costs the odd non-human pair. On 50,000 human pairs, 103 (0.21%) stayed
// and 4 of 1,000 E. coli pairs were lost: the same pairs as bowtie2 against the
// plain genome, so neither the HLA alleles nor the mask moved this fixture.
// Hostile's own end-to-end preset left 551 and lost none.
//
// Hostile runs with --airplane: a missing index fails the run instead of being
// downloaded.
//
// The end-to-end test and its human spike: tests/test_scrubber_run.py.

params.input = null
params.outdir = null
params.hostile_index = null

include { samplesheet } from '../modules/reads.nf'

process SCRUB {
    tag "${sample}"
    // Hostile 2.0.2 with bowtie2 2.5.4, pinned by digest. Not a param: a launch
    // parameter must not choose what runs.
    container(System.getProperty('os.arch') == 'aarch64'
        ? 'community.wave.seqera.io/library/hostile@sha256:dcf220b914c21ab3124f3b3868d946fd95012929369e770fc745b10a60cf065c'
        : 'community.wave.seqera.io/library/hostile@sha256:1c4561922d3abba6f6279dcf6cad4c2d2e71225a32271c2a794041dcfa9afb8a')
    cpus 4
    memory '6 GB'
    publishDir "${params.outdir}/scrub", mode: 'copy'

    input:
    tuple val(sample), path(r1, stageAs: 'in_R1.fastq.gz'), path(r2, stageAs: 'in_R2.fastq.gz')
    path index

    output:
    path "${sample}_R{1,2}.clean.fastq.gz"
    path "${sample}.scrub.json"

    script:
    // The json is Hostile's own log, which the API reads the counts from. It
    // counts reads, so a pair is two.
    """
    set -o pipefail
    export HOSTILE_CACHE_DIR=\$PWD
    hostile clean --airplane --aligner bowtie2 --aligner-args=--very-sensitive-local \\
        --index human-t2t-hla-argos985 --threads ${task.cpus} \\
        --fastq1 ${r1} --fastq2 ${r2} --output . > ${sample}.scrub.json
    mv in_R1.clean_1.fastq.gz ${sample}_R1.clean.fastq.gz
    mv in_R2.clean_2.fastq.gz ${sample}_R2.clean.fastq.gz
    total=\$((\$(gzip -dc ${r1} | wc -l) / 4))
    kept=\$((\$(gzip -dc ${sample}_R1.clean.fastq.gz | wc -l) / 4))
    # The aligner must have seen every pair, or "removed" would count unread
    # ones; and what Hostile says it kept must be what it wrote.
    grep -q "\\"reads_in\\": \$((2 * total))," ${sample}.scrub.json
    grep -q "\\"reads_out\\": \$((2 * kept))," ${sample}.scrub.json
    """
}

workflow {
    samples = samplesheet(params.input)
    index = file("${params.hostile_index}/human-t2t-hla-argos985.*.bt2", checkIfExists: true)

    SCRUB(samples, index)
}
