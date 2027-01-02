package by.vs.sequanom.service;

import org.junit.jupiter.api.Test;
import by.vs.sequanom.config.InputLimits;
import by.vs.sequanom.exception.CapacityExceededException;

import java.io.ByteArrayInputStream;
import java.time.Duration;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;

import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;

import static org.junit.jupiter.api.Assertions.*;

class VariantScreenServiceTest {

    private final String ref = "GATCTTCGGTAGTGCGCATCAACGCGGGACCGTGAGATCCTAATTGAACTGATGTCAGTGC";
    private final int offset = 30;
    private final String alt = ref.substring(0, offset) + (ref.charAt(offset) == 'A' ? 'C' : 'A') + ref.substring(offset + 1);
    private final VariantScreenService.Target target = new VariantScreenService.Target("v", ref, alt, offset);

    @Test
    void rejectsConcurrentScanBeforeAcquiringReadLeaseAndRecoversPermit() throws Exception {
        var versions = mock(DbVersionService.class);
        var limits = new InputLimits(100, 100, 1, 1, 100, 100, 100, 1);
        var service = new VariantScreenService(null, versions, 1, 1, 1, limits);
        var entered = new CountDownLatch(1);
        var release = new CountDownLatch(1);
        when(versions.acquireReadLease(anyString(), anyString(), anyString(), any(Duration.class)))
                .thenAnswer(i -> {
                    entered.countDown();
                    if (!release.await(5, TimeUnit.SECONDS)) throw new IllegalStateException("test timeout");
                    throw new IllegalArgumentException("simulated failure");
                });
        try (var worker = Executors.newSingleThreadExecutor()) {
            var first = worker.submit(() -> assertThrows(IllegalArgumentException.class,
                    () -> service.scan(new ByteArrayInputStream(new byte[0]), true)));
            try {
                assertTrue(entered.await(5, TimeUnit.SECONDS));
                assertThrows(CapacityExceededException.class,
                        () -> service.scan(new ByteArrayInputStream(new byte[0]), true));
                verify(versions, times(1)).acquireReadLease(anyString(), anyString(), anyString(), any(Duration.class));
            } finally {
                release.countDown();
            }
            first.get(5, TimeUnit.SECONDS);
            assertThrows(IllegalArgumentException.class,
                    () -> service.scan(new ByteArrayInputStream(new byte[0]), true));
            verify(versions, times(2)).acquireReadLease(anyString(), anyString(), anyString(), any(Duration.class));
        } finally {
            service.shutdownScanWorkers();
        }
    }

    @Test
    void invalidTargetsRejected() {
        assertThrows(IllegalArgumentException.class, () -> new VariantScreenService.Target("v", ref, ref, offset));
        assertThrows(IllegalArgumentException.class, () -> new VariantScreenService.Target("v", ref, alt, 3));
    }

    @Test
    void rejectsSnvWhenEitherSignatureOccursInOppositeContext() {
        String left = "ACGTCGATCGGATCA", right = "TGCAGTACGATCGTA";
        String refMotif = left + "A" + right, altMotif = left + "G" + right;
        String spacer = "TTTTTTTTTT";
        for (String repeated : new String[]{refMotif, altMotif,
                reverseComplement(refMotif), reverseComplement(altMotif)}) {
            String refContext = refMotif + spacer + repeated;
            String altContext = altMotif + spacer + repeated;
            var failure = assertThrows(IllegalArgumentException.class, () -> new VariantScreenService.Target(
                    "repeat-snv", refContext, altContext, 15));
            assertTrue(failure.getMessage().contains("no allele-specific signature"));
        }
        var valid = new VariantScreenService.Target("unique-snv", refMotif, altMotif, 15);
        assertEquals(refMotif, valid.refSignature().sequence());
        assertEquals(altMotif, valid.altSignature().sequence());
    }

