# Security

The embedded web UI uses a public PKCE S256 client, in-memory tokens, a strict CSP without inline scripts and same-origin API calls. SQF1 enforces encoded and expanded byte quotas and validates frame/gzip boundaries.

[Русский](SECURITY.ru.md)

SequAnom is research software. Use synthetic/public or otherwise authorized non-identifying data only; the service is not clinically certified or approved for identifiable patient material.

- Default access: Keycloak issues JWTs, Spring Security verifies signatures, issuer, expiration, and audience; `researcher` may analyze, `catalog-admin` may also replace the deployment-wide catalog. Health probes alone are anonymous; other unlisted endpoints are denied. Keep users and service accounts separate, assign least privilege and rotate credentials.
- Local Compose publishes API and Keycloak on loopback only; Redis has no published port and requires the named application ACL identity. Its default user is disabled, app commands/key patterns are restricted, and a distinct ops identity can inspect health/metrics but not access catalog keys. `SCAN` can reveal key names outside the ACL patterns, so use a dedicated Redis instance. Generate random local credentials once using `scripts/init_local_auth.py` and protect the ignored output. The privileged catalog automation account is opt-in. The local Keycloak realm enables brute-force protection, 5-minute access tokens, refresh rotation and limited role scope; dev HTTP/Redis are not a production topology. Never expose the benchmark authentication bypass, which is isolated and opt-in.
- For a server use an external HTTPS IdP, enforce MFA for human catalog administrators, least role scope and separate client credentials, rotate/deactivate accounts, and consider online revocation/introspection if immediate role-removal/logout enforcement is required. Stateless JWTs already issued may remain usable until expiry (five minutes by default locally). Do not import the local HTTP dev realm into production.
- Kubernetes: HTTPS at Traefik ingress; external HTTPS Keycloak; internal app-to-Redis mTLS with DNS verification, isolated certificates and plaintext Redis disabled. Restrict services with network policy and verify CNI enforcement. Protect CA and leaf keys in Kubernetes Secrets with RBAC and encryption at rest; coordinate certificate rotation, revocation and controlled rollouts.
- Bound streaming input size, read count, read/metadata/catalog line length, catalog targets and parallel requests. Do not rely on these bounds alone for public denial-of-service protection. FASTQ is not intentionally persisted by the application; proxies, logs, result exports, catalog snapshots, infrastructure and backups require separate retention/access review.
- Never commit credential files, private keys or raw identifiable reads. Do not publish deployment config with expanded secrets. For an actual deployment verify dependency patches, host security, JWT claims, TLS trust, network policies, quotas/rate limits, safe logging, backup and recovery. These controls are not a formal security audit or production certification.

Use a private vulnerability reporting channel: GitHub private reporting if enabled, otherwise request a private contact route from the maintainer. Provide affected revision and minimal redacted reproduction. Never publish exploit details, raw patient data, secrets, keys or complete production logs in public issues. No supported-version or response-time commitment is made for this research release.

See [authentication and API](docs/GUIDE.md#api), [deployment](docs/GUIDE.md#kubernetes) and [release checklist](docs/GUIDE.md#release).

Redis 7.2.17 default stays disabled for login and has only narrow AOF replay permissions. Do not remove these permissions: doing so can corrupt catalog recovery after restart. See the [ACL replay migration script](k8s/upgrade-redis-acl-replay.sh).
