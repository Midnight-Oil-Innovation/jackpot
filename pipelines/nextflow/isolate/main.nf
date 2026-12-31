// JACKPOT bacterial isolate pipeline: read trimming (fastp), assembly (Shovill),
// assembly metrics (QUAST), species and contamination (Kraken2, Bracken) and a
// MultiQC report on the reads.
//
// --input       CSV samplesheet with columns sample,fastq_1,fastq_2
// --outdir      where fastp/, assembly/<sample>/, kraken2/, bracken/ and
//               multiqc/ are written
// --min_length  fastp --length_required
// --refdata_dir the `jackpot refdata` directory; needs kraken2-standard-8gb
// --kraken2_memory_mapping
//               read Kraken2's 7.5 GB table from disk, for a container VM that
//               cannot hold it. Slower.
//
// The assembly/ layout is the one pipelines/bactopia/parsers/assembly.py reads,
// kraken2/ the one pipelines/grandeur/parsers/kraken2.py reads.
// The backend matches output files to samples by these exact names
// (backend/result_reads.py), so change both together.
//
// Fixture: fixture/fetch.sh (Staphylococcus aureus, SRR7706409).

params.input = null
params.outdir = null
params.min_length = 15
params.refdata_dir = null
params.kraken2_memory_mapping = false

include { samplesheet; FASTP; MULTIQC } from '../modules/reads'

// Shovill and QUAST are published for amd64 only.
def amd64() {
    System.getProperty('os.arch') == 'aarch64' ? '--platform linux/amd64' : ''
}

process SHOVILL {
    tag "${sample}"
    container 'community.wave.seqera.io/library/shovill:1.4.2--eab27bd761ae82ef'
    containerOptions amd64()
    cpus 4
    // Shovill's own minimum, whatever the genome size. The container VM must have
    // more than this, or Shovill refuses to start.
    memory '8 GB'
    // ponytail: one assembly at a time, so a small container VM is not overrun.
    // Raise on a machine with memory for more.
    maxForks 1
    publishDir params.outdir, mode: 'copy'

    input:
    tuple val(sample), path(r1), path(r2)

    output:
    tuple val(sample), path("assembly/${sample}/shovill/${sample}.contigs.fa")

    script:
    """
    shovill --R1 ${r1} --R2 ${r2} --outdir shovill --cpus ${task.cpus} --ram ${task.memory.toGiga()}
    mkdir -p assembly/${sample}/shovill
    cp shovill/contigs.fa assembly/${sample}/shovill/${sample}.contigs.fa
    """
}

process QUAST {
    tag "${sample}"
    container 'community.wave.seqera.io/library/quast:5.3.0--755a216045b6dbdd'
    containerOptions amd64()
    cpus 2
    memory '2 GB'
    publishDir params.outdir, mode: 'copy'

    input:
    tuple val(sample), path(contigs)

    output:
    path "assembly/${sample}/quast/report.tsv"

    script:
    """
    quast.py --threads ${task.cpus} --no-html --no-plots --output-dir quast ${contigs}
    mkdir -p assembly/${sample}/quast
    cp quast/report.tsv assembly/${sample}/quast/report.tsv
    """
}

def memory_mapping() {
    params.kraken2_memory_mapping.toString().toBoolean()
}

process KRAKEN2 {
    tag "${sample}"
    container(System.getProperty('os.arch') == 'aarch64'
        ? 'community.wave.seqera.io/library/kraken2_coreutils_pigz:7d7b46e5b5cc0202'
        : 'community.wave.seqera.io/library/kraken2_coreutils_pigz:b111fc3860b64b23')
    cpus 4
    // The database table is 7.5 GiB and is held in memory unless mapped.
    memory { memory_mapping() ? '4 GB' : '9 GB' }
    maxForks 1
    publishDir params.outdir, mode: 'copy'

    input:
    tuple val(sample), path(r1), path(r2)
    path db, stageAs: 'db'
    val after

    output:
    tuple val(sample), path("kraken2/${sample}_report.txt")

    script:
    def mmap = memory_mapping() ? '--memory-mapping' : ''
    """
    mkdir kraken2
    kraken2 --db db --threads ${task.cpus} ${mmap} --paired --gzip-compressed \\
        --report kraken2/${sample}_report.txt --output - ${r1} ${r2}
    """
}

// Most reads of a pure isolate stop above species in the Kraken2 report. Bracken
// redistributes them, and its report is what species and contamination come from.
process BRACKEN {
    tag "${sample}"
    container(System.getProperty('os.arch') == 'aarch64'
        ? 'community.wave.seqera.io/library/bracken:3.1--3287c99a4d3dc4df'
        : 'community.wave.seqera.io/library/bracken:3.1--6021086a4063653d')
    cpus 1
    memory '1 GB'
    publishDir params.outdir, mode: 'copy'

    input:
    tuple val(sample), path(report, stageAs: 'kraken2_report.txt'), val(read_length)
    path db, stageAs: 'db'

    output:
    path "bracken/${sample}_report.txt"

    script:
    """
    mkdir bracken
    bracken -d db -i ${report} -r ${read_length} -l S -o bracken.tsv -w bracken/${sample}_report.txt
    """
}

// The database has Bracken distributions for these read lengths only.
def bracken_read_length(fastp_json) {
    def mean = new groovy.json.JsonSlurper().parseText(fastp_json.text).summary.after_filtering.read1_mean_length
    [50, 75, 100, 150, 200, 250, 300].min { (it - mean).abs() }
}

workflow {
    FASTP(samplesheet(params.input))
    SHOVILL(FASTP.out.reads)
    QUAST(SHOVILL.out)
    // Resolved, so that the container is given the directory a
    // `jackpot refdata register` link points at.
    def db = file("${params.refdata_dir}/kraken2-standard-8gb", checkIfExists: true).toRealPath()
    // After the assemblies: a small container VM cannot hold both at once.
    KRAKEN2(FASTP.out.reads, db, SHOVILL.out.collect().map { true })
    lengths = FASTP.out.json.map { tuple(it.name - '.fastp.json', bracken_read_length(it)) }
    BRACKEN(KRAKEN2.out.join(lengths), db)
    MULTIQC(FASTP.out.json.collect())
}
