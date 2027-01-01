package by.vs.sequanom.service;

import by.vs.sequanom.config.InputLimits;
import by.vs.sequanom.io.BoundedLineReader;
import by.vs.sequanom.io.DeadlineInputStream;
import by.vs.sequanom.exception.OperationDeadlineExceededException;
import by.vs.sequanom.io.LimitedInputStream;
import by.vs.sequanom.io.StreamingFastqReader;
import by.vs.sequanom.exception.InputLimitException;
import by.vs.sequanom.exception.CapacityExceededException;
import org.springframework.beans.factory.annotation.Autowired;
import by.vs.sequanom.exception.LockOwnershipLostException;
import org.springframework.beans.factory.annotation.Qualifier;
import org.springframework.beans.factory.annotation.Value;
import jakarta.annotation.PreDestroy;
import org.springframework.data.redis.core.Cursor;
import org.springframework.data.redis.core.ScanOptions;
import org.springframework.data.redis.core.RedisCallback;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.stereotype.Service;

import java.io.*;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.security.DigestInputStream;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.concurrent.atomic.AtomicLong;
import java.util.concurrent.atomic.AtomicReference;
import org.springframework.security.core.context.SecurityContextHolder;
import java.util.*;
import java.util.concurrent.*;

@Service
public class VariantScreenService {

    static final String PREFIX = "human-snv-sequanom-v1";

    static final int FLANK = 15, MOTIF_SIZE = 2 * FLANK + 1, MIN_PHRED = 25;
    static final int MIN_ALT_READS = 3;
    static final int MAX_EDIT_LENGTH = 50;
    private static final Duration READ_TTL = Duration.ofMinutes(3);
    private final StringRedisTemplate redis;
    private final DbVersionService versions;
    private final int seedBatchSize, scanBatchSize, scanParallelism;

    private final ExecutorService scanExecutor;
    private final Semaphore scanSlots;
    private final InputLimits limits;
    private final Semaphore requestSlots;
    private final Semaphore buildSlots = new Semaphore(1);

    public VariantScreenService(StringRedisTemplate redis, DbVersionService versions,
                                int seedBatchSize, int scanBatchSize, int scanParallelism) {
        this(redis, versions, seedBatchSize, scanBatchSize, scanParallelism, InputLimits.defaults());
    }

    @Autowired
    public VariantScreenService(@Qualifier("geneRedisTemplate") StringRedisTemplate redis,
                                DbVersionService versions,
                                @Value("${screener.variants.seed-batch-size:64}") int seedBatchSize,
                                @Value("${screener.variants.scan-batch-size:64}") int scanBatchSize,
                                @Value("${screener.variants.analyze-parallelism:1}") int scanParallelism,
                                InputLimits limits) {
        if (seedBatchSize < 1 || seedBatchSize > 1024 || scanBatchSize < 1 || scanBatchSize > 1024 ||
                scanParallelism < 1 || scanParallelism > 8) {
            throw new IllegalArgumentException("variant batch sizes must be 1..1024 and parallelism 1..8");
        }
        this.limits = limits;
        this.requestSlots = new Semaphore(limits.concurrentScans());
        this.redis = redis;
        this.versions = versions;
        this.seedBatchSize = seedBatchSize;
        this.scanBatchSize = scanBatchSize;
        this.scanParallelism = scanParallelism;
        this.scanExecutor = scanParallelism == 1 ? null : Executors.newFixedThreadPool(scanParallelism);
        this.scanSlots = scanParallelism == 1 ? null : new Semaphore(2 * scanParallelism, true);
    }

    @PreDestroy
    void shutdownScanWorkers() {
        if (scanExecutor != null) scanExecutor.shutdown();
    }

    public record Target(String id, String ref, String alt, int offset) {

        public Target {
            if (id == null || id.isBlank() || id.length() > 200 || id.chars().anyMatch(Character::isISOControl)) {
                throw new IllegalArgumentException("invalid target ID");
            }
            if (ref == null || alt == null || ref.length() > 1000 || alt.length() > 1000 ||
                    offset < FLANK || offset > Math.min(ref.length(), alt.length()) - FLANK ||
                    !ref.matches("[ACGT]+") || !alt.matches("[ACGT]+") || ref.equals(alt) ||
                    !ref.substring(0, offset).equals(alt.substring(0, offset))) {
                throw new IllegalArgumentException("invalid variant context for " + id);
            }
            int[] edits = editLengths(ref, alt, offset);
            int refEdit = edits[0], altEdit = edits[1];
            if (Math.max(refEdit, altEdit) > MAX_EDIT_LENGTH ||
                    (refEdit != altEdit && refEdit != 0 && altEdit != 0) ||
                    (refEdit == altEdit && ref.charAt(offset) == alt.charAt(offset))) {
                throw new IllegalArgumentException("expected SNV, substitution or pure indel of 1..50 bases: " + id);
            }
            if (ref.length() - offset - refEdit < FLANK || alt.length() - offset - altEdit < FLANK) {
                throw new IllegalArgumentException("variant must have at least 15 shared bases on each flank: " + id);
            }
            if (refEdit != 1 || altEdit != 1) {
                makeSignature(ref, alt, offset, refEdit, id);
                makeSignature(alt, ref, offset, altEdit, id);
            }
        }

