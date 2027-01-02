# SequAnom quick start

[Русский](QUICKSTART.ru.md) · [Guide](GUIDE.md) · [Security](../SECURITY.md)

Show 32 synthetic targets and 2,000 reads without downloading genomic databases. Use an isolated instance: publishing a TSV replaces its shared active catalog.

## 1. Start from a clean checkout

Requirements: Git (to clone), Bash, Python 3, and Docker with Compose v2. On Windows use WSL2 with Docker access. A rented Linux server needs an existing SSH setup.

Clone the published repository, or extract the source archive:

```bash
git clone https://github.com/vitalysidorov/sequanom-server.git
cd sequanom-server
```

From the SequAnom root:

```bash
bash scripts/compose_up.sh
docker compose --env-file dist/local-auth/.env ps
```

The first build downloads dependencies and images. The script generates unique local credentials in the Git-ignored `dist/local-auth/` directory and waits for container readiness. Never publish or overwrite that directory.

- UI: http://127.0.0.1:18080/ui/
- Keycloak: http://127.0.0.1:18090/
- Redis is internal to Docker.

## 2. For a rented server

Run the previous commands in an SSH session **on the server**. In a separate terminal **on your own computer**, establish the tunnel using the authorized SSH address. Verify the server fingerprint on first connection.

```bash
ssh -N -o ExitOnForwardFailure=yes \
  -L 127.0.0.1:18080:127.0.0.1:18080 \
  -L 127.0.0.1:18090:127.0.0.1:18090 USER@SERVER
```

Keep it open and use the same local browser URLs. Both ports must be free on each side. Do not expose ports 18080/18090/6379 to the external firewall or change Compose bindings to 0.0.0.0. HTTP remains on loopback; SSH protects traffic between computers. This is a private demonstration, not production publication.

## 3. Create two human users

1. Open the Keycloak Admin Console. In a private editor on the deployment machine, find `SEQUANOM_KEYCLOAK_ADMIN_USERNAME` and `SEQUANOM_KEYCLOAK_ADMIN_PASSWORD` in `dist/local-auth/.env`. Do not send the file to chat or logs.
2. Select realm **sequanom** - Users - Add user. Create `catalog-demo` and `researcher-demo` (names are arbitrary).
3. In Credentials, assign different passwords of at least 12 characters; with Temporary enabled, users change these on first sign-in. In Role mapping - Assign role - Filter by realm roles, assign `catalog-admin` to the first user and `researcher` to the second.
4. Sign out of the admin console. Do not use the bootstrap administrator for analysis; use the two human accounts, in separate private browser windows if needed.

## 4. Generate data and demonstrate the UI

Generate files offline into a new directory, without contacting the service:

```bash
python3 scripts/quickstart_demo.py --generate-only --out dist/demo
```

This creates `synthetic_targets.tsv`, `synthetic_2000.fastq`, and `synthetic_truth.json`. With a remote server and local browser, generate the same fixture from a local checkout, or transfer only the two synthetic inputs over SSH.

1. Sign in to the UI as `catalog-demo`: open the catalog tab, select the TSV, and confirm publication. A new generation with 32 targets should appear.
2. Sign out, sign in as `researcher-demo`: select the FASTQ and run analysis. Catalog management is not available in this role.
3. Expect 2,000 processed reads. Eight controls have ALT evidence, 12 are negative controls, and 12 lack designed coverage. Export JSON/CSV/TSV. This is a synthetic algorithm check, not clinical accuracy.

### CLI alternative

Run these commands where the files reside (locally through the tunnel or on the server). For device login, open the printed verification link in your browser and choose the indicated role.

```bash
# Sign in as catalog-demo:
python3 client/sequanom.py --device-login --output dist/demo/publication.json index dist/demo/synthetic_targets.tsv
# Sign in as researcher-demo:
python3 client/sequanom.py --device-login --output dist/demo/result.json screen dist/demo/synthetic_2000.fastq
```

If Keycloak automatically selects a previous session, sign out or use a private browser window. The CLI does not require passwords or tokens as command-line arguments.

To use your own VCF and matching reference FASTA instead of the synthetic catalog, prepare `targets.tsv` with [SequAnom catalog tools](https://github.com/vitalysidorov/sequanom-catalog-tools) and review the excluded-variant report before publication.

## 5. Stop the demonstration

```bash
docker compose --env-file dist/local-auth/.env stop
```

Stop the SSH tunnel with Ctrl+C. Data and credentials remain local. For a public HTTPS deployment, use [Kubernetes production configuration](GUIDE.md#kubernetes), an external HTTPS Keycloak, and the [security guidance](../SECURITY.md), rather than development Compose.
