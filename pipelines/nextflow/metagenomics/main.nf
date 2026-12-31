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

workflow {
    db = file("${params.refdata}/${database()}", checkIfExists: true, type: 'dir')
    FASTP(samplesheet(params.input))
    KRAKEN2(FASTP.out.reads, db)
    BRACKEN(KRAKEN2.out.report, db)
    MULTIQC(FASTP.out.json.collect())
}