        private static int[] editLengths(String ref, String alt, int offset) {
            int suffix = 0;
            int limit = Math.min(ref.length(), alt.length()) - offset;
            while (suffix < limit &&
                    ref.charAt(ref.length() - suffix - 1) == alt.charAt(alt.length() - suffix - 1)) {
                suffix++;
            }
            return new int[]{ref.length() - offset - suffix, alt.length() - offset - suffix};
        }

        AlleleSignature refSignature() {
            int[] edits = editLengths(ref, alt, offset);
            return edits[0] == 1 && edits[1] == 1
                    ? signature(ref.substring(offset - FLANK, offset + FLANK + 1), alt)
                    : makeSignature(ref, alt, offset, edits[0], id);
        }

        AlleleSignature altSignature() {
            int[] edits = editLengths(ref, alt, offset);
            return edits[0] == 1 && edits[1] == 1
                    ? signature(alt.substring(offset - FLANK, offset + FLANK + 1), ref)
                    : makeSignature(alt, ref, offset, edits[1], id);
        }

        private static AlleleSignature makeSignature(String allele, String opposite, int offset,
                                                      int editLength, String id) {
            int right = offset + editLength + FLANK;
            int left = offset - FLANK;
            if (editLength == 0) {
                if (right < allele.length()) {
                    String candidate = allele.substring(left, right + 1);
                    if (!containsEitherOrientation(opposite, candidate)) {
                        return signature(candidate, opposite);
                    }
                }
                if (left > 0) {
                    String candidate = allele.substring(left - 1, right);
                    if (!containsEitherOrientation(opposite, candidate)) {
                        return signature(candidate, opposite);
                    }
                }
            } else {
                String candidate = allele.substring(left, right);
                if (!containsEitherOrientation(opposite, candidate)) {
                    return signature(candidate, opposite);
                }
            }
            throw new IllegalArgumentException("no allele-specific signature with 15-base flanks for " + id);
        }
    }

    record AlleleSignature(String sequence, long seed) {}

    private static AlleleSignature signature(String sequence, String opposite) {
        if (sequence.length() == MOTIF_SIZE) {
            return new AlleleSignature(sequence, canonical31(sequence));
        }
        int center = (sequence.length() - MOTIF_SIZE) / 2;
        String seed = sequence.substring(center, center + MOTIF_SIZE);
        int bestDistance = Integer.MAX_VALUE;
        for (int i = 0; i + MOTIF_SIZE <= sequence.length(); i++) {
            int distance = Math.abs(i - center);
            if (distance >= bestDistance) continue;
            String candidate = sequence.substring(i, i + MOTIF_SIZE);
            if (!containsEitherOrientation(opposite, candidate)) {
                seed = candidate;
                bestDistance = distance;
            }
        }
        return new AlleleSignature(sequence, canonical31(seed));
    }

    private static boolean containsEitherOrientation(String sequence, String motif) {
        return sequence.contains(motif) || sequence.contains(reverseComplement(motif));
    }

    private static String reverseComplement(String sequence) {
        StringBuilder reverse = new StringBuilder(sequence.length());
        for (int i = sequence.length() - 1; i >= 0; i--) {
            reverse.append("TGCA".charAt(baseCode(sequence.charAt(i))));
        }
        return reverse.toString();
    }

    private static String alleleMember(char allele, String id, AlleleSignature signature) {
        if (signature.sequence().length() == MOTIF_SIZE) {
            return allele + id;
        }
        return Character.toLowerCase(allele) + signature.sequence() + ":" + id;
    }

