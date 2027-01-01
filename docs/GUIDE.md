# SequAnom guide



[Русский](GUIDE.ru.md) · [Home](../README.md)

Operation, configuration, API, deployment and verification in one guide. Separate references: [test results](../benchmark/oncology/sequanom_protected_20261227/README.md), [input preparation](../data/README.md), [benchmark reproduction](../benchmark/README.md).

## Contents

- [Architecture](#architecture)
- [Configuration](#configuration)
- [Data and format](#data-format)
- [HTTP API](#api)
- [Python client](#client)
- [Web interface](#web)
- [Kubernetes](#kubernetes)
- [Testing and reproduction](#testing)
- [Verification](#verification)
- [Release checklist](#release)
- [Open source](#open-source)

<a id="architecture"></a>

## Architecture

SequAnom is a stateless screening service for known SNVs, pure short indels and equal-length substitution blocks. Its scope is exact evidence extraction from reads, not alignment or variant calling.

### Components and request flow

```text
FASTQ / FASTQ.gz - Python client (stream; decompress) - HTTP API
    - Java / Spring Boot scan workers - shared Redis motif catalog
    - JSON evidence + catalog slot/generation + diagnostics
Administrator - complete TSV catalog - inactive slot - atomic publication
```

Each target contributes two REF/ALT seed associations, preserving the existing centered 31-mer for SNVs. For an indel or equal-length substitution block, the exact allele signature contains the full edited segment and 15 shared bases on each flank; the empty allele uses a 31-mer across the junction (15+16 or 16+15 shared bases). A deterministic 31-mer contained in the signature serves as the canonical forward/reverse-complement Redis key, preferring one absent from the opposite context. Longer signatures (32-80 bases) are stored with the mapping and verified against the complete read and Q25 over every base before counting. A seed alone cannot count as evidence. Shared keys retain all mappings; a target with no allele-specific signature in the supplied contexts is rejected, not silently skipped. Every eligible 31-base read window has Phred ≥25 across it. Non-ACGT or a low-quality base interrupts the eligible window. Workers process bounded batches, deduplicate exact lookups, and combine REF/ALT flags per read and target. Repeated matches in a read do not inflate its count. A read with both allele flags for the same target is ambiguous. Three ALT reads is a provisional evidence threshold, not genotype or diagnosis.

The immutable per-generation v3 Bloom filter avoids some definitely absent keys. Presence candidates are still checked in Redis. Missing, incompatible or corrupt filter metadata fails open to full exact-key lookups; it is an optimization, not part of evidence semantics. The API exposes lookup/filter diagnostics separately from evidence counts. See [API](#api).

### Version management

Redis holds the catalog and coordination metadata under the catalog namespace `human-snv-sequanom-v1`. If upgrading from a build predating the name unification, republish the original TSV into the new namespace; previous keys are not deleted automatically. A new full catalog is built in the inactive blue/green slot; the active pointer is changed after successful construction. A request pins its slot and generation with read leases; the inactive slot cannot be unsafely recycled while readers still use it. Keep independent source manifests: two slots are not a permanent archive. Build errors must be inspected; do not assume a replacement has succeeded just because the HTTP connection opened.

The historical namespace stays unchanged for SNV compatibility. Before publishing mixed variants, update all application replicas together; an older binary cannot read extended allele mappings. Do not mix old and new binaries against an indel catalog.

Redis is one standalone persistent service (AOF and snapshots, noeviction in the local deployment); no separate session Redis or SQL database is required. Application workers hold only request state and evidence counters, not a persisted FASTQ archive. Pod replicas share the same Redis catalog and can serve independent requests. The single Redis is a shared resource and possible failure point; two generations require memory headroom.

### Deployment

Local Compose publishes the API and Keycloak on loopback; Redis is internal-only with named ACL access. Spring Security checks JWT and separates analysis from catalog publication. Kubernetes templates expose the API via Traefik HTTPS ingress, use external Keycloak and TLS-authenticated Redis with separate certificates. See [configuration](#configuration), [Kubernetes](#kubernetes), [evidence](../benchmark/oncology/sequanom_protected_20261227/README.md) and [security](../SECURITY.md). No public or clinical deployment is authorized by these templates.

Exact matching does not establish a genomic locus, somatic origin, clinical diagnosis, real locus coverage or VAF. Longer edited alleles require a read spanning the entire signature (up to 80 bases); read errors or nearby variation can prevent exact evidence. Repetitive contexts may not distinguish alleles at the fixed flank length. Absent evidence is not proof of variant absence. Use only authorized research inputs.

<a id="configuration"></a>

## Configuration

The SequAnom evidence rule is fixed: 31-base seeds, full-signature Q25, provisional ALT-read threshold 3, 1-50 bases per edited segment. Execution tuning does not redefine the search or classification. Tune only to the actual hardware and measured workload.

| Setting | Direct app | Compose | Kubernetes local |
|---|---:|---:|---:|
| `SCREENER_VARIANT_ANALYZE_PARALLELISM` | 1 | 4 | 2 |
| `SCREENER_VARIANT_BATCH_SIZE` | 64 | 128 | 128 |
| `SCREENER_VARIANT_SEED_BATCH_SIZE` | 64 | 256 | 256 |
| Redis min/idle/max pool | 4/16/32 | 4/8/16 | 4/8/16 |
| Redis memory policy | configure separately | 512 MiB, noeviction | 2 GiB, noeviction |

Worker count supports 1-8; scan/seed batch sizes support 1-1024. The retained local P4/b128/seed256 profile was a measured compromise on a four-logical-CPU laptop, not a universal optimum. The local Kubernetes profile uses two workers per 2-CPU app pod. A separate larger-catalog benchmark used a higher Redis memory allowance; do not generalize its memory limit to Compose defaults.

Other variables: `SERVER_PORT` (8080 internally), `SPRING_DATA_REDIS_GENE_HOST`, `_PORT`, `_DATABASE`, `_PASSWORD`, `_TIMEOUT`, `_MIN_IDLE`, `_MAX_IDLE`, `_MAX_TOTAL` (prefix `SPRING_DATA_REDIS_GENE`), `JAVA_TOOL_OPTIONS` and logging levels. Local Compose publishes only API 18080 and Keycloak 18090 on loopback; Redis has no host port and requires the named `sequanom-app` ACL account. Only the explicit benchmark overlay publishes Redis 16389 on loopback. `compose.laptop-tuned.yaml` is optional measured tuning. The Compose Redis image is built locally from `docker/redis/Dockerfile` (pinned official Redis 7.2.17 Alpine base with updated distribution packages); build the current image before using `--no-build`. Scan the resulting image in CI because distribution package updates are time-dependent. Check configuration without disclosing generated secrets:

```sh
docker compose --env-file dist/local-auth/.env config --quiet
docker compose -f compose.yaml -f compose.benchmark.yaml -f compose.laptop-tuned.yaml config --quiet
```

Set only needed environment overrides before starting Compose; record configuration and input hashes. Redis maxmemory and actual container/host memory are different. Leave headroom for both catalog slots, application heap, non-heap and persistence. Monitor errors, response timing, Redis memory and application resources. The current HPA targets CPU averageValue 1200m/pod, local 1-2 and server template 1-5. See [Kubernetes](#kubernetes).

### Access and input limits

Authentication is enabled by default (`SEQUANOM_AUTH_ENABLED=true`). Spring Security validates signed JWTs, expiration, issuer and audience (`sequanom-api`) against Keycloak's JWKS. It uses realm roles `researcher` and `catalog-admin`; only the latter may publish the shared catalog. Only health probes and the read-only UI/static configuration are anonymous; all operations require a token, and other unlisted paths are denied. Local issuer and JWKS are configured by Compose (external loopback issuer; internal Keycloak JWKS). In Kubernetes supply issuer and optional JWKS URL via the `sequanom-auth` ConfigMap, as shown below.

| Environment variable | Default |
|---|---:|
| `SEQUANOM_LIMIT_SCAN_BYTES` | 2,147,483,648 (2 GiB uncompressed) |
| `SEQUANOM_LIMIT_CATALOG_BYTES` | 268,435,456 (256 MiB) |
| `SEQUANOM_LIMIT_READS` | 2,000,000 |
| `SEQUANOM_LIMIT_TARGETS` | 250,000 |
| `SEQUANOM_LIMIT_READ_LENGTH` | 10,000 bases |
| `SEQUANOM_LIMIT_FASTQ_METADATA_LENGTH` | 8,192 |
| `SEQUANOM_LIMIT_CATALOG_LINE_LENGTH` | 4,096 |
| `SEQUANOM_LIMIT_CONCURRENT_SCANS` | 4 per app instance |
| `SEQUANOM_LIMIT_PRINCIPAL_SCANS` | 2 per principal across replicas |
| `SEQUANOM_LIMIT_SCAN_SECONDS` | 900 s operation budget |
| `SEQUANOM_LIMIT_UPLOAD_IDLE_SECONDS` | 30 s upload idle |
| `SEQUANOM_LIMIT_BUCKET_MEMBERS` | 4,096 members per motif |
| `SEQUANOM_LIMIT_BATCH_CANDIDATES` | 100,000 work items per batch |
| `SEQUANOM_LIMIT_TOTAL_CANDIDATES` | 20,000,000 work items per request |
| `SEQUANOM_LIMIT_EVIDENCE` | 50,000 evidence rows |

Default `SEQUANOM_AUTH_MODE=production` requires JWT, HTTPS issuer/JWKS, Redis mTLS and named ACL credentials. `local` allows explicitly bounded local endpoints; unauthenticated `benchmark` must be isolated. Work/evidence limits prevent unbounded fan-out. A quota failure returns 413/429/504, never a partial successful scientific report. Tune with the catalog and workload. The deadline is cooperative; a blocking operation may add its own bounded timeout. Every raw/gzip FASTQ is validated independently; records cannot cross file boundaries. See [security](../SECURITY.md).

Limits are applied during streaming (including chunked requests); over-limit input is rejected with HTTP 413, concurrent scan capacity with 429. Tune jointly with CPU, memory, Redis capacity and workload. The explicit local-only benchmark overlay disables JWT and raises concurrent scans to 16; it must never be exposed to untrusted clients.

<a id="data-format"></a>

## Data and provenance

Use synthetic or publicly authorized research data only. The source distribution does not grant rights to publish external reads, reference genomes or source-derived catalogs. Never submit identifiable patient material to this research prototype.

### Catalog TSV

The file contains four tab-separated columns, in this order:

```text
variant_id	ref_context	alt_context	variant_offset
```

IDs must be unique. Contexts are A/C/G/T (converted to uppercase), each at most 1000 bases. `variant_offset` is the zero-based edit boundary: before the substituted, inserted or deleted segment. The left prefix must match exactly; the shared suffix is inferred after the offset. At least 15 matching flanking bases must remain on each side. SNVs retain the original 31-base minimum at offset 15. For pure insertion/deletion, one changed segment is empty, the other contains 1-50 bases; the empty allele needs one extra shared base to span a 31-mer. Equal-length substitution blocks of 1-50 bases are supported. Unequal-length complex replacements, unobservable/repetitive contexts and larger changes are rejected. For anchored VCF indels, trim the common prefix and suffix, fetch the correct assembly flanks and place the offset AFTER the common anchor. The catalog contains known variants, not a whole reference genome. Keep the source, assembly, checksum and ID mapping. Publishing replaces the whole active catalog.

### FASTQ inputs

The HTTP `/screen` endpoint receives raw uncompressed FASTQ; `client/sequanom.py` decompresses `.gz` and streams files as sequential individual records. It does not merge mates or infer genotype, locus coverage or unique molecules. A read may carry REF, ALT or ambiguous motif evidence; absent output is not proof of variant absence. FASTQ must contain valid records with sequence and quality lengths that match.

### Prepared research datasets

The [external data preparation instructions](../data/README.md) describe prepared datasets, manifests, expected file layout and rights. Run `python3 data/prepare.py --verify-only` after preparing the inputs to verify expected hashes. Use a separate input/output directory when repeating experiments. `scripts/quickstart_demo.py --replace-catalog` generates a synthetic smoke input directly; do not run it against a shared catalog without coordination.

Public technical replicates: ENA SEQC2 HCC1395/HCC1395BL, SRR8955955/56 (first 100k paired records each), SRR8955957/58 (first 250k paired records each). These are deterministic prefixes of public cell-line reads, not independent patients. GRCh38 reference source: https://hgdownload.soe.ucsc.edu/goldenPath/hg38/chromosomes/ . Independent truth: [SEQC2 v1.2.1](https://ftp-trace.ncbi.nlm.nih.gov/ReferenceSamples/seqc/Somatic_Mutation_WG/release/v1.2.1/high-confidence_sSNV_in_HC_regions_v1.2.1.vcf.gz), [orthogonal validation](https://sites.google.com/view/seqc2/home/data-analysis/high-confidence-somatic-snv-and-indel-v1-2/orthogonal-validations). [ENA study](https://www.ebi.ac.uk/ena/browser/view/SRP162370). The nested 1k/10k/100k catalogs include [ClinVar snapshot 2026-12-08, GRCh38](https://ftp.ncbi.nlm.nih.gov/pub/clinvar/vcf_GRCh38/archive_2.0/2026/clinvar_20261208.vcf.gz). Additional ClinVar entries are unlabeled, not negative controls.

Assessability and accuracy criteria: [evidence](../benchmark/oncology/sequanom_protected_20261227/README.md).

Policies: [NCBI](https://www.ncbi.nlm.nih.gov/home/about/policies/), [UCSC](https://genome.ucsc.edu/conditions.html). Public availability does not itself permit unrestricted redistribution. Record source URLs, dates, terms, accession, assembly, input order, sizes and SHA-256, catalog generation and parameters. Remove sensitive identifiers from issue reports and examples.

<a id="api"></a>

## SequAnom HTTP API

Base URL in local Compose: `http://127.0.0.1:18080`. Outside loopback use HTTPS. Attach `Authorization: Bearer <access-token>` to all POST routes; the client below handles this without placing a token on the command line. The catalog belongs to the deployment, not to an individual account.

| Method | Route | Body | Required role / query |
|---|---|---|---|
| GET | `/actuator/health` | none | Anonymous health |
| POST | `/api/v1/variants/index` | full raw TSV, `application/octet-stream` | `catalog-admin`; no query |
| POST | `/api/v1/variants/screen` | raw uncompressed FASTQ, `application/octet-stream` | `researcher` or `catalog-admin`; `usePresence=true` (default) or `false` |
| POST | `/api/v1/variants/screen-files` | SQF1 framed raw/gzip FASTQ, `application/octet-stream` | same roles and query |

Unknown query parameters are rejected. The filter toggle is a diagnostic/reproducibility control, not a different search rule. Use the Python or web client for gzip, multiple files and token acquisition.

```sh
python3 client/sequanom.py --device-login index targets.tsv
python3 client/sequanom.py --client-credentials-file dist/local-auth/researcher.json screen sample.fastq
```

Catalog format: unique IDs, A/C/G/T REF/ALT contexts up to 1000 bases, common flanks and normalized edit boundary. Header: `variant_id`, `ref_context`, `alt_context`, `variant_offset` separated by tabs. See [data](#data-format) for allowed types and offsets. Publishing replaces the entire active catalog only after the new slot is built; existing scans pin their generation. Coordinate catalog administration and preserve versioned TSV independently.

### Responses

The server returns JSON. Index fields: `databaseSlot`, `databaseGeneration`, `targets`, `buildMs`, `k` (31), `seedBatchSize`, and `bucketPresenceExpectedKeys`, `bucketPresenceKeysScanned`, `bucketPresenceBits`, `bucketPresenceHashes`, `bucketPresenceEstimatedFpr` (nullable). Bloom estimates are technical diagnostics, not false-positive biological rates.

Screen fields: `databaseSlot`, `databaseGeneration`, `indexedTargets`, `readsProcessed`, `eligibleReads`, `candidatePairs` (distinct exact matched read/target pairs), `redisBucketLookups` (deduplicated exact set lookups), `bucketPrecheckEnabled`, `bucketPresenceBits`, `bucketPresenceHashes`, `bucketPresenceVersion` (v3 or disabled), `scanMs`, `minAltReads`, `minBasePhred`, `scanBatchSize`, `scanParallelism`, `interpretation` and `evidence`. Each evidence record contains `variantId`, `refReads`, `altReads`, `ambiguousReads`, `status`.

`ALT_EVIDENCE` means at least 3 ALT observations. Other descriptive statuses: `BELOW_ALT_READ_THRESHOLD`, `REF_EVIDENCE_ONLY`, `AMBIGUOUS_EVIDENCE_ONLY`. Unobserved records may be omitted. An observation is a read, not a paired fragment or unique molecule; a motif match does not establish a genomic locus, somatic origin, VAF or clinical diagnosis. A missing result is not proof of variant absence.

### Errors and safe retries

400 invalid input/parameters; 401 missing, invalid or expired JWT; 403 insufficient access/denied path; 409 catalog/version or lock conflict/unready; 413 input limit exceeded; 429 concurrent scan capacity exhausted; 503 Redis unavailable; 504 timeout; 500 other internal error. Save status, sanitized logs, input hash and generation. On 400/413, correct or reduce the input; on 401 obtain a valid token, on 403 request the appropriate role, on 429 retry later with bounded backoff. On 409, verify whether another build/reader is active and coordinate before retrying. On 503/504/500 inspect service/Redis state and logs. A lost response does not prove a publish failed; verify state before another replacement. Do not retry unboundedly or treat health as a catalog-version guarantee.

<a id="client"></a>

## SequAnom FASTQ client

Python 3 standard library only. Global parameters (including authentication and `--output`) precede the subcommand. First prepare the loopback development deployment:

```sh
python3 scripts/init_local_auth.py     # only the first time
docker compose --env-file dist/local-auth/.env up -d --build --wait
python3 client/sequanom.py --device-login index targets.tsv
python3 client/sequanom.py --client-credentials-file dist/local-auth/researcher.json --output result.json screen R1.fastq.gz R2.fastq.gz
python3 client/sequanom.py --client-credentials-file dist/local-auth/researcher.json --output no-filter.json screen sample.fastq --no-presence
```

The generator creates random bootstrap credentials, a local realm, a researcher service-account file, and distinct Redis app/operations credentials under ignored `dist/local-auth/`. The privileged catalog-management service account is omitted unless a fresh setup is explicitly initialized with `python3 scripts/init_local_auth.py --include-catalog-admin`; only then use `--client-credentials-file dist/local-auth/catalog-admin.json` for automated catalog publication. Do not commit or share the generated files. For an existing pre-ACL local setup run `python3 scripts/init_local_auth.py --ensure-redis` once; this only migrates Redis credentials, preserves Keycloak files and does not change the persisted realm. Update existing Keycloak realm settings separately in the console: 5-minute access tokens, refresh rotation, brute-force protection (5 failed attempts with temporary lockouts), minimum 12-character passwords, disable Full Scope Allowed for all SequAnom clients and map only their intended roles. Disable unnecessary privileged automation users; rotate exposed secrets. Existing realm imports are not overwritten on restart. In the console at http://127.0.0.1:18090, sign in with the generated bootstrap login in `.env`, select `sequanom`, create a user, configure credentials and assign the appropriate realm role. Local Redis is internal-only, default user disabled, permissions limited to SequAnom command/key allowlists; the separate ops identity can inspect health/metrics without key access. `SCAN` may expose key names outside key-pattern restrictions, so do not share this Redis instance with other tenants. The clear passwords are in private `.env`; ACL file stores only hashes. The local realm supports password-based users for private loopback testing only; production must use HTTPS and enforce MFA for catalog administrators. Stateless JWT verification does not perform online logout or role-removal revocation: already-issued access tokens can keep their previous permissions until expiry; terminate sessions and rotate/revoke credentials when appropriate.

```sh
python3 client/sequanom.py --device-login screen sample.fastq.gz
# For an external Keycloak and HTTPS API:
python3 client/sequanom.py --url https://sequanom.example.com --issuer https://auth.example.com/realms/sequanom --device-login screen sample.fastq.gz
```

Follow the browser verification instructions printed to stderr. The client does not store passwords or acquired tokens. For automation use the confidential service-account file, or supply an existing access token using `--token-file`, `SEQUANOM_ACCESS_TOKEN_FILE` or `SEQUANOM_ACCESS_TOKEN`. Set `SEQUANOM_CLIENT_CREDENTIALS_FILE` for script-based automation using a service account. Select one method; never paste tokens into command-line parameters or log credentials. The client refuses cleartext remote HTTP, including when no token is supplied.

`index` replaces the shared catalog; only use an isolated or explicitly authorized catalog. `screen` accepts one or more files, decompresses gzip and streams raw FASTQ sequentially as individual reads, without merging mates. `--no-presence` disables Bloom precheck for comparison, not exact matching. The JSON is printed and optionally saved. It includes client wall-clock seconds and input file bytes (compressed disk bytes for gzip). Non-200 HTTP errors are reported as failures, not successful empty evidence. See [API](#api) and [input format](#data-format).

Use the client only for authorized research input in a trusted environment. No clinical or locus-specific conclusion follows from motif counts.

### Result export

JSON remains the default and preserves every server response field, together with `clientWallSeconds` and `inputFileBytes`. For table-oriented analysis choose `--format csv` or `--format tsv`. Options go before the subcommand; `--output` writes exactly the UTF-8 data emitted to stdout (so shell redirection is equally suitable).

```bash
python3 client/sequanom.py --device-login --format csv --output results.csv screen sample.fastq.gz
python3 client/sequanom.py --device-login --format tsv --output results.tsv screen sample.fastq.gz
python3 client/sequanom.py --device-login --format json --output publication.json index targets.tsv
```

Delimited exports are a single rectangular table: `recordType,field,value,variantId,refReads,altReads,ambiguousReads,status`. Rows of type `metadata` contain the response diagnostics and catalog version as field/value pairs. Rows of type `evidence` contain one returned target each and separate REF/ALT/ambiguous counts; additional evidence fields, if present, appear as JSON in `value`. An index result or a scan without evidence still has metadata rows. Booleans/null use JSON spelling. Text resembling spreadsheet formulas is prefixed with an apostrophe, and control characters are visibly escaped; use JSON when exact original identifiers are needed. Export files are local research results and must be protected. The client refuses to overwrite a submitted input or authentication file.

<a id="web"></a>

## Web interface

Open **http://127.0.0.1:18080/ui/** after running the normal authenticated Compose startup. The UI is shipped with the Java image; HTML, CSS and native JavaScript live in `client/web/`. No Node runtime is required to serve it. Node 22+ is required only for the frontend tests.

Sign in with a Keycloak user assigned the `researcher` or `catalog-admin` realm role. The browser uses Authorization Code + PKCE S256 (public client `sequanom-web`); access/refresh tokens stay in memory, only the temporary sign-in state/verifier in sessionStorage. Theme preference alone is stored locally. The UI does not retain result history or FASTQ files on reload. It has a light and dark monochrome theme, summary metrics, hollow status and allele-support columns, and searchable/paginated evidence. Select one or more FASTQ/FASTQ.gz files (up to 32), then run analysis. Only administrators see the catalog tab; publication requires confirmation. Export the entire analysis/publication result as JSON or the same CSV/TSV tabular schema as the Python client (metadata and evidence). Charts are on-screen visualizations, not exported.

The browser builds a file-backed Blob of small SQF1 headers and the selected files (not an in-memory FASTQ buffer), then sends it through XMLHttpRequest with upload progress/cancellation. The `/api/v1/variants/screen-files` endpoint decodes files and decompresses gzip on the server incrementally. Encoded request and expanded FASTQ are independently capped by `SEQUANOM_LIMIT_SCAN_BYTES`; the normal record/line/count/concurrency limits still apply. Frames: ASCII SQF1, for each file a 1-byte flag (0 raw / 1 gzip), an unsigned 8-byte big-endian size followed by exactly that payload, then a single final 255 byte. Maximum 32 non-empty files; invalid or truncated gzip/frames are rejected. Missing final LF in an individual file is supplied between records, as in the CLI. This does not change the scanning algorithm. Existing raw `/screen` requests and their Content-Encoding rules are unchanged.

For an existing local Keycloak volume imported before the UI was added, add the new public `sequanom-web` client from [the realm template](../auth/realm-template.json) in the Keycloak console; do not delete the persisted realm or regenerate its credentials. Assign the default `basic` and `roles` client scopes (Keycloak 26 maps `sub` via `basic`; `profile` is optional for the displayed username; see [Keycloak documentation](https://www.keycloak.org/docs/26.7.0/server_admin/)). Ensure the CLI client also has `basic`. Enable Standard Flow and require PKCE S256, disable direct access/password and implicit grants, add the `sequanom-api` audience mapper, allow the exact callback `http://127.0.0.1:18080/ui/` (or `http://localhost:18080/ui/`) and matching origin, and allow the same post-logout redirect. Create individual user accounts and assign the appropriate realm role; never use the bootstrap administrator account as a researcher. For Kubernetes use the external HTTPS Keycloak and register the exact public HTTPS callback `https://<your-host>/ui/` and origin, avoiding wildcards. The Traefik ingress serves `/ui` and the API over the same HTTPS origin. Import only the required web-client definition, not the development realm's HTTP settings.

<a id="kubernetes"></a>

## Kubernetes: isolated research deployment

The local and server Kustomize overlays use a ClusterIP service, Traefik ingress with TLS, an application Deployment, HPA and a single persistent Redis StatefulSet. Redis disables plaintext port access and requires TLS client certificates plus named least-privilege ACL credentials; the application verifies server CA and DNS identity, presents its own certificate and connects via the cluster FQDN. NetworkPolicy restricts inbound and outbound traffic when enforced by CNI; configure explicit issuer/JWKS IP/port egress. The management port 8081 is internal and not exposed by the app Service/Ingress. No default credentials or certificates are shipped.

The login theme in `auth/themes/sequanom` extends Keycloak's built-in `keycloak.v2` theme; no authentication templates are replaced. Compose mounts the theme read-only and new local realms select it automatically. For an existing or external Keycloak, deploy this directory to `/opt/keycloak/themes/sequanom` (or the corresponding server theme directory), then select `sequanom` in Realm Settings - Themes - Login theme. Set the realm display name to `SequAnom.` if desired. Keep standard server-side authentication and PKCE.

### Local workflow

Use an isolated K3s/k3d cluster with Traefik, metrics-server and dynamic storage. Build the image matching the local tag, then import it into your dedicated cluster. Run the TLS bootstrap only once per fresh namespace and verified context. Supply an external Keycloak realm reachable by both your client and app; configure the two realm roles and the `sequanom-api` audience mapper (compare the local realm template). The external Keycloak issuer must exactly match JWT `iss`; its HTTPS trust chain must be valid in the app. A separate JWKS URI may be supplied if networking requires it.

```bash
docker build -t sequanom:local .
docker build -t sequanom-redis:local docker/redis
k3d image import sequanom:local sequanom-redis:local -c YOUR_ISOLATED_CLUSTER
kubectl config current-context
mkdir -p dist/local-tls
bash k8s/bootstrap-local-tls.sh YOUR_ISOLATED_CONTEXT sequanom.local "$PWD/dist/local-tls/ingress-ca.crt"
bash k8s/bootstrap-redis-acl.sh YOUR_ISOLATED_CONTEXT
# Replace this documentation-only IP with the actual issuer/JWKS address.
bash k8s/configure-issuer-egress.sh YOUR_ISOLATED_CONTEXT 443 203.0.113.10/32
kubectl --context YOUR_ISOLATED_CONTEXT -n sequanom create configmap sequanom-auth \
  --from-literal=issuer-uri=https://auth.example.com/realms/sequanom
kubectl --context YOUR_ISOLATED_CONTEXT apply -f k8s/traefik/k3s-helmchartconfig.yaml
kubectl --context YOUR_ISOLATED_CONTEXT apply -k k8s/local
kubectl --context YOUR_ISOLATED_CONTEXT -n sequanom get pvc,pods,svc,hpa,ingress
kubectl --context YOUR_ISOLATED_CONTEXT -n sequanom rollout status statefulset/redis-gene
kubectl --context YOUR_ISOLATED_CONTEXT -n sequanom rollout status deployment/sequanom-app
```

Replace the example context, cluster, and issuer; optional `--from-literal=jwk-set-uri=https://...` may be added when creating the ConfigMap. Ensure `sequanom.local` points to the test ingress, and configure the local client to trust the generated public ingress CA (Python/OpenSSL: `SSL_CERT_FILE="$PWD/dist/local-tls/trust-bundle.crt"`); do not disable certificate checks. Ingress exposes only the screening/catalog prefix and read-only UI assets on HTTPS. Test using:

```bash
cat /etc/ssl/certs/ca-certificates.crt dist/local-tls/ingress-ca.crt > dist/local-tls/trust-bundle.crt
SSL_CERT_FILE="$PWD/dist/local-tls/trust-bundle.crt" python3 client/sequanom.py \
  --url https://sequanom.local --issuer https://auth.example.com/realms/sequanom --device-login screen sample.fastq.gz
```

Publish an authorized catalog first using admin credentials; do not replace a shared test catalog unintentionally. The local certificate helper creates distinct Redis CA/leaf identities and ingress CA, refuses to replace existing secrets, and generates 30-day leaf certificates; it is for isolated experiments, not automatic rotation. TLS-terminating ingress must be configured for long streamed requests; the K3s Traefik HelmChartConfig sets read 900s, write 1020s and idle 180s. Review those values for actual workloads. Keep the CA, credentials, and private key material protected; do not delete PVCs merely to resolve startup problems.

### Resources and HPA

| Policy | Local | Server template |
|---|---:|---:|
| min/max replicas | 1/2 | 1/5 |
| CPU averageValue | 1200m | 1200m |
| Scale up | 30 s stabilization, 1 pod/30 s | same |
| Scale down | 300 s stabilization, 1 pod/120 s | 600 s stabilization, 1 pod/120 s |

P2/b128/seed256 per application pod, CPU limit 2, memory limit 2Gi; Redis pool4/8/16 and IO1, 2 GiB maxmemory, noeviction and AOF. Redis PVC 10Gi; memory limit 3Gi. CPU is only a relatively coarse load proxy. HPA requires metrics-server. Deployment omits spec.replicas so an apply does not continually reset HPA scaling. Understand the migration procedure if changing an existing Deployment. The optional PodMonitor is not applied by default; enabling metrics scraping requires Prometheus Operator and a deliberately configured protected metrics endpoint.

The HPA manifests live in `k8s/base/app/hpa.yaml`; patch `minReplicas`, `maxReplicas`, CPU averageValue and scaling behavior in the local/server overlay, then apply the configured overlay. Keep app resources and per-pod concurrent scan capacity aligned with actual CPU/memory and Redis bottlenecks.


### Server template and certificate management

For the server use `k8s/server`, replace the sample host and both app/Redis image references with verified immutable registry digests; configure storage as appropriate and set the external HTTPS Keycloak issuer via ConfigMap `sequanom-auth`. Configure a dedicated ingress TLS certificate in Secret `app-tls-secret` (e.g. ACME through a trusted issuer), DNS and an ingress controller; the local Keycloak realm template is not a production configuration. If cert-manager is installed, create namespace and use `kubectl apply -f k8s/cert-manager/redis-tls.yaml` **instead of** the local TLS bootstrap: its private CA issues separate server/client certificates in `redis-server-tls` and `redis-client-tls`. Verify certificate readiness before deploying, protect CA and credentials with RBAC and encryption at rest, and coordinate renewals and controlled restarts/connection replacement since certificate reloads are not guaranteed. After configuring the issuer, TLS and ACL secrets (`bootstrap-redis-acl.sh`), and issuer egress (`configure-issuer-egress.sh`), apply `k8s/server` and verify authenticated API access, that plaintext and invalid client certificates are rejected, certificate names/trust, network policy, backups and recovery. No production SLA, HA, clinical safety, complete audit or public deployment claim. [Security policy](../SECURITY.md).

<a id="testing"></a>

## Testing

### Local smoke

Use a new private Compose project/catalog. The demo replaces the active catalog.

```sh
docker compose -p sequanom-bench-smoke -f compose.yaml -f compose.benchmark.yaml up -d --build --wait
curl -fsS http://127.0.0.1:18080/actuator/health
python3 scripts/quickstart_demo.py --replace-catalog
docker compose -p sequanom-bench-smoke -f compose.yaml -f compose.benchmark.yaml down
```

Save JSON and confirm the actual active slot, generation and evidence. A live health check alone does not establish catalog correctness.

### Full tests

Linux/WSL, Java 21, Python 3, Docker with engine permissions, initial Maven network/cache. From the project root:

```sh
bash scripts/test.sh
```

The script runs the Maven Wrapper `clean verify` against `backend/pom.xml`, checks Surefire/Failsafe reports and runs Python unittest discovery. Integration tests use isolated real Redis containers through Testcontainers. Do not equate packaging with tests: Dockerfile builds the application without the complete separate test gate. For targeted Java work use `bash mvnw -B -ntp -f backend/pom.xml test`; a full test gate still requires verify and report checks. Avoid skipping tests to hide infrastructure errors. Record exact commands and logs.


### Reproduction

See the [benchmark guide](../benchmark/README.md) and [input guide](../data/README.md).

<a id="verification"></a>

## Verification

[Latest speed and accuracy measurements](../benchmark/oncology/sequanom_protected_20261227/README.md) include agreement with independent reference checks and a MutScan comparison.


These are dated benchmark results, not a proof of fresh build, performance or deployment after re-packaging. Current source validation must be repeated with [testing](#testing). See [release gates](#release), [data](#data-format) and [security](../SECURITY.md). The results are for research use, not clinical or production certification.


<a id="release"></a>

## Source release checklist

SequAnom v1.0.0 is a research-only source release. Maven version is 1.0.0; the Git tag identifies the source revision. Public distribution and registry publication are separate steps. Verify any exact archive before distribution.

- [x] Original MIT license and preserved Maven Wrapper third-party notices.
- [ ] Source package contents and per-file SHA-256 manifest checked by the archive test; raw external data and local credentials excluded.
- [ ] Before publishing binaries/images: verify public links, licenses and SBOM inventory.
- [ ] Independent CI and operational/security review for the actual deployment, backup and recovery.
- [ ] Maintainer review and explicit publication decision.

Versioned local build: `docker build -t sequanom:secure-dev .` and `docker build -t sequanom-redis:secure-dev docker/redis`;  Compose uses the development tag `sequanom:local` for benchmark compatibility. Source packaging: `python3 scripts/package_source.py` creates `dist/sequanom-server-v1.0.0-source.zip`; inspect the generated artifact/manifest rather than assuming it is publishable. Do not distribute local secrets, datasets, test volumes, binaries or source-derived restricted catalogs. Do not overwrite measured experiment outputs. See [notices](../THIRD_PARTY_NOTICES.md) and [security](../SECURITY.md).

<a id="open-source"></a>

## Open source

Original contributions to SequAnom are distributed under [MIT](../LICENSE). Preserve the license and third-party copyright/license notices when redistributing. Data and external tools retain their own conditions. Review [third-party notices](../THIRD_PARTY_NOTICES.md), [security](../SECURITY.md) and [release checklist](#release); a local tag does not imply public publication. The CI workflow tests and builds on pushes and pull requests; on a matching version tag it also prepares a source ZIP and SHA-256 as workflow artifacts. Hosted CI must still be verified after pushing.

Contributions should document provenance, reproducible tests, input rights and interpretation limits. Do not commit credentials, identifiable patient material, raw external datasets or derived catalogs without verified redistribution rights.
