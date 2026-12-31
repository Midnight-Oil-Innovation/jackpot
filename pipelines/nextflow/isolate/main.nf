// JACKPOT bacterial isolate pipeline: read trimming (fastp), assembly (Shovill),
// assembly metrics (QUAST), MLST, AMRFinderPlus and a MultiQC report on the reads.
//
// --input       CSV samplesheet with columns sample,fastq_1,fastq_2
// --outdir      where fastp/, assembly/<sample>/, mlst/, amrfinderplus/ and multiqc/
//               are written
// --refdata_dir the `jackpot refdata` directory: mlst/ and amrfinderplus/ in it are
//               read, never written and never downloaded
// --min_length  fastp --length_required
//
// mlst/<sample>.tsv is mlst's own output. amrfinderplus/<sample>.tsv is the raw
// `amrfinder --plus` table, with its Type column (AMR, STRESS, VIRULENCE), not
// hAMRonization's, which drops the virulence genes. Beside each is
// <sample>.versions.json: the tool's version and its database's, which only the
// process that ran the tool can tell.
//
// The assembly/ layout is the one pipelines/bactopia/parsers/assembly.py reads.
// The backend matches output files to samples by these exact names
// (backend/result_reads.py), so change both together.
//
// Fixture: fixture/fetch.sh (Staphylococcus aureus, SRR7706409).

params.input = null
params.outdir = null
params.refdata_dir = null
params.min_length = 15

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

// A database directory of the reference data tree, as a path the process can read.
def refdata(name) {
    if (!params.refdata_dir) {
        error 'refdata_dir is not set'
    }
    file("${params.refdata_dir}/${name}", checkIfExists: true)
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
    MLST(SHOVILL.out, refdata('mlst'))
    AMRFINDERPLUS(SHOVILL.out, refdata('amrfinderplus'))
    MULTIQC(FASTP.out.json.collect())
}