    public record BuildResult(String databaseSlot, long databaseGeneration, long targets, long buildMs,
                              int k, int seedBatchSize,
                              long bucketPresenceExpectedKeys, long bucketPresenceKeysScanned,
                              int bucketPresenceBits, int bucketPresenceHashes, Double bucketPresenceEstimatedFpr) {}
    public record VariantEvidence(String variantId, long refReads, long altReads, long ambiguousReads, String status) {}
    public record ScreenResult(String databaseSlot, long databaseGeneration, long indexedTargets, long readsProcessed,
                               long eligibleReads, long candidatePairs, long redisBucketLookups, boolean bucketPrecheckEnabled,
                               int bucketPresenceBits, int bucketPresenceHashes, String bucketPresenceVersion,
                               long scanMs, int minAltReads,
                               int minBasePhred, int scanBatchSize, int scanParallelism,
                               String interpretation, List<VariantEvidence> evidence) {}

    public BuildResult build(InputStream input) throws IOException {
        if (!buildSlots.tryAcquire()) throw new CapacityExceededException("catalog build already in progress; retry later");
        try {
            ScanBudget budget = new ScanBudget(limits);
            MessageDigest digest = sha256();
            BuildResult result = buildLimited(new DigestInputStream(new DeadlineInputStream(input, budget::check), digest), budget);
            AuditLog.catalogPublished(AuditLog.subject(SecurityContextHolder.getContext().getAuthentication()),
                    result, HexFormat.of().formatHex(digest.digest()));
            return result;
        } finally {
            buildSlots.release();
        }
    }

    private BuildResult buildLimited(InputStream input, ScanBudget budget) throws IOException {
        String prefix = PREFIX;
        long start = System.nanoTime();
        String buildId = UUID.randomUUID().toString(), slot = null;
        boolean began = false, complete = false;
        try (BoundedLineReader in = new BoundedLineReader(new LimitedInputStream(input, limits.catalogBytes()), StandardCharsets.UTF_8)) {
            String header = in.readLine(limits.catalogLineLength());
            if (header == null || !header.strip().equals("variant_id\tref_context\talt_context\tvariant_offset"))
                throw new IllegalArgumentException("expected TSV header: variant_id, ref_context, alt_context, variant_offset");
            versions.snapshot(prefix);
            slot = versions.acquireBuild(prefix, buildId);
            versions.clearSlotForBuild(prefix, slot, buildId);
            versions.beginBuild(prefix, slot, buildId);
            began = true;
            String base = DbVersionService.dataPrefix(prefix, slot);
            long count = 0;
            List<Target> targets = new ArrayList<>(seedBatchSize);
            String line;
            while ((line = in.readLine(limits.catalogLineLength())) != null) {
                budget.check();
                if (line.isBlank()) continue;
                if (count + targets.size() >= limits.targets())
                    throw new InputLimitException("catalog exceeds " + limits.targets() + " targets");
                String[] p = line.split("\t", -1);
                if (p.length != 4) throw new IllegalArgumentException("invalid TSV row #" + (count + targets.size() + 2));
                int offset;
                try {
                    offset = Integer.parseInt(p[3]);
                } catch (NumberFormatException e) {
                    throw new IllegalArgumentException("invalid variant offset at TSV row #" + (count + targets.size() + 2));
                }
                Target v = new Target(p[0], p[1].toUpperCase(Locale.ROOT),
                        p[2].toUpperCase(Locale.ROOT), offset);
                targets.add(v);
                if (targets.size() >= seedBatchSize) {
                    addExactBatch(prefix, slot, buildId, targets);
                    count += targets.size();
                    targets.clear();
                    assertBuild(prefix, buildId);
                }
            }
            if (!targets.isEmpty()) {
                addExactBatch(prefix, slot, buildId, targets);
                count += targets.size();
            }
            if (count == 0) throw new IllegalArgumentException("empty target catalog");
            versions.writeCatalogValue(prefix, slot, buildId, "variant:count", Long.toString(count));

            long expectedKeys = BucketPresence.upperBound(count);
            BucketPresence presence = BucketPresence.forExpectedKeys(expectedKeys);
            long presenceScanned = 0;
            if (presence != null) {
                assertBuild(prefix, buildId);
                ScanOptions opts = ScanOptions.scanOptions()
                        .match(base + "variant:exact:m:*").count(4096).build();
                try (Cursor<String> cursor = redis.scan(opts)) {
                    while (cursor.hasNext()) {
                        budget.check();
                        String key = cursor.next();
                        presence.add(Long.parseLong(key.substring((base + "variant:exact:m:").length())));
                        if (++presenceScanned % 16384 == 0) assertBuild(prefix, buildId);
                    }
                }

                if (presenceScanned > 0) versions.writeCatalogValue(prefix, slot, buildId, "variant:bucket-presence", presence.encode(buildId));
                else presence = null;
            }
            assertBuild(prefix, buildId);

            budget.check();
            versions.completeBuild(prefix, slot, buildId);
            budget.check();
            long generation = versions.activateBuiltSlot(prefix, slot, buildId);
            complete = true;
            return new BuildResult(slot, generation, count, elapsedMs(start), MOTIF_SIZE, seedBatchSize,
                    expectedKeys, presenceScanned, presence == null ? 0 : presence.size,
                    presence == null ? 0 : presence.hashes, presence == null ? null : presence.estimatedFpr());
        } finally {
            if (began && !complete) versions.failBuild(prefix, slot, buildId);
            versions.releaseBuild(prefix, buildId);
        }
    }

