// JACKPOT metagenomics pipeline: read trimming (fastp), classification (Kraken2),
// abundance estimation (Bracken) and a MultiQC report on the reads.
//
// --input        CSV samplesheet with columns sample,fastq_1,fastq_2
// --outdir       where fastp/, kraken2/, bracken/ and multiqc/ are written
// --refdata      the reference data directory (`jackpot refdata`); the local runner
//                sets it. The database used is <refdata>/kraken2-standard-8gb
// --min_length   fastp --length_required
// --read_length  Bracken -r. One of the distributions the database ships:
//                50, 75, 100, 150, 200, 250 or 300
// --memory_mapping  true to run Kraken2 with --memory-mapping, for a container VM
//                that cannot hold the 7.5 GiB index in memory
// --assemble     true to assemble each sample with MEGAHIT and report the contig N50
//                and the share of reads that map back to the contigs. Default false:
//                it costs minutes and a few GB per sample
//
// The samplesheet carries a fourth column, `scrubbed`, that the platform fills in:
// `true` for a sample whose reads the scrubber has cleaned. Only those get a k-mer
// vector (kmer/<sample>.kmer.json), because a vector built from reads that still hold
// human sequence would carry it into a stored feature. This pipeline neither removes
// human reads nor checks that they are gone.
//
// The kraken2/ and bracken/ file names are the ones pipelines/pipelines/taxprofiler
// reads, and backend/result_reads.py matches output files to samples by these
// exact names: change them together.
//
// Fixtures: fixture/README.md.

params.input = null
params.outdir = null
params.refdata = null
params.min_length = 15
params.read_length = 150
params.memory_mapping = false
params.assemble = false

include { samplesheet; FASTP; MULTIQC } from '../modules/reads'

// Kraken2 and Bracken are published for both architectures, as different images.
def arm() {
    System.getProperty('os.arch') == 'aarch64'
}

// A database name has no underscore: the taxprofiler parsers cut a file name at
// the last one.
def database() {
    'kraken2-standard-8gb'
}

process KRAKEN2 {
    tag "${sample}"
    container(arm()
        ? 'community.wave.seqera.io/library/kraken2_coreutils_pigz:7d7b46e5b5cc0202'
        : 'community.wave.seqera.io/library/kraken2_coreutils_pigz:b111fc3860b64b23')
    cpus 4
    // The index is 7.5 GiB and is read into memory unless --memory-mapping.
    memory '10 GB'
    // ponytail: one at a time, so two copies of the index are never resident.
    maxForks 1
    publishDir params.outdir, mode: 'copy'

    input:
    tuple val(sample), path(r1), path(r2)
    path db

    output:
    tuple val(sample), path("kraken2/${sample}_${database()}.kraken2.report.txt"), emit: report
    path "kraken2/${sample}.kraken2.version"

    script:
    def mapping = params.memory_mapping == true ? '--memory-mapping' : ''
    """
    mkdir kraken2
    kraken2 --db ${db} --threads ${task.cpus} --paired ${mapping} \\
        --report kraken2/${sample}_${database()}.kraken2.report.txt --output /dev/null \\
        ${r1} ${r2}
    kraken2 --version | head -n 1 > kraken2/${sample}.kraken2.version
    """
}

process BRACKEN {
    tag "${sample}"
    container(arm()
        ? 'community.wave.seqera.io/library/bracken:3.1--3287c99a4d3dc4df'
        : 'quay.io/biocontainers/bracken:3.1--h9948957_0')
    cpus 1
    memory '2 GB'
    publishDir params.outdir, mode: 'copy'

    input:
    tuple val(sample), path(report)
    path db

    output:
    path "bracken/${sample}_${database()}.bracken.tsv"
    path "bracken/${sample}.bracken.version"

    script:
    // Coerced so a launch parameter can only ever be a number in the shell.
    def read_length = params.read_length as Integer
    assert read_length in [50, 75, 100, 150, 200, 250, 300]
    """
    mkdir bracken
    bracken -d ${db} -i ${report} -o bracken/${sample}_${database()}.bracken.tsv \\
        -r ${read_length} -l S -t 10
    bracken -v > bracken/${sample}.bracken.version
    """
}

// Six-mer frequencies of the sample's reads: bin/kmer_vector.py explains the vector.
process KMER_VECTOR {
    tag "${sample}"
    container 'python:3.12.16-slim'
    cpus 1
    memory '1 GB'
    publishDir "${params.outdir}/kmer", mode: 'copy'

    input:
    tuple val(sample), path(r1), path(r2)
    path script

    output:
    path "${sample}.kmer.json"

    script:
    """
    python3 -I ${script} ${r1} ${r2} ${sample}.kmer.json
    """
}

