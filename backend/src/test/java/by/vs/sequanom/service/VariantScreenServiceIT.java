package by.vs.sequanom.service;

import by.vs.sequanom.support.RedisContainerSupport;
import by.vs.sequanom.config.InputLimits;
import by.vs.sequanom.exception.CapacityExceededException;
import by.vs.sequanom.exception.InputLimitException;
import by.vs.sequanom.exception.OperationDeadlineExceededException;
import by.vs.sequanom.config.InputLimits;
import by.vs.sequanom.exception.InputLimitException;
import java.io.ByteArrayInputStream;
import java.nio.charset.StandardCharsets;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.condition.EnabledIf;
import org.testcontainers.containers.GenericContainer;
import org.testcontainers.junit.jupiter.Container;
import org.testcontainers.junit.jupiter.Testcontainers;

import static org.junit.jupiter.api.Assertions.*;

@Testcontainers(disabledWithoutDocker = true)
@EnabledIf("by.vs.sequanom.support.RedisContainerSupport#dockerAvailable")
class VariantScreenServiceIT {

    @Container
    static GenericContainer<?> redis = RedisContainerSupport.createRedisContainer();

    private static ByteArrayInputStream stream(String text) {
        return new ByteArrayInputStream(text.getBytes(StandardCharsets.UTF_8));
    }

    @Test
    void rejectedLimitsPreserveActiveCatalogAndReleaseScanCapacity() throws Exception {
        var template = RedisContainerSupport.createTemplate(redis);
        var versions = new DbVersionService(template, new CatalogPrefixService());
        var service = new VariantScreenService(template, versions, 1, 1, 1,
                new InputLimits(1024, 1024, 1, 1, 100, 100, 300, 1));
        String ref = "GATCTTCGGTAGTGCGCATCAACGCGGGACCGTGAGATCCTAATTGAACTGATGTCAGTGC";
        String alt = ref.substring(0, 30) + (ref.charAt(30) == 'A' ? 'C' : 'A') + ref.substring(31);
        String header = "variant_id\tref_context\talt_context\tvariant_offset\n";
        String row = "limit-snv\t" + ref + "\t" + alt + "\t30\n";
        String fastq = "@r\n" + alt + "\n+\n" + "I".repeat(alt.length()) + "\n";
        try {
            var first = service.build(stream(header + row));
            var evidence = service.scan(stream(fastq), true).evidence();
            assertThrows(InputLimitException.class, () -> service.build(stream(header + row + row)));
            String left = "ACGTCGATCGGATCA", right = "TGCAGTACGATCGTA";
            String refMotif = left + "A" + right, altMotif = left + "G" + right;
            String tail = "TTTTTTTTTT" + altMotif;
            String repeatRow = "repeat-snv\t" + refMotif + tail + "\t" + altMotif + tail + "\t15\n";
            assertThrows(IllegalArgumentException.class, () -> service.build(stream(header + repeatRow)));
            assertThrows(InputLimitException.class, () -> service.scan(stream(fastq + fastq), true));
            var after = service.scan(stream(fastq), true);
            assertEquals(first.databaseGeneration(), after.databaseGeneration());
            assertEquals(evidence, after.evidence());
            var published = service.build(stream(header + row));
            assertEquals(first.databaseGeneration() + 1, published.databaseGeneration());
        } finally {
            service.shutdownScanWorkers();
            template.getConnectionFactory().getConnection().close();
        }
    }