    private void assertBuild(String prefix, String id) {
        if (!versions.renewBuild(prefix, id, Duration.ofHours(4)))
            throw new LockOwnershipLostException("variant catalog build lease lost");
    }

    private void addExactBatch(String prefix, String slot, String buildId, List<Target> targets) {
        Map<String, String> ids = new HashMap<>();
        Map<Long, Set<String>> motifs = new HashMap<>();
        for (Target t : targets) {
            if (ids.put(t.id(), "1") != null) throw new IllegalArgumentException("duplicate target ID: " + t.id());
            AlleleSignature ref = t.refSignature(), alt = t.altSignature();
            motifs.computeIfAbsent(ref.seed(), ignored -> new HashSet<>()).add(alleleMember('R', t.id(), ref));
            motifs.computeIfAbsent(alt.seed(), ignored -> new HashSet<>()).add(alleleMember('A', t.id(), alt));
        }
        versions.writeCatalogBatch(prefix, slot, buildId, ids, motifs, limits.bucketMembers());
    }

    private static final long MASK31 = (1L << 62) - 1;

    private static int baseCode(char c) {
        return switch (c) {
            case 'A' -> 0;
            case 'C' -> 1;
            case 'G' -> 2;
            case 'T' -> 3;
            default -> -1;
        };
    }

    static long canonical31(String motif) {
        if (motif.length() != MOTIF_SIZE) throw new IllegalArgumentException("expected 31-mer");
        long f = 0, r = 0;
        for (int i = 0; i < MOTIF_SIZE; i++) {
            int b = baseCode(motif.charAt(i));
            if (b < 0) throw new IllegalArgumentException("non-ACGT motif");
            f = (f << 2) | b;
            r = (r >>> 2) | ((long) (3 - b) << 60);
        }
        return Math.min(f, r);
    }

    static void windows31(String seq, String q, java.util.function.LongConsumer emit) {
        long f = 0, r = 0;
        int run = 0;
        for (int i = 0; i < seq.length(); i++) {
            int b = baseCode(seq.charAt(i));
            if (b < 0 || q.charAt(i) - 33 < MIN_PHRED) {
                f = 0;
                r = 0;
                run = 0;
                continue;
            }
            f = ((f << 2) | b) & MASK31;
            r = (r >>> 2) | ((long) (3 - b) << 60);
            if (++run >= MOTIF_SIZE) emit.accept(Math.min(f, r));
        }
    }

    private static MessageDigest sha256() {
        try {
            return MessageDigest.getInstance("SHA-256");
        } catch (NoSuchAlgorithmException e) {
            throw new IllegalStateException(e);
        }
    }

    private static final int EXACT_LOOKUP_CHUNK = 4096;

    private static final class ScanBudget {
        final long endNanos;
        final AtomicLong candidatesLeft;
        final AtomicReference<RuntimeException> failure = new AtomicReference<>();

        ScanBudget(InputLimits limits) {
            endNanos = System.nanoTime() + TimeUnit.SECONDS.toNanos(limits.scanSeconds());
            candidatesLeft = new AtomicLong(limits.totalCandidates());
        }

        RuntimeException fail(RuntimeException cause) {
            failure.compareAndSet(null, cause);
            return failure.get();
        }

        void check() {
            RuntimeException problem = failure.get();
            if (problem != null) throw problem;
            if (System.nanoTime() - endNanos >= 0 || Thread.currentThread().isInterrupted())
                throw fail(new OperationDeadlineExceededException());
        }

        long remaining() {
            check();
            return Math.max(1, endNanos - System.nanoTime());
        }

        void charge(long amount) {
            check();
            if (candidatesLeft.addAndGet(-amount) < 0)
                throw fail(new InputLimitException("scan candidate work budget exceeded"));
        }
    }

    private static final class BatchBudget {
        final ScanBudget request;
        long remaining;

        BatchBudget(ScanBudget request, InputLimits limits) {
            this.request = request;
            remaining = limits.batchCandidates();
        }

