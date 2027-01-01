# Reproducible benchmark inputs

This directory defines the exact input bytes for the current SequAnom benchmark campaign (26 December 2026). All large data and third-party sequence-derived artefacts are local, ignored by Git, and reconstructed from public pinned sources. The repository tracks the preparation scripts, source manifest and compact metadata only. The benchmark uses public reference cell lines, not patient samples or a clinical diagnostic dataset.

## Restore or check

Run from the repository root under Linux/WSL, using CPython 3.10.6 with zlib 1.2.11 for byte-identical gzip output:

    python3 data/prepare.py
    python3 data/prepare.py --verify-only
    python3 data/prepare.py --smoke

The first command downloads only the required source archives/FASTQ prefixes, checks SHA-256 and sizes, and derives the deterministic inputs. Existing verified files are reused; a different file at a pinned path is refused rather than overwritten. A clean checkout needs network access and approximately 1 GB of final data plus temporary working space (allow 2-3 GB). Full regeneration parses the archived 201.9 MB compressed ClinVar file and scans one million reads with independent reference motif matching; expect several minutes. The verification command reads every required file; an optional local tool or original release note is verified when present. The smoke uses a temporary directory and downloads only the orthogonal archive, ClinVar MD5, and ten read records from one run in each replicate; it also recreates synthetic inputs.

Original FASTQ prefixes were created via gzip.GzipFile(filename="", mtime=0), level 9 for replicate 1 and infrastructure prefixes, level 4 for replicate 2. The manifest records both compressed and decoded SHA-256 plus the first-ten-record decoded hash. Different compression libraries can produce identical decoded FASTQ but different compressed bytes: the preparer deliberately rejects nonidentical compressed output (historical gzip timings/byte sizes would otherwise be incomparable). Use the pinned runtime to reproduce the benchmark files exactly. No full FASTQ originals were downloaded: ENA MD5 values in the provenance describe the complete source runs, not these deterministic prefixes.

## Data layout

| Local path | Contents |
|---|---|
| prepared/replicate1 | Technical replicate 1: 100,000 pairs per sample, both mates in gzip, byte-identical concatenated R1-then-R2 FASTQ streams (200,000 reads; 74,047,136 / 74,055,304 bytes), the 26-target panel, independent Q25 and earlier central-base reference checks, MutScan CSV, deterministic synthetic 2k/10k inputs and manifest. |
| prepared/replicate2 | Technical replicate 2: 250,000 pairs per sample, both mates, R1-then-R2 uncompressed FASTQ (500,000 reads; 185,428,144 / 185,458,236 bytes), nested 26/1k/10k/100k catalogues, mapping provenance, independent exact 10k/100k reference checks, 26-panel truth and coverage, MutScan CSVs. |
| prepared/infra | Mixed 58-target catalogue (32 synthetic +26 validated reference targets), synthetic10k, public read prefixes 1k/10k pairs, expanded 1,026-target update catalogue. |
| prepared/seed | Deterministic 1,000-target synthetic seed workload and 200 reads. |
| fixtures | Only compact metadata, historical expected input manifests, synthetic truth and pinned comparator environment specification. |


## Sources and deterministic selection