    @Test
    void standaloneRedisCatalogAndExactEvidenceAcrossPublication() throws Exception {
        var template = RedisContainerSupport.createTemplate(redis);
        var versions = new DbVersionService(template, new CatalogPrefixService());
        var service = new VariantScreenService(template, versions, 16, 16, 1);
        String ref = "GATCTTCGGTAGTGCGCATCAACGCGGGACCGTGAGATCCTAATTGAACTGATGTCAGTGC";
        int offset = 30;
        String alt = ref.substring(0, offset) + (ref.charAt(offset) == 'A' ? 'C' : 'A') + ref.substring(offset + 1);
        String header = "variant_id\tref_context\talt_context\tvariant_offset\n";
        String row = "sample-snv\t" + ref + "\t" + alt + "\t" + offset + "\n";
        var input = new StringBuilder();
        for (int i = 0; i < 4; i++) {
            String seq = i == 3 ? ref : (i == 1 ? VariantScreenServiceTest.reverseComplement(alt) : alt);
            input.append("@r").append(i).append('\n').append(seq).append("\n+\n")
                .append("I".repeat(seq.length())).append('\n');
        }
        try {
            var first = service.build(stream(header + row));
            var result = service.scan(stream(input.toString()), true);
            assertEquals(first.databaseGeneration(), result.databaseGeneration());
            assertTrue(first.bucketPresenceBits() > 0);
            assertTrue(first.bucketPresenceKeysScanned() > 0);
            assertEquals("v3", result.bucketPresenceVersion());
            assertTrue(result.bucketPrecheckEnabled());
            assertEquals(4, result.readsProcessed());
            assertEquals(1, result.evidence().size());
            var evidence = result.evidence().getFirst();
            assertEquals(3, evidence.altReads());
            assertEquals(1, evidence.refReads());
            assertEquals("ALT_EVIDENCE", evidence.status());
            var withoutPrecheck = service.scan(stream(input.toString()), false);
            assertEquals(result.evidence(), withoutPrecheck.evidence());
            template.opsForValue().set("human-snv-sequanom-v1:" + first.databaseSlot() + ":variant:bucket-presence", "corrupt");
            var corrupt = service.scan(stream(input.toString()), true);
            assertFalse(corrupt.bucketPrecheckEnabled());
            assertEquals(result.evidence(), corrupt.evidence());
            var second = service.build(stream(header + row));
            assertNotEquals(first.databaseSlot(), second.databaseSlot());
            assertEquals(first.databaseGeneration() + 1, second.databaseGeneration());
            assertEquals(result.evidence(), service.scan(stream(input.toString()), true).evidence());
        } finally {
            service.shutdownScanWorkers();
            template.getConnectionFactory().getConnection().close();
        }
    }

    @Test
    void sequanomMappingsAndVersionPublication() throws Exception {
        var template = RedisContainerSupport.createTemplate(redis);
        var versions = new DbVersionService(template, new CatalogPrefixService());
        var service = new VariantScreenService(template, versions, 2, 2, 2);
        String ref = "GATCTTCGGTAGTGCGCATCAACGCGGGACCGTGAGATCCTAATTGAACTGATGTCAGTGC";
        int offset = 30;
        String alt = ref.substring(0, offset) + (ref.charAt(offset) == 'A' ? 'C' : 'A') + ref.substring(offset + 1);
        String header = "variant_id\tref_context\talt_context\tvariant_offset\n";
        String catalog = header + "first\t" + ref + "\t" + alt + "\t" + offset + "\n" +
                "duplicate\t" + ref + "\t" + alt + "\t" + offset + "\n" +
                "swapped\t" + alt + "\t" + ref + "\t" + offset + "\n";
        String rc = VariantScreenServiceTest.reverseComplement(alt);
        String[] seqs = {alt + alt, rc, ref + alt, alt, ref, "N".repeat(40)};
        StringBuilder fastq = new StringBuilder();
        for (int i = 0; i < seqs.length; i++) {
            String q = i == 3 ? "I".repeat(offset) + "!" + "I".repeat(alt.length() - offset - 1) : "I".repeat(seqs[i].length());
            fastq.append("@r").append(i).append('\n').append(seqs[i]).append("\n+\n").append(q).append('\n');
        }
        try {
            var b = service.build(stream(catalog));
            var r = service.scan(stream(fastq.toString()), true);
            assertEquals(3, b.targets());
            assertEquals(31, b.k());
            assertEquals("v3", r.bucketPresenceVersion());
            assertEquals(b.databaseGeneration(), r.databaseGeneration());
            var e = r.evidence();
            assertEquals(3, e.size());
            assertEquals(new VariantScreenService.VariantEvidence("duplicate", 1, 2, 1, "BELOW_ALT_READ_THRESHOLD"), e.get(0));
            assertEquals(new VariantScreenService.VariantEvidence("first", 1, 2, 1, "BELOW_ALT_READ_THRESHOLD"), e.get(1));
            assertEquals(new VariantScreenService.VariantEvidence("swapped", 2, 1, 1, "BELOW_ALT_READ_THRESHOLD"), e.get(2));
            assertEquals(e, service.scan(stream(fastq.toString()), false).evidence());
            template.opsForValue().set(VariantScreenService.PREFIX + ":" + b.databaseSlot() + ":variant:bucket-presence", "corrupt");
            var corrupt = service.scan(stream(fastq.toString()), true);
            assertFalse(corrupt.bucketPrecheckEnabled());
            assertEquals(e, corrupt.evidence());
            var next = service.build(stream(catalog));
            assertEquals(b.databaseGeneration() + 1, next.databaseGeneration());
            assertNotEquals(b.databaseSlot(), next.databaseSlot());
            assertEquals(e, service.scan(stream(fastq.toString()), true).evidence());
            assertThrows(IllegalArgumentException.class, ()->service.build(stream(catalog + "first\t" + ref + "\t" + alt + "\t" + offset + "\n")));
            var after = service.scan(stream(fastq.toString()), true);
            assertEquals(next.databaseGeneration(), after.databaseGeneration());
            assertEquals(e, after.evidence());
        } finally {
            service.shutdownScanWorkers();
            template.getConnectionFactory().getConnection().close();
        }
    }