        void charge(long amount) {
            if (amount > remaining)
                throw request.fail(new InputLimitException("scan batch candidate work budget exceeded"));
            remaining -= amount;
            request.charge(amount);
        }
    }

    private BatchResult verifyExactBatch(String base, List<StreamingFastqReader.Record> reads,
                                         Map<String, long[]> counts, BucketPresence presence, ScanBudget budget) {
        List<Map<String, Integer>> outcomes = new ArrayList<>(reads.size());
        for (int i = 0; i < reads.size(); i++) outcomes.add(new HashMap<>());
        Map<Long, BitSet> pending = new LinkedHashMap<>();
        long[] lookups = {0};
        BatchBudget batchBudget = new BatchBudget(budget, limits);
        for (int i = 0; i < reads.size(); i++) {
            budget.check();
            final int pos = i;
            var read = reads.get(i);
            windows31(read.sequence(), read.quality(), key -> {
                if (presence != null && !presence.mightContain(key)) return;
                pending.computeIfAbsent(key, ignored -> new BitSet()).set(pos);
                if (pending.size() >= EXACT_LOOKUP_CHUNK) {
                    lookups[0] += fetchExact(base, pending, outcomes, reads, batchBudget);
                    pending.clear();
                }
            });
        }
        lookups[0] += fetchExact(base, pending, outcomes, reads, batchBudget);
        long pairs = 0;
        for (Map<String, Integer> row : outcomes) {
            budget.check();
            for (var e : row.entrySet()) {
                pairs++;
                if (!counts.containsKey(e.getKey()) && counts.size() >= limits.evidence())
                    throw budget.fail(new InputLimitException("scan evidence limit exceeded"));
                counts.computeIfAbsent(e.getKey(), ignored -> new long[3])[e.getValue() - 1]++;
            }
        }
        return new BatchResult(pairs, lookups[0]);
    }

    private long fetchExact(String base, Map<Long, BitSet> pending, List<Map<String, Integer>> outcomes,
                            List<StreamingFastqReader.Record> reads, BatchBudget budget) {
        if (pending.isEmpty()) return 0;
        budget.request.check();
        List<Object> sizes = redis.executePipelined((RedisCallback<Object>) c -> {
            for (long key : pending.keySet()) c.setCommands().sCard(bytes(base + "variant:exact:m:" + key));
            return null;
        });
        if (sizes.size() != pending.size()) throw new IllegalStateException("incomplete exact motif cardinality");
        Map<Long, BitSet> chunk = new LinkedHashMap<>();
        long chunkMembers = 0;
        int pos = 0;
        for (var entry : pending.entrySet()) {
            budget.request.check();
            Object cardinality = sizes.get(pos++);
            if (!(cardinality instanceof Long count) || count < 0)
                throw new IllegalStateException("invalid exact motif cardinality");
            if (count > limits.bucketMembers())
                throw budget.request.fail(new InputLimitException("catalog motif fan-out limit exceeded"));
            if (count == 0) continue;
            budget.charge(count * entry.getValue().cardinality());
            if (chunkMembers + count > 4096) {
                fetchMembers(base, chunk, outcomes, reads, budget.request);
                chunk.clear();
                chunkMembers = 0;
            }
            chunk.put(entry.getKey(), entry.getValue());
            chunkMembers += count;
        }
        fetchMembers(base, chunk, outcomes, reads, budget.request);
        return pending.size();
    }

    private void fetchMembers(String base, Map<Long, BitSet> pending, List<Map<String, Integer>> outcomes,
                              List<StreamingFastqReader.Record> reads, ScanBudget budget) {
        if (pending.isEmpty()) return;
        budget.check();
        List<Object> replies = redis.executePipelined((RedisCallback<Object>) c -> {
            for (long key : pending.keySet()) c.setCommands().sMembers(bytes(base + "variant:exact:m:" + key));
            return null;
        });
        if (replies.size() != pending.size()) throw new IllegalStateException("incomplete exact motif lookup");
        int pos = 0;
        for (BitSet readIndices : pending.values()) {
            Object reply = replies.get(pos++);
            if (!(reply instanceof Set<?> members)) throw new IllegalStateException("invalid exact motif lookup");
            if (members.size() > limits.bucketMembers())
                throw budget.fail(new InputLimitException("catalog motif fan-out limit exceeded"));
            for (Object item : members) {
                budget.check();
                String member = String.valueOf(item);
                if (member.length() < 2) {
                    throw new IllegalStateException("invalid stored allele mapping");
                }
                char kind = member.charAt(0);
                if (kind != 'R' && kind != 'A' && kind != 'r' && kind != 'a') {
                    throw new IllegalStateException("invalid stored allele mapping");
                }
                int allele = Character.toUpperCase(kind) == 'R' ? 1 : 2;
                String id = member.substring(1);
                String motif = null, reverse = null;
                if (Character.isLowerCase(kind)) {
                    int separator = member.indexOf(':', 1);
                    if (separator <= MOTIF_SIZE + 1 || separator > MAX_EDIT_LENGTH + 2 * FLANK + 1 ||
                            separator == member.length() - 1) {
                        throw new IllegalStateException("invalid stored extended allele mapping");
                    }
                    motif = member.substring(1, separator);
                    reverse = reverseComplement(motif);
                    id = member.substring(separator + 1);
                }
                for (int i = readIndices.nextSetBit(0); i >= 0; i = readIndices.nextSetBit(i + 1)) {
                    if (motif != null && !containsHighQuality(reads.get(i), motif, reverse)) continue;
                    outcomes.get(i).merge(id, allele, (a, b) -> a | b);
                }
            }
        }
    }

