// JACKPOT scrubber: remove human reads with Hostile (bowtie2 or minimap2).
//
// --input          CSV samplesheet with columns sample,fastq_1,fastq_2,read_type.
//                  A single-file sample has an empty fastq_2 and a read_type of
//                  long_read or short_read.
// --outdir         where scrub/ is written
// --hostile_index  directory holding the human-t2t-hla-argos985 index
//                  (`jackpot refdata fetch human-t2t-hla-argos985`); the runner
//                  sets it, a launch parameter cannot
//
// The index is T2T-CHM13v2.0 and the IPD-IMGT/HLA alleles, with the regions
// that match 985 FDA-ARGOS bacterial genomes masked. Short reads go to bowtie2
// with local alignment, so a short human stretch is enough; it also costs the
// odd non-human read. A pair is kept only if neither mate aligns. Long reads go
// to minimap2, whose index is built from the FASTA on the first long read and
// kept beside it. That build ran out of memory in a 12 GiB container VM; an
// index built elsewhere and put beside the FASTA is used as it is. Hostile runs
// with --airplane: a missing index fails the run instead of being downloaded.
//
// On 50,000 human pairs, 103 (0.21%) stayed and 4 of 1,000 E. coli pairs were
// lost: the same pairs as bowtie2 against the plain genome, so neither the HLA
// alleles nor the mask moved that fixture. Hostile's own end-to-end preset left
// 551 and lost none. Single-end, 219 of 50,000 human reads (0.44%) stayed. Long
// reads are only checked on simulated ones; their depletion is not measured.
//
// The end-to-end test and its human spike: tests/test_scrubber_run.py.

params.input = null
params.outdir = null
params.hostile_index = null

include { samplesheetRows } from '../modules/reads.nf'

// Hostile 2.0.2, pinned by digest. Not a param: a launch parameter must not
// choose what runs.
def image() {
    System.getProperty('os.arch') == 'aarch64'
        ? 'community.wave.seqera.io/library/hostile@sha256:dcf220b914c21ab3124f3b3868d946fd95012929369e770fc745b10a60cf065c'
        : 'community.wave.seqera.io/library/hostile@sha256:1c4561922d3abba6f6279dcf6cad4c2d2e71225a32271c2a794041dcfa9afb8a'
}

process INDEX_LONG {
    container image()
    cpus 4
    memory '14 GB'
    storeDir "${params.hostile_index}"

    input:
    path fasta

    output:
    path 'human-t2t-hla-argos985.mmi'

    script:
    // The name Hostile looks for beside the FASTA.
    """
    minimap2 -x map-ont -t ${task.cpus} -d human-t2t-hla-argos985.mmi ${fasta}
    """
}

process SCRUB {
    tag "${sample}"
    container image()
    cpus 4
    memory { read_type == 'long_read' ? '14 GB' : '6 GB' }
    publishDir "${params.outdir}/scrub", mode: 'copy'

    input:
    tuple val(sample), val(read_type), path(reads, stageAs: 'in_R?.fastq.gz'), path(index)

    output:
    path "${sample}*.clean.fastq.gz"
    path "${sample}.scrub.json"

    script:
    // The json is Hostile's own log, which the API reads the counts from. It
    // counts reads, so a pair is two.
    def paired = reads instanceof List && reads.size() == 2
    def align = read_type == 'long_read'
        ? '--aligner minimap2 --index human-t2t-hla-argos985.fa.gz'
        : '--aligner bowtie2 --aligner-args=--very-sensitive-local --index human-t2t-hla-argos985'
    def input = paired ? '--fastq1 in_R1.fastq.gz --fastq2 in_R2.fastq.gz' : '--fastq1 in_R1.fastq.gz'
    def rename = paired
        ? "mv in_R1.clean_1.fastq.gz ${sample}_R1.clean.fastq.gz; mv in_R2.clean_2.fastq.gz ${sample}_R2.clean.fastq.gz"
        : "mv in_R1.clean.fastq.gz ${sample}.single.clean.fastq.gz"
    def first = paired ? "${sample}_R1.clean.fastq.gz" : "${sample}.single.clean.fastq.gz"
    def per_record = paired ? 2 : 1
    """
    set -o pipefail
    export HOSTILE_CACHE_DIR=\$PWD
    hostile clean --airplane ${align} --threads ${task.cpus} ${input} --output . > ${sample}.scrub.json
    ${rename}
    total=\$((\$(gzip -dc in_R1.fastq.gz | wc -l) / 4))
    kept=\$((\$(gzip -dc ${first} | wc -l) / 4))
    # The aligner must have seen every read, or "removed" would count unread
    # ones; and what Hostile says it kept must be what it wrote.
    grep -q "\\"reads_in\\": \$((${per_record} * total))," ${sample}.scrub.json
    grep -q "\\"reads_out\\": \$((${per_record} * kept))," ${sample}.scrub.json
    """
}

workflow {
    def index = "${params.hostile_index}/human-t2t-hla-argos985"
    rows = samplesheetRows(params.input).map { row ->
        // Never guessed: the wrong aligner leaves human reads behind. A pair goes
        // to bowtie2. The runner has checked the reads against read_type.
        assert row.fastq_2 ? row.read_type != 'long_read' : row.read_type in ['long_read', 'short_read']
        row
    }.branch { row ->
        long_read: !row.fastq_2 && row.read_type == 'long_read'
        short_read: true
    }

    short_reads = rows.short_read.map { row ->
        def reads = [row.fastq_1, row.fastq_2].findAll().collect { file(it, checkIfExists: true) }
        tuple(row.sample, 'short_read', reads, file("${index}.*.bt2", checkIfExists: true))
    }

    // Built only if the run has a long read.
    INDEX_LONG(rows.long_read.take(1).map { file("${index}.fa.gz", checkIfExists: true) })
    long_reads = rows.long_read.combine(INDEX_LONG.out).map { row, mmi ->
        tuple(row.sample, 'long_read', [file(row.fastq_1, checkIfExists: true)],
            [file("${index}.fa.gz"), mmi])
    }

    SCRUB(short_reads.mix(long_reads))
}