    @Test
    void mixedIndelsRequireEntireHighQualitySignature() throws Exception {
        var template = RedisContainerSupport.createTemplate(redis);
        var versions = new DbVersionService(template, new CatalogPrefixService());
        var service = new VariantScreenService(template, versions, 2, 2, 2);
        String left = "GATCTTCGGTAGTGCGCATCAACGCGGGAC";
        String right = "CGTGAGATCCTAATTGAACTGATGTCAGTGC";
        int offset = left.length();
        String reference = left + right;
        String inserted = "ATCGGTCAACTGAGTCCGTCAAGTATCCGTGGTATTGCTACGTGACTGCA";
        String alternate = left + inserted + right;
        var insertion = new VariantScreenService.Target("ins", reference, alternate, offset);
        var deletion = new VariantScreenService.Target("del", alternate, reference, offset);
        String longMotif = insertion.altSignature().sequence();
        long seed = insertion.altSignature().seed();
        int seedStart = -1;
        for (int i = 0; i + 31 <= longMotif.length(); i++) {
            if (VariantScreenService.canonical31(longMotif.substring(i, i + 31)) == seed) {
                seedStart = i;
                break;
            }
        }
        assertTrue(seedStart >= 0);
        String partial = longMotif.substring(seedStart, seedStart + 31);
        int lowQualityPos = seedStart > 0 ? 0 : longMotif.length() - 1;
        String lowQuality = "I".repeat(lowQualityPos) + "!" +
                "I".repeat(longMotif.length() - lowQualityPos - 1);
        String header = "variant_id\tref_context\talt_context\tvariant_offset\n";
        String catalog = header + "ins\t" + reference + "\t" + alternate + "\t" + offset + "\n" +
                "del\t" + alternate + "\t" + reference + "\t" + offset + "\n";
        String[] seqs = {longMotif, VariantScreenServiceTest.reverseComplement(longMotif),
                longMotif + longMotif, insertion.refSignature().sequence(),
                insertion.refSignature().sequence() + "NNNN" + longMotif, partial, longMotif};
        StringBuilder fastq = new StringBuilder();
        for (int i = 0; i < seqs.length; i++) {
            fastq.append("@r").append(i).append('\n').append(seqs[i]).append("\n+\n")
                    .append(i == seqs.length - 1 ? lowQuality : "I".repeat(seqs[i].length())).append('\n');
        }
        try {
            var built = service.build(stream(catalog));
            assertEquals(2, built.targets());
            assertEquals(4, built.bucketPresenceExpectedKeys());
            var screened = service.scan(stream(fastq.toString()), true);
            assertEquals(java.util.List.of(
                    new VariantScreenService.VariantEvidence("del", 3, 1, 1, "BELOW_ALT_READ_THRESHOLD"),
                    new VariantScreenService.VariantEvidence("ins", 1, 3, 1, "ALT_EVIDENCE")),
                    screened.evidence());
            assertEquals(screened.evidence(), service.scan(stream(fastq.toString()), false).evidence());
            var published = service.build(stream(catalog));
            assertEquals(built.databaseGeneration() + 1, published.databaseGeneration());
            assertEquals(screened.evidence(), service.scan(stream(fastq.toString()), true).evidence());
        } finally {
            service.shutdownScanWorkers();
            template.getConnectionFactory().getConnection().close();
        }
    }