    @Test
    void shortIndelsAndSubstitutionsKeepBothFlanks() {
        String left = ref.substring(0, offset);
        String right = ref.substring(offset);
        String inserted = "CCGATAATGC";
        var insertion = new VariantScreenService.Target("ins", ref, left + inserted + right, offset);
        assertEquals(31, insertion.refSignature().sequence().length());
        assertEquals(40, insertion.altSignature().sequence().length());
        assertEquals(left.substring(left.length() - 15) + inserted + right.substring(0, 15),
                insertion.altSignature().sequence());
        var deletion = new VariantScreenService.Target("del", insertion.alt(), insertion.ref(), offset);
        assertEquals(insertion.altSignature(), deletion.refSignature());
        assertEquals(insertion.refSignature(), deletion.altSignature());
        var maxLength = new VariantScreenService.Target("max", ref, left + "ACGT".repeat(12) + "AC" + right, offset);
        assertEquals(80, maxLength.altSignature().sequence().length());

        var substitution = new VariantScreenService.Target("mnv", ref,
                left + (right.charAt(0) == 'A' ? "C" : "A") +
                        (right.charAt(1) == 'A' ? "C" : "A") + right.substring(2), offset);
        assertEquals(32, substitution.refSignature().sequence().length());
        assertEquals(32, substitution.altSignature().sequence().length());
    }

    @Test
    void rejectsUnsupportedOrIndistinguishableEdits() {
        String left = ref.substring(0, offset), right = ref.substring(offset);
        assertThrows(IllegalArgumentException.class, () -> new VariantScreenService.Target(
                "big", ref, left + "ACG".repeat(17) + right, offset));
        assertThrows(IllegalArgumentException.class, () -> new VariantScreenService.Target(
                "complex", ref, left + "TTT" + (right.charAt(1) == 'A' ? "C" : "A") + right.substring(2), offset));
        assertThrows(IllegalArgumentException.class, () -> new VariantScreenService.Target(
                "unobservable", "A".repeat(61), "A".repeat(62), 30));
        assertThrows(IllegalArgumentException.class, () -> new VariantScreenService.Target(
                "bad-offset", ref, alt, offset - 1));
    }

    @Test
    void filterGeometryChecksumAndGenerationMismatchFailOpen() {
        var filter = VariantScreenService.BucketPresence.forExpectedKeys(1000);
        filter.add(12345L);
        String encoded = filter.encode("build-a");
        assertTrue(VariantScreenService.BucketPresence.decode(encoded, "build-a").mightContain(12345L));
        assertNull(VariantScreenService.BucketPresence.decode(encoded, "build-b"));
        assertNull(VariantScreenService.BucketPresence.decode(encoded, null));
        assertNull(VariantScreenService.BucketPresence.decode(encoded.replace("v3:1048576:3:", "v3:2097152:3:"), "build-a"));
        assertNull(VariantScreenService.BucketPresence.decode(encoded.replace("v3:1048576:3:", "v3:1048576:4:"), "build-a"));
        assertNull(VariantScreenService.BucketPresence.decode(encoded.substring(0, encoded.length() - 3), "build-a"));
        assertNull(VariantScreenService.BucketPresence.decode("v9:unknown", "build-a"));
        assertNull(VariantScreenService.BucketPresence.decode(null, "build-a"));
        assertNull(VariantScreenService.BucketPresence.forExpectedKeys(Long.MAX_VALUE));
        assertNull(VariantScreenService.BucketPresence.forExpectedKeys(0));
        assertEquals(Long.MAX_VALUE, VariantScreenService.BucketPresence.upperBound(Long.MAX_VALUE));
    }

    static String reverseComplement(String seq) {
        StringBuilder out = new StringBuilder();
        for (int i = seq.length() - 1; i >= 0; i--) out.append("TGCA".charAt("ACGT".indexOf(seq.charAt(i))));
        return out.toString();
    }

