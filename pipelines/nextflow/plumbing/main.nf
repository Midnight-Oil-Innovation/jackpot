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

include { samplesheet; FASTP; MULTIQC } from '../modules/reads'

workflow {
    FASTP(samplesheet(params.input))
    MULTIQC(FASTP.out.json.collect())
}