    private static boolean containsHighQuality(StreamingFastqReader.Record read, String motif, String reverse) {
        return containsHighQuality(read.sequence(), read.quality(), motif) ||
                (!motif.equals(reverse) && containsHighQuality(read.sequence(), read.quality(), reverse));
    }

    private static boolean containsHighQuality(String sequence, String quality, String motif) {
        for (int start = sequence.indexOf(motif); start >= 0; start = sequence.indexOf(motif, start + 1)) {
            int end = start + motif.length();
            int pos = start;
            while (pos < end && quality.charAt(pos) - 33 >= MIN_PHRED) pos++;
            if (pos == end) return true;
        }
        return false;
    }

    public ScreenResult scan(InputStream input, boolean usePresence) {
        if (!requestSlots.tryAcquire()) throw new CapacityExceededException("too many concurrent scans; retry later");
        try (PrincipalScanLease quota = PrincipalScanLease.acquireCurrent(redis, limits)) {
            ScanBudget budget = new ScanBudget(limits);
            return scanLimited(new DeadlineInputStream(input, budget::check), usePresence, budget);
        } finally {
            requestSlots.release();
        }
    }

    private ScreenResult scanLimited(InputStream input, boolean usePresence, ScanBudget budget) {
        String prefix = PREFIX;
        long start = System.nanoTime();
        String id = UUID.randomUUID().toString(), token = UUID.randomUUID().toString();
        DbVersionService.VersionSnapshot view = versions.acquireReadLease(prefix, id, token, READ_TTL);
        try (DbVersionService.ReadLeaseHeartbeat heartbeat =
                 versions.heartbeatReadLease(view, id, token, READ_TTL, Duration.ofSeconds(20))) {
            long indexed = Long.parseLong(Objects.requireNonNull(redis.opsForValue().get(view.dataPrefix() + "variant:count")));
            Map<String, String> slotMetadata = versions.getSlotMetadata(prefix, view.slot());
            BucketPresence presence = usePresence ? BucketPresence.decode(
                    redis.opsForValue().get(view.dataPrefix() + "variant:bucket-presence"),
                    slotMetadata.get("buildId")) : null;
            long reads = 0, eligible = 0, pairs = 0, lookups = 0;
            List<StreamingFastqReader.Record> batch = new ArrayList<>(scanBatchSize);
            Map<String, long[]> counts = new HashMap<>();
            Deque<CompletableFuture<BatchWork>> pending = new ArrayDeque<>();
            try {
                for (StreamingFastqReader.Record raw : new StreamingFastqReader(input, limits)) {
                    budget.check();
                    reads++;
                    if (raw.sequence().length() != raw.quality().length())
                        throw new IllegalArgumentException("FASTQ sequence/quality length mismatch at record " + reads);
                    String seq = raw.sequence().toUpperCase(Locale.ROOT);
                    if (seq.length() < MOTIF_SIZE) continue;
                    eligible++;
                    batch.add(new StreamingFastqReader.Record("", seq, raw.quality()));
                    if (batch.size() >= scanBatchSize) {
                        heartbeat.assertHeld();
                        pending.addLast(submitBatch(view.dataPrefix(), batch, presence, budget));
                        batch.clear();
                        if (pending.size() >= scanParallelism) {
                            BatchResult stats = mergeBatch(awaitBatch(pending.peekFirst(), budget), counts, budget);
                            pending.removeFirst();
                            pairs += stats.pairs();
                            lookups += stats.lookups();
                        }
                    }
                }
                if (!batch.isEmpty()) {
                    heartbeat.assertHeld();
                    pending.addLast(submitBatch(view.dataPrefix(), batch, presence, budget));
                }
                while (!pending.isEmpty()) {
                    BatchResult stats = mergeBatch(awaitBatch(pending.peekFirst(), budget), counts, budget);
                    pending.removeFirst();
                    pairs += stats.pairs();
                    lookups += stats.lookups();
                }
            } finally {
                if (!pending.isEmpty()) {
                    budget.fail(new OperationDeadlineExceededException());
                    while (!pending.isEmpty()) pending.removeFirst().handle((work, failure) -> null).join();
                }
            }
            budget.check();
            heartbeat.verifyHeld();
            List<VariantEvidence> evidence = counts.entrySet().stream()
                    .sorted(Map.Entry.comparingByKey())
                    .map(e -> {
                        long[] c = e.getValue();
                        String status = c[1] >= MIN_ALT_READS ? "ALT_EVIDENCE" :
                            (c[1] > 0 ? "BELOW_ALT_READ_THRESHOLD" : c[0] > 0 ?
                                    "REF_EVIDENCE_ONLY" : "AMBIGUOUS_EVIDENCE_ONLY");
                        return new VariantEvidence(e.getKey(), c[0], c[1], c[2], status);
                    }).toList();
            budget.check();
            return new ScreenResult(view.slot(), view.generation(), indexed, reads, eligible, pairs, lookups, presence != null,
                    presence == null ? 0 : presence.size, presence == null ? 0 : presence.hashes,
                    presence == null ? "disabled" : presence.format, elapsedMs(start), MIN_ALT_READS, MIN_PHRED, scanBatchSize, scanParallelism,
                    "Research-only read evidence for known variants; targets not listed are unobserved, not negative. No somatic classification or diagnosis.",
                    evidence);
        } finally {
            versions.releaseReadLease(view, id, token);
        }
    }

