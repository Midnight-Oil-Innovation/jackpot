// JACKPOT plumbing pipeline: read trimming (fastp) and a MultiQC report.
// The permanent smoke test of the upload, launch, run path.
//
// --input      CSV samplesheet with columns sample,fastq_1,fastq_2
// --outdir     where fastp/ and multiqc/ are written
// --min_length fastp --length_required
//
// Fixture: fixture/ holds the first 1000 read pairs of public run SRR2584863
// (Escherichia coli B str. REL606, Illumina paired-end).

params.input = null
params.outdir = null
params.min_length = 15

process FASTP {
    tag "${sample}"
    container(System.getProperty('os.arch') == 'aarch64'
        ? 'community.wave.seqera.io/library/fastp:1.4.0--39bad1c703aea2ba'
        : 'community.wave.seqera.io/library/fastp:1.4.0--df415eab5e33cb11')
    cpus 2
    memory '2 GB'
    publishDir "${params.outdir}/fastp", mode: 'copy'

    input:
    tuple val(sample), path(r1, stageAs: 'in_R1.fastq.gz'), path(r2, stageAs: 'in_R2.fastq.gz')

    output:
    path "${sample}.fastp.json", emit: json
    path "${sample}_R*.trimmed.fastq.gz"

    script:
    // Coerced so a launch parameter can only ever be a number in the shell.
    def min_length = params.min_length as Integer
    """
    fastp --thread ${task.cpus} --length_required ${min_length} \\
        -i ${r1} -I ${r2} \\
        -o ${sample}_R1.trimmed.fastq.gz -O ${sample}_R2.trimmed.fastq.gz \\
        --json ${sample}.fastp.json --html ${sample}.fastp.html
    """
}

process MULTIQC {
    container 'multiqc/multiqc:v1.33'
    cpus 1
    memory '1 GB'
    publishDir "${params.outdir}/multiqc", mode: 'copy'

    input:
    path reports

    output:
    path 'multiqc_report.html'
    path 'multiqc_data'

    script:
    // Sample names come from the report file names: every sample's reads are
    // staged under the same two names, so the names inside the reports collide.
    // Only our suffix is removed; the default cleaning also cuts sample ids at
    // strings such as ".sorted", and results are matched to samples by id.
    """
    multiqc --cl-config '{use_filename_as_sample_name: true, fn_clean_exts: [".fastp.json"], fn_clean_trim: []}' .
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

    FASTP(samples)
    MULTIQC(FASTP.out.json.collect())
}