    @Test
    void distributedPrincipalQuotaIsIndependentOfPodAndRecoversAfterRelease() {
        var firstPod = RedisContainerSupport.createTemplate(redis);
        var secondPod = RedisContainerSupport.createTemplate(redis);
        InputLimits limits = InputLimits.defaults();
        try (var first = PrincipalScanLease.acquire(firstPod, "https://issuer", "same-user", limits);
             var second = PrincipalScanLease.acquire(secondPod, "https://issuer", "same-user", limits);
             var other = PrincipalScanLease.acquire(secondPod, "https://issuer", "other-user", limits)) {
            assertThrows(CapacityExceededException.class,
                    () -> PrincipalScanLease.acquire(firstPod, "https://issuer", "same-user", limits));
            first.close();
            try (var recovered = PrincipalScanLease.acquire(secondPod, "https://issuer", "same-user", limits)) {
                assertNotNull(recovered);
            }
        } finally {
            firstPod.getConnectionFactory().getConnection().close();
            secondPod.getConnectionFactory().getConnection().close();
        }
    }

    @Test
    void boundedCatalogAndScanWorkRejectEntireOperationAndRecover() throws Exception {
        var template = RedisContainerSupport.createTemplate(redis);
        var versions = new DbVersionService(template, new CatalogPrefixService());
        var limits = new InputLimits(100000, 100000, 100, 100, 100, 100, 1000, 4,
                2, 5, 2, 2, 2, 2, 10);
        var service = new VariantScreenService(template, versions, 2, 4, 2, limits);
        String ref = "GATCTTCGGTAGTGCGCATCAACGCGGGACCGTGAGATCCTAATTGAACTGATGTCAGTGC";
        int pos = 30;
        String alt = ref.substring(0, pos) + (ref.charAt(pos) == 'A' ? 'C' : 'A') + ref.substring(pos + 1);
        String row = "\t" + ref + "\t" + alt + "\t" + pos + "\n";
        String header = "variant_id\tref_context\talt_context\tvariant_offset\n";
        String read = "@r\n" + alt + "\n+\n" + "I".repeat(alt.length()) + "\n";
        try {
            var built = service.build(stream(header + "first" + row));
            var before = service.scan(stream(read), true);
            assertEquals(1, before.evidence().size());
            assertThrows(InputLimitException.class,
                    () -> service.build(stream(header + "first" + row + "second" + row + "third" + row)));
            assertEquals(built.databaseGeneration(), service.scan(stream(read), true).databaseGeneration());
            assertThrows(InputLimitException.class, () -> service.scan(stream(read.repeat(3)), true));
            assertEquals(before.evidence(), service.scan(stream(read), true).evidence());
        } finally {
            service.shutdownScanWorkers();
            template.getConnectionFactory().getConnection().close();
        }
    }

    @Test
    void deadlineCheckedAfterBlockingReadAndReleasedForNextRequest() throws Exception {
        var template = RedisContainerSupport.createTemplate(redis);
        var versions = new DbVersionService(template, new CatalogPrefixService());
        var limits = new InputLimits(100000, 100000, 100, 100, 100, 100, 1000, 1,
                1, 1, 1, 10, 100, 1000, 10);
        var service = new VariantScreenService(template, versions, 1, 1, 1, limits);
        String ref = "GATCTTCGGTAGTGCGCATCAACGCGGGACCGTGAGATCCTAATTGAACTGATGTCAGTGC";
        int pos = 30;
        String alt = ref.substring(0, pos) + (ref.charAt(pos) == 'A' ? 'C' : 'A') + ref.substring(pos + 1);
        String headers = "variant_id\tref_context\talt_context\tvariant_offset\n";
        String read = "@r\n" + alt + "\n+\n" + "I".repeat(alt.length()) + "\n";
        try {
            service.build(stream(headers + "first\t" + ref + "\t" + alt + "\t" + pos + "\n"));
            byte[] data = read.getBytes(StandardCharsets.UTF_8);
            var delayed = new ByteArrayInputStream(data) {
                @Override
                public synchronized int read(byte[] b, int off, int len) {
                    try {
                        Thread.sleep(1100);
                    } catch (InterruptedException e) {
                        Thread.currentThread().interrupt();
                    }
                    return super.read(b, off, len);
                }
            };
            assertThrows(OperationDeadlineExceededException.class, () -> service.scan(delayed, true));
            assertEquals(1, service.scan(stream(read), true).evidence().size());
        } finally {
            service.shutdownScanWorkers();
            template.getConnectionFactory().getConnection().close();
        }
    }

}