    private record BatchResult(long pairs, long lookups) {}
    private record BatchWork(BatchResult stats, Map<String, long[]> counts) {}

    private BatchWork computeBatch(String base, List<StreamingFastqReader.Record> reads,
                                   BucketPresence presence, ScanBudget budget) {
        budget.check();
        Map<String, long[]> local = new HashMap<>();
        return new BatchWork(verifyExactBatch(base, reads, local, presence, budget), local);
    }

    private CompletableFuture<BatchWork> submitBatch(String base, List<StreamingFastqReader.Record> reads,
                                                     BucketPresence presence, ScanBudget budget) {
        budget.check();
        if (scanExecutor == null) {
            return CompletableFuture.completedFuture(computeBatch(base, reads, presence, budget));
        }
        List<StreamingFastqReader.Record> snapshot = List.copyOf(reads);
        try {
            if (!scanSlots.tryAcquire(budget.remaining(), TimeUnit.NANOSECONDS))
                throw budget.fail(new OperationDeadlineExceededException());
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            throw budget.fail(new OperationDeadlineExceededException());
        }
        try {
            return CompletableFuture.supplyAsync(() -> {
                try {
                    return computeBatch(base, snapshot, presence, budget);
                } finally {
                    scanSlots.release();
                }
            }, scanExecutor);
        } catch (RuntimeException e) {
            scanSlots.release();
            throw e;
        }
    }

    private static BatchWork awaitBatch(CompletableFuture<BatchWork> future, ScanBudget budget) {
        try {
            return future.get(budget.remaining(), TimeUnit.NANOSECONDS);
        } catch (TimeoutException e) {
            throw budget.fail(new OperationDeadlineExceededException());
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            throw budget.fail(new OperationDeadlineExceededException());
        } catch (ExecutionException e) {
            if (e.getCause() instanceof RuntimeException cause) throw budget.fail(cause);
            throw new IllegalStateException("scan worker failed", e.getCause());
        }
    }

    private BatchResult mergeBatch(BatchWork work, Map<String, long[]> counts, ScanBudget budget) {
        budget.check();
        for (Map.Entry<String, long[]> entry : work.counts().entrySet()) {
            if (!counts.containsKey(entry.getKey()) && counts.size() >= limits.evidence())
                throw budget.fail(new InputLimitException("scan evidence limit exceeded"));
            long[] current = counts.computeIfAbsent(entry.getKey(), ignored -> new long[3]);
            long[] delta = entry.getValue();
            for (int i = 0; i < 3; i++) current[i] += delta[i];
        }
        return work.stats();
    }

    static final class BucketPresence {
        static final int MIN_SIZE = 1 << 20;
        static final int MIN_ACCEPTED_SIZE = MIN_SIZE;
        static final int MAX_SIZE = 1 << 27;
        static final int HASHES = 3;
        static final double TARGET_FPR = 0.005;
        private final int size, hashes;
        private final long expectedKeys;
        private final String format;
        private final BitSet bits;