- SEQC2 public HCC1395 and HCC1395BL AmpliSeq technical replicates: study [SRP162370](https://www.ebi.ac.uk/ena/browser/view/SRP162370), runs [SRR8955955](https://www.ebi.ac.uk/ena/browser/view/SRR8955955), [SRR8955956](https://www.ebi.ac.uk/ena/browser/view/SRR8955956), [SRR8955957](https://www.ebi.ac.uk/ena/browser/view/SRR8955957), [SRR8955958](https://www.ebi.ac.uk/ena/browser/view/SRR8955958). Each of eight exact download URLs, prefix counts, hashes and gzip settings is in manifest.json.
- Orthogonal AmpliSeq validation [study resources](https://sites.google.com/view/seqc2/home/data-analysis/high-confidence-somatic-snv-and-indel-v1-2/orthogonal-validations), [public archive](https://drive.google.com/file/d/11sDkBGnlP1L_qtkDqfAf6OrZ1Tx09RvJ/view), exact archive SHA256 pinned. Only the regular member AmpliSeq.SNV.ValidationAnnotation.tsv is extracted, no archived code executed. Official download endpoint checked by smoke.
- SEQC2 truth [v1.2.1 GRCh38 high-confidence SNV VCF](https://ftp-trace.ncbi.nlm.nih.gov/ReferenceSamples/seqc/Somatic_Mutation_WG/release/v1.2.1/high-confidence_sSNV_in_HC_regions_v1.2.1.vcf.gz), [publication DOI](https://doi.org/10.1038/s41587-021-00993-6), [open full text](https://pmc.ncbi.nlm.nih.gov/articles/PMC8532138/).
- UCSC hg38/GRCh38 [chr17](https://hgdownload.soe.ucsc.edu/goldenPath/hg38/chromosomes/chr17.fa.gz), [chr19](https://hgdownload.soe.ucsc.edu/goldenPath/hg38/chromosomes/chr19.fa.gz), [chr22](https://hgdownload.soe.ucsc.edu/goldenPath/hg38/chromosomes/chr22.fa.gz); exact compressed hashes pinned.
- ClinVar [GRCh38 archive dated 2026-12-08](https://ftp.ncbi.nlm.nih.gov/pub/clinvar/vcf_GRCh38/archive_2.0/2026/clinvar_20261208.vcf.gz), [official MD5](https://ftp.ncbi.nlm.nih.gov/pub/clinvar/vcf_GRCh38/archive_2.0/2026/clinvar_20261208.vcf.gz.md5); expected MD5 9ffe0ba7ba1cfcd6081e6c8afebdc994 and SHA256 in manifest. No "latest" URL.

The panel derivation uses the published orthogonal YES/NO labels, minimum source tumor/normal depth 100, normal ALT fraction ≤0.005, positive tumor ALT fraction ≥0.1 and truth-set membership, negative tumor ALT fraction ≤0.005 and absence from the truth-set. Each 61-base context is checked against the pinned reference. These labels remain fixed; 21 tumor-positive, 5 tumor-negative and 26 normal-negative. The larger catalogues contain this same panel plus 974 / 9,974 / 99,974 unlabeled real ClinVar biallelic SNVs, selected independently of predictions by deterministic salted SHA256 rank within each of chr17/19/22, validated REF and context, deduplicated genomic identities. The fixed salt used by the preparation script is retained to reproduce the same selection hashes. All sequences and derived variant-level records remain outside Git history.

The direct reference motif checker examines every 31-base window in both orientations with Phred ≥25 on all positions, excludes mixed same-read evidence from unambiguous counts and discordant mates from pair depth. Callability is defined independently of truth and ALT presence by ≥10 unambiguous pairs; the extra ClinVar records are never treated as true/false negatives. This verifies evidence counts, not genomic locus specificity or clinical accuracy.

## MutScan benchmark environment

For MutScan 1.14.1 on Linux-64, create the comparator environment using the pinned package URLs:

    conda create -p "$PWD/data/sources/tools/mutscan-env" --file data/fixtures/mutscan-conda-explicit.txt
    sha256sum data/sources/tools/mutscan-env/bin/mutscan

The expected binary SHA256 is 93653dfeef605b7de00af0f65284ece0924554a641e4471dd510e0065ba613e3; the exact Bioconda archive/source tag metadata is in manifest.json. Installation of these tools is separate from data preparation and does not run benchmark workload. Tool archives are not redistributed by Git.

Source availability and smoke results: source_audit.json. Local checksums and byte counts are in manifest.json, generated from the original measured inputs. Published source terms remain applicable; the project does not relicense these data.

## Additional indel inputs (27 December 2026)

Prepare mixed catalogs and the INDEL panel using the [benchmark guide](../benchmark/README.md).

Additional source: [SEQC2 sINDEL v1.2.1](https://ftp-trace.ncbi.nlm.nih.gov/ReferenceSamples/seqc/Somatic_Mutation_WG/release/v1.2.1/high-confidence_sINDEL_in_HC_regions_v1.2.1.vcf.gz), SHA-256 `db7dc8be2ec04bab830ff1411146c7d538c217ff684e874b85d98a3dbbda91cf`. The independent panel uses AmpliSeq.INDEL.ValidationAnnotation.tsv from the pinned archive and hg38 context slices from UCSC API; selection and context hashes are retained in the panel result.