    @Test
    void exactGeometryAndFalsePositiveRate() {
        assertEquals(52, VariantScreenService.BucketPresence.upperBound(26));
        var small = VariantScreenService.BucketPresence.forExpectedKeys(52);
        var large = VariantScreenService.BucketPresence.forExpectedKeys(200000);
        assertEquals(1 << 20, small.sizeBits());
        assertEquals(1 << 22, large.sizeBits());
        assertEquals(3, large.hashCount());
        assertEquals(200000, large.expectedKeys());
        assertTrue(large.estimatedFpr() <= VariantScreenService.BucketPresence.TARGET_FPR);
        java.util.Random r = new java.util.Random(2026);
        for (int i = 0; i < 200000; i++) large.add(r.nextLong() & ((1L << 62) - 1));
        int fp = 0;
        for (int i = 0; i < 20000; i++) if (large.mightContain(r.nextLong() & ((1L << 62) - 1))) fp++;
        assertTrue(fp <= 200, "FP=" + fp);
    }

    @Test
    void rollingSequAnomMatchesIndependentSubstringOracle() {
        java.util.Random random = new java.util.Random(3125);
        for (int trial = 0; trial < 200; trial++) {
            StringBuilder seq = new StringBuilder(), qual = new StringBuilder();
            for (int j = 0; j < 200; j++) {
                seq.append("ACGTACGTACGTN".charAt(random.nextInt(13)));
                qual.append(random.nextInt(30) == 0 ? '!' : ':');
            }
            var actual = new java.util.ArrayList<Long>();
            VariantScreenService.windows31(seq.toString(), qual.toString(), actual::add);
            var expected = new java.util.ArrayList<Long>();
            for (int j = 0; j + 31 <= seq.length(); j++) {
                String m = seq.substring(j, j + 31);
                if (m.indexOf('N') >= 0 || qual.substring(j, j + 31).indexOf('!') >= 0) continue;
                String rc = reverseComplement(m);
                String canonical = m.compareTo(rc) <= 0 ? m : rc;
                long value = 0;
                for (char b : canonical.toCharArray()) value = value * 4 + "ACGT".indexOf(b);
                expected.add(value);
                assertEquals(value, VariantScreenService.canonical31(m));
                assertEquals(value, VariantScreenService.canonical31(rc));
            }
            assertEquals(expected, actual);
        }
    }

    @Test
    void exactBloomUsesFullWidthAndRejectsIncompatiblePayload() {
        var filter = VariantScreenService.BucketPresence.forExpectedKeys(200000);
        assertNotNull(filter);
        java.util.Random r = new java.util.Random(25);
        long[] keys = new long[200000];
        for (int i = 0; i < keys.length; i++) {
            keys[i] = r.nextLong() & ((1L << 62) - 1);
            filter.add(keys[i]);
        }
        String payload = filter.encode("exact-build");
        var restored = VariantScreenService.BucketPresence.decode(payload, "exact-build");
        assertNotNull(restored);
        for (long key : keys) assertTrue(restored.mightContain(key));
        assertNull(VariantScreenService.BucketPresence.decode(payload.replaceFirst("v3:", "v2:"), "exact-build"));
        assertNull(VariantScreenService.BucketPresence.decode(payload, "other"));
        assertNull(VariantScreenService.BucketPresence.decode(payload.substring(0, payload.length() - 8), "exact-build"));
        assertNull(VariantScreenService.BucketPresence.decode("v1:bad:data", "exact-build"));
    }

    @Test
    void invalidInfrastructureSettingsRejected() {
        assertThrows(IllegalArgumentException.class, () -> new VariantScreenService(null, null, 0, 64, 1));
        assertThrows(IllegalArgumentException.class, () -> new VariantScreenService(null, null, 64, 1025, 1));
        assertThrows(IllegalArgumentException.class, () -> new VariantScreenService(null, null, 64, 64, 0));
        assertThrows(IllegalArgumentException.class, () -> new VariantScreenService(null, null, 64, 64, 9));
        var valid = new VariantScreenService(null, null, 64, 128, 2);
        valid.shutdownScanWorkers();
    }
}
