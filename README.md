# SequAnom Server

[![CI](https://github.com/vitalysidorov/sequanom-server/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/vitalysidorov/sequanom-server/actions/workflows/ci.yml)
[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.25877767.svg)](https://doi.org/10.5281/zenodo.25877767)

SequAnom Server is a service for research screening of known SNVs, pure short insertions/deletions (1-50 bases), and contiguous equal-length substitution blocks (up to 50 bases) directly from FASTQ. It is designed for laboratories and research teams that repeatedly analyze samples against a shared, versioned variant catalog: researchers submit FASTQ through the web interface, lightweight client scripts or API, while processing runs on a central server. The service supports concurrent requests and returns REF, ALT and ambiguous read evidence in JSON. For individual local analysis without server infrastructure, the complementary edition is [SequAnom CLI](https://github.com/vitalysidorov/sequanom-cli). Research use only, not clinical diagnosis or discovery of new variants.

Release [v1.0.1](https://github.com/vitalysidorov/sequanom-server/releases/tag/v1.0.1) | [Changelog](CHANGELOG.md) | [DOI v1.0.1: 10.5281/zenodo.25896618](https://doi.org/10.5281/zenodo.25896618)

[Русский](README.ru.md) | [Guide](docs/GUIDE.md) | [MIT](LICENSE) | [Citation](CITATION.cff)

## Architecture

- Java 21 / Spring Boot: streaming FASTQ, canonical exact 31-mer seeds, full allele-spanning verification for longer signatures, Q ≥ 25 throughout the signature, per-read deduplication. ALT threshold: three reads.
- Redis: shared REF/ALT index and Bloom filter to skip absent keys; unavailable filters fall back to exact lookups.
- Two catalog slots: build in the inactive slot, then publish atomically. In-flight requests retain their version. FASTQ is not stored; replicas share Redis.
- Keycloak / Spring Security: JWT role separation for analysis and catalog management, bounded streaming input and admission control. Kubernetes uses HTTPS ingress and internal Redis mTLS.

[Architecture details](docs/GUIDE.md#architecture)

## Default configuration

Docker Compose: 4 workers, scan batch 128, index batch 256, Redis limited to 512 MiB (`noeviction`). Kubernetes: 2 workers per pod, batches 128/256, HPA 1-2 pods locally (up to 5 in the server template). [Configuration](docs/GUIDE.md#configuration) | [Kubernetes](docs/GUIDE.md#kubernetes)

## Speed and accuracy

Archived protected-build measurements (27 December 2026, before v1.0.1): 100k SNVs, 500k reads/sample, 8.107/8.395 s (tumor/normal); mixed catalog 6.544/6.489 s. Full timing, TP/FP/FN/TN, recall, precision and F1 tables, MutScan comparison and independent reference-check results: [results](benchmark/oncology/sequanom_protected_20261227/README.md). [Reproduction](benchmark/README.md). Not clinical validation.

## Usage

[Quick start: installation, synthetic example and remote access](docs/QUICKSTART.md). To run a private instance, use Docker Compose v2 and Python 3 from the project root in Linux/WSL2:

```bash
bash scripts/compose_up.sh
```

Open the Keycloak admin console at http://127.0.0.1:18090 and follow the [account setup instructions](docs/QUICKSTART.md#3-create-two-human-users). Assign `catalog-admin` for catalog publication and `researcher` for analysis. Open the research UI at http://127.0.0.1:18080/ui/.

For your own data prepare a TSV with four columns:

```text
variant_id	ref_context	alt_context	variant_offset
```

Use tabs. IDs are unique. A/C/G/T contexts share the left and right flanks (at least 15 bases each); `variant_offset` is the zero-based start of the edit, after the common left flank. Insertions/deletions have different context lengths. The empty allele needs one extra shared base for a 31-mer across the junction. Repetitive contexts without distinguishable signatures are rejected. [Data format](docs/GUIDE.md#data-format)

To prepare a TSV catalog from VCF (including `.vcf.gz`) and the matching reference FASTA, use [SequAnom catalog tools](https://github.com/vitalysidorov/sequanom-catalog-tools). The converter checks REF alleles, extracts contexts and reports excluded variants.

Publish the TSV with a catalog administrator account, then analyze FASTQ with a researcher account:

```bash
python3 client/sequanom.py --device-login index targets.tsv
python3 client/sequanom.py --device-login --output result.json screen R1.fastq.gz R2.fastq.gz
```

The web interface supports analysis, searchable results and JSON/CSV/TSV export. [Python client and API](docs/GUIDE.md#client) | [Web interface](docs/GUIDE.md#web) | [Benchmark reproduction](benchmark/README.md).

Stop the instance with `docker compose --env-file dist/local-auth/.env stop`. The private Compose setup binds HTTP to loopback only. Keep credentials in `dist/local-auth/` private and use HTTPS for network deployments. [Security and deployment](SECURITY.md) | [Kubernetes](docs/GUIDE.md#kubernetes).
