# Changelog

[Русский](CHANGELOG.ru.md)

## v1.0.1 - 2027-01-02

- Reject SNVs whose REF or ALT 31-mer occurs in the opposite supplied context, in either orientation; add regression tests.
- Before analysis, republish previously built catalogs to apply stricter validation.

## v1.0.0

- First research source release: known SNVs, short insertions/deletions and equal-length substitutions, exact Q25 evidence screening with a shared versioned Redis catalog.
- Streaming Java/Spring Boot API, Python and web clients; JSON/CSV/TSV output.
- Keycloak authentication, input bounds, Redis ACL, Docker Compose and Kubernetes deployment templates.
- Reproducible latest [speed and accuracy results](benchmark/README.md), documentation and MIT license.
