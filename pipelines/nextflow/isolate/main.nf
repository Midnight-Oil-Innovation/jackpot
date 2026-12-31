// JACKPOT bacterial isolate pipeline: read trimming (fastp), assembly (Shovill),
// assembly metrics (QUAST), species and contamination (Kraken2, Bracken), MLST,
// AMRFinderPlus, screening of the contigs for sequences of concern (commec) and a
// MultiQC report on the reads.
//
//   --input      CSV samplesheet with the columns sample,fastq_1,fastq_2
//   --outdir     where fastp/, assembly/<sample>/, kraken2/, bracken/, mlst/,
//                amrfinderplus/, screening/<sample>/ and multiqc/ are written
//   --min_length fastp --length_required
//   --refdata    the `jackpot refdata` directory; needs kraken2-standard-8gb,
//                mlst, amrfinderplus and commec, which are read, never written and never
//                downloaded
//   --kraken2_memory_mapping
//                read Kraken2's 7.5 GB table from disk, for a container VM that
//                cannot hold it. Slower.
//   --screening  true (the default) screens the contigs with commec; false does not,
//                and then neither runs nor needs the commec database. Commec takes
//                about a day per bacterial genome, so a test run of the rest of the
//                pipeline turns it off. The backend stores a run that did as not
//                screened (never as clear) and audits the launch that did it.
//
// mlst/<sample>.tsv is mlst's own output. amrfinderplus/<sample>.tsv is the raw
// `amrfinder --plus` table, with its Type column (AMR, STRESS, VIRULENCE), not
// hAMRonization's, which drops the virulence genes. Beside each is
// <sample>.versions.json: the tool's version and the database's, which only the
// process that ran the tool can tell.
//
// The assembly/ layout is the one pipelines/bactopia/parsers/assembly.py reads,
// kraken2/ the one pipelines/grandeur/parsers/kraken2.py reads.
// The backend matches output files to samples by these exact names
// (backend/result_reads.py), so change both together.
//
// Fixture: fixture/fetch.sh (Staphylococcus aureus, SRR7706409).

params.input = null
params.outdir = null
params.refdata = null
params.min_length = 15
params.kraken2_memory_mapping = false
params.screening = true

include { samplesheet; FASTP; MULTIQC } from '../modules/reads'
include { SCREENING } from '../modules/screening'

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

// Off only when it says so: anything else, including a launcher that sets nothing, screens.
def screening_enabled() {
    params.screening.toString() != 'false'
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

// A database directory of the reference data tree, as a path the process can read.
def refdb(name) {
    if (!params.refdata) {
        error 'refdata is not set'
    }
    // Resolved, so that the container is given the directory a
    // `jackpot refdata register` link points at.
    file("${params.refdata}/${name}", checkIfExists: true).toRealPath()
}

process MLST {
    tag "${sample}"
    container 'community.wave.seqera.io/library/mlst:2.35.0--676d572b45193d77'
    cpus 2
    memory '2 GB'
    publishDir params.outdir, mode: 'copy'

    input:
    tuple val(sample), path(contigs)
    path mlst_db, stageAs: 'mlst_db'

    output:
    path "mlst/${sample}.tsv"
    path "mlst/${sample}.versions.json"

    script:
    """
    mkdir mlst
    mlst --quiet --threads ${task.cpus} \\
        --datadir mlst_db/db/pubmlst --blastdb mlst_db/db/blast/mlst.fa \\
        ${contigs} > mlst/${sample}.tsv
    # Assigned first, so a tool that cannot report its version fails the task
    # instead of recording an empty one.
    tool_version=\$(mlst --version | cut -d' ' -f2)
    database_version=\$(cat mlst_db/db/VERSION.txt)
    printf '{"tool_version": "%s", "database_version": "%s"}\\n' \\
        "\$tool_version" "\$database_version" > mlst/${sample}.versions.json
    """
}

process AMRFINDERPLUS {
    tag "${sample}"
    container 'community.wave.seqera.io/library/ncbi-amrfinderplus:4.2.7--60903f6584a51c19'
    cpus 2
    memory '4 GB'
    publishDir params.outdir, mode: 'copy'

    input:
    tuple val(sample), path(contigs)
    path amr_db, stageAs: 'amr_db'

    output:
    path "amrfinderplus/${sample}.tsv"
    path "amrfinderplus/${sample}.versions.json"

    script:
    // `jackpot refdata fetch` leaves the database unindexed, and amrfinder refuses
    // an unindexed one. An indexed one is used as it is; otherwise it is indexed in
    // a copy (+116 MB, a few seconds), because the staged directory is read-only and
    // is not ours to change. Nothing downloads: `amrfinder -u` is never run.
    """
    db=amr_db
    if [ ! -e amr_db/AMRProt.fa.phr ]; then
        cp -rL amr_db amr_db_indexed
        amrfinder_index amr_db_indexed
        db=amr_db_indexed
    fi
    mkdir amrfinderplus
    amrfinder --nucleotide ${contigs} --plus --database "\$db" --threads ${task.cpus} \\
        --output amrfinderplus/${sample}.tsv
    tool_version=\$(amrfinder --version)
    database_version=\$(cat "\$db"/version.txt)
    printf '{"tool_version": "%s", "database_version": "%s"}\\n' \\
        "\$tool_version" "\$database_version" > amrfinderplus/${sample}.versions.json
    """
}

workflow {
    FASTP(samplesheet(params.input))
    SHOVILL(FASTP.out.reads)
    QUAST(SHOVILL.out)
    def db = refdb('kraken2-standard-8gb')
    // After the assemblies: a small container VM cannot hold both at once.
    KRAKEN2(FASTP.out.reads, db, SHOVILL.out.collect().map { true })
    lengths = FASTP.out.json.map { tuple(it.name - '.fastp.json', bracken_read_length(it)) }
    BRACKEN(KRAKEN2.out.join(lengths), db)
    MLST(SHOVILL.out, refdb('mlst'))
    AMRFINDERPLUS(SHOVILL.out, refdb('amrfinderplus'))
    if (screening_enabled()) {
        SCREENING(SHOVILL.out)
    }
    MULTIQC(FASTP.out.json.collect())
}