        private BucketPresence(int size, int hashes, long expectedKeys, String format, BitSet bits) {
            this.size = size;
            this.hashes = hashes;
            this.expectedKeys = expectedKeys;
            this.format = format;
            this.bits = bits;
        }

        int sizeBits() { return size; }
        int hashCount() { return hashes; }
        long expectedKeys() { return expectedKeys; }
        double estimatedFpr() {
            return idealFpr(expectedKeys, size, hashes);
        }

        private static double idealFpr(long keys, int size, int hashes) {
            return Math.pow(-Math.expm1(-((double) hashes * keys) / size), hashes);
        }

        static long upperBound(long targets) {
            if (targets <= 0) return 0;
            try { return Math.multiplyExact(targets, 2L); }
            catch (ArithmeticException overflow) { return Long.MAX_VALUE; }
        }

        static BucketPresence forExpectedKeys(long keys) {
            int required = sizeForExpectedKeys(keys);
            return required == 0 ? null :
                    new BucketPresence(required, HASHES, keys, "v3", new BitSet(required));
        }

        private static int sizeForExpectedKeys(long keys) {
            if (keys <= 0) return 0;
            double required = -((double) HASHES * keys) / Math.log1p(-Math.pow(TARGET_FPR, 1.0 / HASHES));
            if (!Double.isFinite(required) || required > MAX_SIZE) return 0;
            int result = MIN_SIZE;
            while (result < required) result <<= 1;
            return result;
        }

        void add(long key) {
            long x = mix(key);
            for (int i = 0; i < hashes; i++) bits.set(position(x, i));
        }

        boolean mightContain(long key) {
            long x = mix(key);
            for (int i = 0; i < hashes; i++) if (!bits.get(position(x, i))) return false;
            return true;
        }

        private int position(long x, int i) {
            return (int) mix(x + i * 0x9e3779b97f4a7c15L) & (size - 1);
        }

        private static long mix(long x) {
            x ^= x >>> 33;
            x *= 0xff51afd7ed558ccdL;
            x ^= x >>> 33;
            x *= 0xc4ceb9fe1a85ec53L;
            return x ^ (x >>> 33);
        }

        String encode(String buildId) {
            if (!format.equals("v3") || buildId == null || buildId.isBlank() || buildId.contains(":"))
                throw new IllegalArgumentException("invalid filter build ID");
            byte[] data = bits.toByteArray();
            String header = format + ":" + size + ":" + hashes + ":" + expectedKeys + ":" + buildId;
            return header + ":" + checksum(header, data) + ":" + Base64.getEncoder().encodeToString(data);
        }

        static BucketPresence decode(String value, String expectedBuildId) {
            if (value == null || value.length() > (long) MAX_SIZE / 8 * 4 / 3 + 1024) return null;
            try {
                String[] fields = value.split(":", 7);
                if (fields.length != 7 || !fields[0].equals("v3") ||
                        expectedBuildId == null || !fields[4].equals(expectedBuildId)) return null;
                int size = Integer.parseInt(fields[1]), hashes = Integer.parseInt(fields[2]);
                long keys = Long.parseLong(fields[3]);
                if (hashes != HASHES || size < MIN_ACCEPTED_SIZE || size > MAX_SIZE ||
                        (size & (size - 1)) != 0 || keys <= 0 ||
                        idealFpr(keys, size, hashes) > TARGET_FPR) return null;
                String header = String.join(":", Arrays.copyOf(fields, 5));
                byte[] data = Base64.getDecoder().decode(fields[6]);
                if (data.length == 0 || data.length > size / 8 || !fields[5].equals(checksum(header, data))) return null;
                BitSet bits = BitSet.valueOf(data);
                return bits.isEmpty() ? null : new BucketPresence(size, hashes, keys, fields[0], bits);
            } catch (RuntimeException badFilter) { return null; }
        }

        private static String checksum(String header, byte[] data) {
            try {
                var md = java.security.MessageDigest.getInstance("SHA-256");
                md.update(header.getBytes(StandardCharsets.UTF_8));
                return HexFormat.of().formatHex(md.digest(data));
            } catch (java.security.NoSuchAlgorithmException impossible) {
                throw new IllegalStateException(impossible);
            }
        }
    }

    private static byte[] bytes(String s) { return s.getBytes(StandardCharsets.UTF_8); }
    private static long elapsedMs(long start) { return (System.nanoTime() - start) / 1_000_000; }
}
