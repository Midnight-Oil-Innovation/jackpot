// commec screening of assembled contigs (spec #451, ticket #469), shared by every
// in-repo pipeline that assembles. The including pipeline sets params.outdir.
//
// Flags only: a flag, or a failure of this process, never stops the run or hides
// its other outputs. A process that fails leaves no file, and the backend then
// records the sample as NOT screened rather than as clear.
//
// Every stage runs. commec's own --skip-tx and --skip-nt switches are never passed,
// so a "Pass" means all four searches ran; the backend checks that against the
// result file instead of trusting this script.
//
// commec refuses any query over 100,000 bp, so contigs are cut into windows first
// (split_contigs.py). The published file carries the window names the backend reads
// positions back from.

params.refdata = null

// The commec image is published for amd64 only.
def commec_platform() {
    System.getProperty('os.arch') == 'aarch64' ? '--platform linux/amd64' : ''
}

process SCREEN_CONTIGS {
    tag "${sample}"
    container 'quay.io/biocontainers/commec:2.1.0--pyhdfd78af_0'
    containerOptions commec_platform()
    cpus 4
    // The protein and nucleotide databases are memory-mapped, so more memory is faster
    // rather than required.
    memory '8 GB'
    // ponytail: one screen at a time, as for assembly; raise on a machine with memory for more.
    maxForks 1
    errorStrategy 'ignore'
    publishDir params.outdir, mode: 'copy'

    input:
    tuple val(sample), path(contigs)
    path splitter
    path db, stageAs: 'commec_db'

    output:
    path "screening/${sample}/${sample}.commec.json"

    script:
    """
    python3 ${splitter} ${contigs} windows.fa
    commec screen --databases ${db} --threads ${task.cpus} --output out/ windows.fa
    mkdir -p screening/${sample}
    cp out/windows.output.json screening/${sample}/${sample}.commec.json
    """
}

// The database is looked for once, here, so a missing one stops the run before any
// compute rather than after Shovill. The backend checks the same thing at launch.
workflow SCREENING {
    take:
    contigs  // (sample, contigs.fa)

    main:
    if (!params.refdata) {
        error 'refdata is not set'
    }
    // Resolved, so that the container is given the directory a
    // `jackpot refdata register` link points at.
    database = file("${params.refdata}/commec", checkIfExists: true, type: 'dir').toRealPath()
    SCREEN_CONTIGS(contigs, file("${moduleDir}/split_contigs.py", checkIfExists: true), database)
}
