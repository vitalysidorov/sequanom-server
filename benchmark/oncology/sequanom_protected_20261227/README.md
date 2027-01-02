# Latest benchmark results (27 December 2026)

Only the latest speed and accuracy measurements are retained here. The tested application image is identified in [configuration.json](measured/configuration.json). These are archived observations of the protected build, not a fresh run of the eventual release tag.

The retained 100,000-target SNV and mixed catalogs each contain five unlabeled SNVs whose signatures also occur in the opposite context. The stricter SNV validator rejects these catalogs. To reproduce the archived inputs and measurements unchanged, use the v1.0.0 source tag in an isolated environment. For new experiments, exclude indistinguishable targets, record the resulting catalog size and checksum, and report new measurements. The original measurements and checksums remain unchanged.

## Method

Ryzen 3 2200U, 2 cores / 4 threads, Windows/WSL2. Isolated local Docker Compose, Keycloak JWT and named Redis ACL, loopback HTTP. Client wall time includes request/response, but excludes OAuth token acquisition. SequAnom uses a warm prebuilt catalog; MutScan 1.14.1 uses a fresh CLI process (four threads, 3,500,000 KiB address-space cap) including catalog preparation. These are different workflows, not isolated algorithm CPU timings. All samples are synthetic or public SEQC2 reference cell lines, not patients.

## Speed

SEQC2 replicate 2 (500,000 reads per sample, two timed repeats):

| Targets | SNV tumor / normal, s | Mixed tumor / normal, s |
|---:|---:|---:|
| 26 | 5.477 / 4.759 | - |
| 1,000 | 3.781 / 4.495 | 3.997 / 5.152 |
| 10,000 | 4.645 / 5.055 | 4.730 / 5.631 |
| 100,000 | 8.107 / 8.395 | 6.544 / 6.489 |

Replicate 1 (26 SNVs, 200,000 reads/sample): 2.324 / 1.519 s. Raw [rep1](measured/rep1/summary.json), [rep2](measured/rep2/summary.json), [mixed](measured/mixed/timings.json).

Mixed synthetic 100,000 reads (two warm SequAnom repeats, one fresh MutScan run):

| Targets | SequAnom median, s | MutScan, s | TP/FP/FN/TN (both) | F1 (both) |
|---:|---:|---:|---|---:|
| 26 | 1.126 | 4.508 | 13/0/0/13 | 1.000 |
| 1,000 | 1.480 | 34.030 | 13/0/0/987 | 1.000 |
| 10,000 | 2.774 | 10.915 | 13/0/0/9987 | 1.000 |

[SequAnom](measured/synthetic/report/seq_summary.json) · [MutScan](measured/mutscan/synthetic/mutscan_summary.json). MutScan uses different candidate strategies above 5k entries. A new real SNV/mixed scale comparison was not made; no ratios are claimed for that series.

Independent thirteen-INDEL panel, one run per sample:

| Replicate | SequAnom tumor/normal, s | MutScan tumor/normal, s |
|---|---:|---:|
| 1 (200k reads/sample) | 1.371 / 2.104 | 5.640 / 6.029 |
| 2 (500k reads/sample) | 4.337 / 4.974 | 13.789 / 13.503 |

Bloom prefilter on/off: 2k reads .04386 / 3.37961 s; 10k reads .11512 / 16.92621 s; all 12 scans retain identical evidence. [Raw runs](measured/presence/runs.json).

## Accuracy

Only assessable labeled sample-target pairs; a positive call requires at least three ALT reads. Callability requires at least ten unambiguous Q25 pairs (motif-depth proxy). Unlabeled ClinVar or low-depth targets are not negatives.

| Dataset | Tool | TP | FP | FN | TN | Recall | Precision | F1 | Unassessed |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| SNV rep1 | SequAnom | 13 | 3 | 3 | 23 | .8125 | .8125 | .8125 | 10 |
| SNV rep2 | SequAnom | 18 | 3 | 1 | 25 | .9474 | .8571 | .9000 | 5 |
| Mixed rep2 | SequAnom | 19 | 3 | 1 | 26 | .9500 | .8636 | .9048 | 191 |
| 13 INDEL rep1 | SequAnom | 7 | 0 | 1 | 6 | .8750 | 1.0000 | .9333 | 12 |
| 13 INDEL rep1 | MutScan native | 8 | 1 | 0 | 5 | 1.0000 | .8889 | .9412 | 12 |
| 13 INDEL rep2 | SequAnom | 10 | 0 | 0 | 10 | 1.0000 | 1.0000 | 1.0000 | 6 |
| 13 INDEL rep2 | MutScan native | 10 | 2 | 0 | 8 | 1.0000 | .8333 | .9091 | 6 |

Exact agreement with independent Q25 reference matching: 444,104/444,104 repeated SNV tuples, 444,000/444,000 mixed tuples, 52/52 independent INDEL panel tuples and 22,052/22,052 synthetic mixed tuples. [Panel](measured/panel/panel_summary.json) · [MutScan panel](measured/mutscan/panel/summary.json) · [Mixed reference check](measured/mixed/oracle_summary.json). The 100k mixed catalog contains 5,000 indels; no assessable deletion labels in the three-chromosome mixed cohort, hence the independent INDEL panel. Native MutScan and exact Q25 matching have different criteria. This is not clinical accuracy, coverage, or diagnostic validation.

## Reproduction

[Instructions and pinned inputs](../../README.md). [SHA-256 checksums](SHA256SUMS.txt) cover retained measurement files. The configuration preserves the original image identifiers; the archived result set is intentionally limited to speed and accuracy.