// MEGAHIT is published for both architectures, as different tags.
process MEGAHIT {
    tag "${sample}"
    container(arm()
        ? 'quay.io/biocontainers/megahit:1.2.10--h9175b6a_0-arm64'
        : 'quay.io/biocontainers/megahit:1.2.10--hcc1e4c6_0')
    cpus 4
    memory '8 GB'
    // ponytail: one at a time; an assembly is the heaviest step here.
    maxForks 1
    publishDir "${params.outdir}/megahit", mode: 'copy', pattern: '*.contigs.fa.gz'

    input:
    tuple val(sample), path(r1), path(r2)

    output:
    tuple val(sample), path("${sample}.contigs.fa.gz"), path("${sample}.megahit.version"), emit: contigs

    script:
    // Nine tenths of what the task may use, in bytes, for MEGAHIT's graph.
    def bytes = task.memory.toBytes().intdiv(10) * 9
    """
    megahit -1 ${r1} -2 ${r2} -t ${task.cpus} -m ${bytes} -o assembly --out-prefix ${sample}
    gzip -c assembly/${sample}.contigs.fa > ${sample}.contigs.fa.gz
    megahit --version | awk '{sub(/^v/, "", \$NF); print \$NF}' > ${sample}.megahit.version
    """
}

// The contig N50, and the share of reads that map back onto the contigs, which is
// what "went into the assembly" can mean without MEGAHIT's own bookkeeping.
process ASSEMBLY_STATS {
    tag "${sample}"
    container 'community.wave.seqera.io/library/bowtie2_htslib_samtools_pigz:6b1d52d30298d2b2'
    cpus 4
    memory '4 GB'
    publishDir "${params.outdir}/megahit", mode: 'copy'

    input:
    tuple val(sample), path(r1), path(r2), path(contigs), path(version)

    output:
    path "${sample}.assembly.json"

    script:
    """
    set -o pipefail
    gzip -dc ${contigs} > contigs.fa
    awk '/^>/ {if (l) print l; l = 0; next} {l += length(\$0)} END {if (l) print l}' contigs.fa \\
        | sort -rn > lengths.txt
    read -r n bases n50 <<< "\$(awk '{L[NR] = \$1; t += \$1} END {for (i = 1; i <= NR; i++) {c += L[i]; if (2 * c >= t) {n50 = L[i]; break}} print NR + 0, t + 0, n50 + 0}' lengths.txt)"
    if [ "\$n" -gt 0 ]; then
        bowtie2-build --threads ${task.cpus} contigs.fa contigs > /dev/null
        bowtie2 -p ${task.cpus} -x contigs -1 ${r1} -2 ${r2} 2> bowtie2.log | samtools view -b -o aln.bam -
        reads=\$(samtools view -c -F 2304 aln.bam)
        mapped=\$(samtools view -c -F 2308 aln.bam)
    else
        reads=\$((\$(gzip -dc ${r1} | wc -l) / 4 + \$(gzip -dc ${r2} | wc -l) / 4))
        mapped=0
    fi
    printf '{"tool": "megahit", "tool_version": "%s", "contigs": %d, "bases": %d, "n50": %d, "reads": %d, "reads_in_contigs": %d}\\n' \\
        "\$(cat ${version})" \$n \$bases \$n50 \$reads \$mapped > ${sample}.assembly.json
    """
}

workflow {
    db = file("${params.refdata}/${database()}", checkIfExists: true, type: 'dir')
    FASTP(samplesheet(params.input))
    KRAKEN2(FASTP.out.reads, db)
    BRACKEN(KRAKEN2.out.report, db)

    scrubbed = channel.fromPath(params.input, checkIfExists: true)
        .splitCsv(header: true)
        .filter { row -> row.scrubbed == 'true' }
        .map { row -> tuple(row.sample) }
    KMER_VECTOR(FASTP.out.reads.join(scrubbed), file("${projectDir}/bin/kmer_vector.py", checkIfExists: true))

    if (params.assemble == true) {
        MEGAHIT(FASTP.out.reads)
        ASSEMBLY_STATS(FASTP.out.reads.join(MEGAHIT.out.contigs))
    }
    MULTIQC(FASTP.out.json.collect())
}
