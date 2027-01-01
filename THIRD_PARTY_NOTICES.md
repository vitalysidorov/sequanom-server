# Third-party notices

[Русский](THIRD_PARTY_NOTICES.ru.md)

MIT covers original project code/documentation only. Third-party source, libraries, container images and external data retain their own licenses and terms. This inventory is not a completed legal audit.

- Included Apache Maven Wrapper 3.3.4 (Apache-2.0): preserve the upstream [LICENSE](third_party_notices/maven-wrapper-3.3.4-LICENSE.txt) and [NOTICE](third_party_notices/maven-wrapper-3.3.4-NOTICE.txt); [upstream tag](https://github.com/apache/maven-wrapper/tree/maven-wrapper-3.3.4). Wrapper headers and upstream notices are unchanged.
- Java dependencies: declared in `backend/pom.xml`, including Spring Boot, Lettuce, Micrometer, Lombok, Testcontainers and transitive libraries. Review version-specific terms and generate dependency inventory/SBOM before distributing a binary or image.
- Redis 7.2 and image bases: see `compose.yaml`, `Dockerfile` and `k8s`. Verify exact image digests, package and component terms before redistribution.
- MutScan 1.14.1 is an external benchmark comparator, not part of application/source distribution: https://github.com/OpenGene/MutScan/tree/v1.14.1 .
- External public SEQC2, GRCh38 and ClinVar read/reference/label sources have separate terms: [provenance](docs/GUIDE.md#data-format). Public access does not confer unrestricted redistribution rights. Raw external datasets are not included.

Preserve all applicable notices, verify dependency digests and transitive licenses, and create an SBOM before distributing images/artifacts. No institutional or upstream endorsement is implied.
