// JACKPOT bacterial isolate pipeline: read trimming (fastp), assembly (Shovill),
// assembly metrics (QUAST), screening of the contigs for sequences of concern
// (commec) and a MultiQC report on the reads.
//
// --input      CSV samplesheet with columns sample,fastq_1,fastq_2
// --outdir     where fastp/, assembly/<sample>/, screening/<sample>/ and multiqc/ are written
// --refdata_dir the `jackpot refdata` directory: commec/ in it holds the screening databases
// --min_length fastp --length_required
//
// The assembly/ layout is the one pipelines/bactopia/parsers/assembly.py reads.
// The backend matches output files to samples by these exact names
// (backend/result_reads.py), so change both together.
//
// Fixture: fixture/fetch.sh (Staphylococcus aureus, SRR7706409).

params.input = null
params.outdir = null
params.min_length = 15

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

workflow {
    FASTP(samplesheet(params.input))
    SHOVILL(FASTP.out.reads)
    QUAST(SHOVILL.out)
    SCREENING(SHOVILL.out)
    MULTIQC(FASTP.out.json.collect())
}
