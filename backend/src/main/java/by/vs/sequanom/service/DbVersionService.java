package by.vs.sequanom.service;

import by.vs.sequanom.exception.DatabaseVersionInUseException;
import by.vs.sequanom.exception.DatabaseVersionNotReadyException;
import by.vs.sequanom.exception.InputLimitException;
import by.vs.sequanom.exception.LockOwnershipLostException;
import by.vs.sequanom.exception.ResourceLockedException;
import lombok.extern.slf4j.Slf4j;
import org.springframework.beans.factory.annotation.Qualifier;
import org.springframework.data.redis.core.Cursor;
import org.springframework.data.redis.core.ScanOptions;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.data.redis.core.script.DefaultRedisScript;
import org.springframework.stereotype.Service;

import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;

@Slf4j
@Service
public class DbVersionService {

    public static final String BLUE = "blue";
    public static final String GREEN = "green";

    private static final Duration BUILD_LOCK_TTL = Duration.ofHours(4);
    private static final Duration MAINTENANCE_LOCK_TTL = Duration.ofHours(4);
    private static final int DELETE_BATCH_SIZE = 500;

    private static final DefaultRedisScript<Long> INITIALIZE_ACTIVE_SCRIPT = script("""
            if redis.call('EXISTS', KEYS[2]) == 1 or redis.call('EXISTS', KEYS[3]) == 1 then return -1 end
            if redis.call('SET', KEYS[1], ARGV[1], 'NX') then return 1 end
            return 0
            """);

    private static final DefaultRedisScript<Long> ACQUIRE_BUILD_SCRIPT = script("""
            if redis.call('EXISTS', KEYS[2]) == 1 then return 0 end
            if redis.call('SET', KEYS[1], ARGV[1], 'NX', 'PX', ARGV[2]) then return 1 end
            return 0
            """);

    private static final DefaultRedisScript<Long> ACQUIRE_MAINTENANCE_SCRIPT = script("""
            local buildOwner = redis.call('GET', KEYS[2])
            if ARGV[3] == '' then
              if buildOwner then return 0 end
            else
              if buildOwner ~= ARGV[3] then return 0 end
            end
            if redis.call('SET', KEYS[1], ARGV[1], 'NX', 'PX', ARGV[2]) then return 1 end
            return 0
            """);

    private static final DefaultRedisScript<Long> SWITCH_SCRIPT = script("""
            local active = redis.call('GET', KEYS[1])
            local generation = tonumber(redis.call('GET', KEYS[3]) or '0')
            if redis.call('EXISTS', KEYS[4]) == 1 then return -3 end
            if redis.call('EXISTS', KEYS[5]) == 1 then return -6 end
            if active ~= ARGV[1] then return -1 end
            if generation ~= tonumber(ARGV[3]) then return -2 end
            if ARGV[1] == ARGV[2] then return -4 end
            if redis.call('GET', KEYS[2]) ~= 'READY' then return -5 end
            redis.call('SET', KEYS[1], ARGV[2])
            local nextGeneration = redis.call('INCR', KEYS[3])
            return nextGeneration
            """);

    private static final DefaultRedisScript<Long> ACQUIRE_READER_SCRIPT = script("""
            if redis.call('GET', KEYS[2]) ~= ARGV[1] then return -1 end
            local generation = tonumber(redis.call('GET', KEYS[3]) or '0')
            if generation ~= tonumber(ARGV[2]) then return -2 end
            local maintenanceOwner = redis.call('GET', KEYS[1])
            if maintenanceOwner then
              local maintainedSlot = string.match(maintenanceOwner, '^([a-z]+):')
              if (maintainedSlot ~= 'blue' and maintainedSlot ~= 'green') or maintainedSlot == ARGV[1] then
                return 0
              end
            end
            if redis.call('GET', KEYS[5]) ~= 'READY' then return -3 end
            if redis.call('SET', KEYS[4], ARGV[3], 'NX', 'PX', ARGV[4]) then return 1 end
            return 0
            """);

    private static final DefaultRedisScript<Long> INVALIDATE_SLOT_SCRIPT = script("""
            if redis.call('GET', KEYS[1]) ~= ARGV[1] then return -1 end
            return redis.call('DEL', KEYS[2], KEYS[3])
            """);

    private static final DefaultRedisScript<Long> DELETE_BATCH_SCRIPT = script("""
            if redis.call('GET', KEYS[1]) ~= ARGV[1] then return -1 end
            local batch = {}
            for i = 2, #KEYS do batch[#batch + 1] = KEYS[i] end
            if #batch == 0 then return 0 end
            return redis.call('DEL', unpack(batch))
            """);

    private static final DefaultRedisScript<Long> COMPARE_RENEW_SCRIPT = script("""
            if redis.call('GET', KEYS[1]) ~= ARGV[1] then return 0 end
            return redis.call('PEXPIRE', KEYS[1], ARGV[2])
            """);

    private static final DefaultRedisScript<Long> COMPARE_DELETE_SCRIPT = script("""
            if redis.call('GET', KEYS[1]) == ARGV[1] then
              return redis.call('DEL', KEYS[1])
            end
            return 0
            """);

    private static final DefaultRedisScript<Long> BEGIN_BUILD_SCRIPT = script("""
            if redis.call('GET', KEYS[1]) ~= ARGV[1] then return 0 end
            if redis.call('GET', KEYS[4]) == ARGV[3] or redis.call('EXISTS', KEYS[5]) == 1 then return 0 end
            redis.call('DEL', KEYS[2])
            redis.call('HSET', KEYS[3], 'status', 'BUILDING', 'buildId', ARGV[1], 'startedAt', ARGV[2])
            return 1
            """);

    private static final String BUILD_FENCE = """
            if redis.call('GET', KEYS[1]) ~= ARGV[1] then return -1 end
            if redis.call('HGET', KEYS[2], 'buildId') ~= ARGV[1] then return -1 end
            if redis.call('HGET', KEYS[2], 'status') ~= 'BUILDING' then return -1 end
            if redis.call('GET', KEYS[3]) == ARGV[2] then return -1 end
            if redis.call('EXISTS', KEYS[4]) == 1 then return -1 end
            """;

    private static final DefaultRedisScript<Long> WRITE_CATALOG_BATCH_SCRIPT = script(BUILD_FENCE + """
            local count = tonumber(ARGV[3])
            local maxFanout = tonumber(ARGV[4])
            local pos = 5
            for i = 1, count do
              if redis.call('HEXISTS', KEYS[5], ARGV[pos]) == 1 then return -2 end
              pos = pos + 2
            end
            local motifStart = pos
            for k = 6, #KEYS do
              local members = tonumber(ARGV[pos])
              if redis.call('SCARD', KEYS[k]) + members > maxFanout then return -3 end
              pos = pos + members + 1
            end
            pos = 5
            for i = 1, count do
              redis.call('HSET', KEYS[5], ARGV[pos], ARGV[pos + 1])
              pos = pos + 2
            end
            pos = motifStart
            for k = 6, #KEYS do
              local members = tonumber(ARGV[pos])
              local values = {}
              for j = 1, members do values[#values + 1] = ARGV[pos + j] end
              redis.call('SADD', KEYS[k], unpack(values))
              pos = pos + members + 1
            end
            return 1
            """);

    private static final DefaultRedisScript<Long> WRITE_CATALOG_VALUE_SCRIPT = script(BUILD_FENCE + """
            redis.call('SET', KEYS[5], ARGV[3])
            return 1
            """);

    private static final DefaultRedisScript<Long> COMPLETE_BUILD_SCRIPT = script("""
            if redis.call('GET', KEYS[1]) ~= ARGV[1] then return 0 end
            if redis.call('HGET', KEYS[3], 'buildId') ~= ARGV[1] then return 0 end
            if redis.call('HGET', KEYS[3], 'status') ~= 'BUILDING' then return 0 end
            if redis.call('GET', KEYS[4]) == ARGV[3] or redis.call('EXISTS', KEYS[5]) == 1 then return 0 end
            redis.call('HSET', KEYS[3],
              'status', 'READY', 'buildId', ARGV[1],
              'kmerSize', '31', 'indexFormat', '3', 'completedAt', ARGV[2])
            redis.call('SET', KEYS[2], 'READY')
            return 1
            """);

    private static final DefaultRedisScript<Long> SET_ACTIVE_BOOTSTRAP_SCRIPT = script("""
            if redis.call('EXISTS', KEYS[3]) == 1 or redis.call('EXISTS', KEYS[4]) == 1 then return -1 end
            redis.call('SET', KEYS[1], ARGV[1])
            return redis.call('INCR', KEYS[2])
            """);

    private static final DefaultRedisScript<Long> ACTIVATE_BUILT_SCRIPT = script("""
            if redis.call('GET', KEYS[1]) ~= ARGV[1] then return -1 end
            if redis.call('EXISTS', KEYS[3]) == 1 then return -2 end
            if redis.call('GET', KEYS[2]) ~= 'READY' then return -3 end
            if redis.call('HGET', KEYS[6], 'buildId') ~= ARGV[1] then return -1 end
            if redis.call('HGET', KEYS[6], 'status') ~= 'READY' then return -3 end
            if redis.call('GET', KEYS[4]) == ARGV[2] then return -1 end
            redis.call('SET', KEYS[4], ARGV[2])
            return redis.call('INCR', KEYS[5])
            """);

    private static final DefaultRedisScript<Long> FAIL_BUILD_SCRIPT = script("""
            if redis.call('GET', KEYS[1]) ~= ARGV[1] then return 0 end
            if redis.call('HGET', KEYS[3], 'buildId') ~= ARGV[1] then return 0 end
            if redis.call('GET', KEYS[4]) == ARGV[3] then return 0 end
            redis.call('HSET', KEYS[3], 'status', 'FAILED', 'buildId', ARGV[1], 'failedAt', ARGV[2])
            redis.call('SET', KEYS[2], 'FAILED')
            redis.call('DEL', KEYS[1])
            return 1
            """);

    private final StringRedisTemplate geneRedis;
    private final CatalogPrefixService catalogPrefixService;

    public DbVersionService(@Qualifier("geneRedisTemplate") StringRedisTemplate geneRedis,
                            CatalogPrefixService catalogPrefixService) {
        this.geneRedis = geneRedis;
        this.catalogPrefixService = catalogPrefixService;
    }

    private static DefaultRedisScript<Long> script(String source) {
        DefaultRedisScript<Long> script = new DefaultRedisScript<>();
        script.setScriptText(source);
        script.setResultType(Long.class);
        return script;
    }

    private static void validateSlot(String slot) {
        if (!BLUE.equals(slot) && !GREEN.equals(slot)) {
            throw new IllegalArgumentException("slot must be blue|green");
        }
    }

    private static String activeKey(String prefix) { return "db:" + prefix + ":active"; }
    private static String generationKey(String prefix) { return "db:" + prefix + ":generation"; }
    private static String buildLockKey(String prefix) { return "db:" + prefix + ":build-lock"; }

    private static String maintenanceLockKey(String prefix) { return "db:" + prefix + ":maintenance-lock"; }
    private static String readyKey(String prefix, String slot) { return "db:" + prefix + ":" + slot + ":ready"; }
    private static String metadataKey(String prefix, String slot) { return "db:" + prefix + ":" + slot + ":metadata"; }
    private static String readersPattern(String prefix, String slot) { return "db:" + prefix + ":readers:" + slot + ":*"; }
    private static String readerKey(String prefix, String slot, String sessionId) {
        return "db:" + prefix + ":readers:" + slot + ":" + sessionId;
    }

    public String getActiveSlot(String prefix) { return snapshot(prefix).slot(); }

    public String refreshActiveSlot(String prefix) {
        catalogPrefixService.requirePrefix(prefix);
        String active = geneRedis.opsForValue().get(activeKey(prefix));
        if (active == null) {
            Long initialized = geneRedis.execute(INITIALIZE_ACTIVE_SCRIPT,
                    List.of(activeKey(prefix), maintenanceLockKey(prefix), buildLockKey(prefix)), BLUE);
            if (Long.valueOf(-1L).equals(initialized)) {
                throw new ResourceLockedException("database index is being initialized or maintained");
            }
            active = geneRedis.opsForValue().get(activeKey(prefix));
        }
        validateSlot(active);
        return active;
    }

    public VersionSnapshot snapshot(String prefix) {
        catalogPrefixService.requirePrefix(prefix);
        String active = refreshActiveSlot(prefix);
        String rawGeneration = geneRedis.opsForValue().get(generationKey(prefix));
        long generation = rawGeneration == null ? 0L : Long.parseLong(rawGeneration);
        return new VersionSnapshot(prefix, active, generation, dataPrefix(prefix, active));
    }

    public static String dataPrefix(String prefix, String slot) {
        validateSlot(slot);
        return prefix + ":" + slot + ":";
    }

    public String activeDataPrefix(String prefix) { return snapshot(prefix).dataPrefix(); }
    public String activeDataPrefix(VersionSnapshot snapshot) { return snapshot.dataPrefix(); }
    public String getInactiveSlot(String prefix) { return BLUE.equals(getActiveSlot(prefix)) ? GREEN : BLUE; }
    public String inactiveDataPrefix(String prefix) { return dataPrefix(prefix, getInactiveSlot(prefix)); }

    public String acquireBuild(String prefix, String buildId) {
        return acquireBuild(prefix, buildId, null);
    }

    public String acquireBuild(String prefix, String buildId, String targetSlot) {
        catalogPrefixService.requirePrefix(prefix);
        if (buildId == null || buildId.isBlank()) throw new IllegalArgumentException("buildId is required");
        Long acquired = geneRedis.execute(ACQUIRE_BUILD_SCRIPT,
                List.of(buildLockKey(prefix), maintenanceLockKey(prefix)),
                buildId, String.valueOf(BUILD_LOCK_TTL.toMillis()));
        if (!Long.valueOf(1L).equals(acquired)) throw new ResourceLockedException("database index is already being updated or under maintenance");
        try {
            String active = geneRedis.opsForValue().get(activeKey(prefix));
            if (active != null) validateSlot(active);
            String target = active == null ? (targetSlot == null ? BLUE : targetSlot)
                    : (BLUE.equals(active) ? GREEN : BLUE);
            validateSlot(target);
            if (active != null && target.equals(active)) {
                throw new IllegalStateException("cannot build into the active database slot");
            }
            return target;
        } catch (RuntimeException e) {
            releaseBuild(prefix, buildId);
            throw e;
        }
    }

    public void acquireBootstrapBuild(String prefix, String slot, String buildId) {
        catalogPrefixService.requirePrefix(prefix);
        validateSlot(slot);
        if (buildId == null || buildId.isBlank()) throw new IllegalArgumentException("buildId is required");
        Long acquired = geneRedis.execute(ACQUIRE_BUILD_SCRIPT,
                List.of(buildLockKey(prefix), maintenanceLockKey(prefix)),
                buildId, String.valueOf(BUILD_LOCK_TTL.toMillis()));
        if (!Long.valueOf(1L).equals(acquired)) throw new ResourceLockedException("database index is already being updated or under maintenance");
    }

    public boolean renewBuild(String prefix, String buildId, Duration ttl) {
        return Long.valueOf(1L).equals(geneRedis.execute(COMPARE_RENEW_SCRIPT,
                List.of(buildLockKey(prefix)), buildId, String.valueOf(ttl.toMillis())));
    }

    public void releaseBuild(String prefix, String buildId) {
        try {
            geneRedis.execute(COMPARE_DELETE_SCRIPT, List.of(buildLockKey(prefix)), buildId);
        } catch (Exception e) {
            log.warn("could not release build lock for {}; it will expire by TTL", prefix, e);
        }
    }

    public void beginBuild(String prefix, String slot, String buildId) {
        validateSlot(slot);
        Long result = geneRedis.execute(BEGIN_BUILD_SCRIPT,
                List.of(buildLockKey(prefix), readyKey(prefix, slot), metadataKey(prefix, slot),
                        activeKey(prefix), maintenanceLockKey(prefix)),
                buildId, String.valueOf(System.currentTimeMillis()), slot);
        if (!Long.valueOf(1L).equals(result)) throw new LockOwnershipLostException("database build lock was lost before build start");
    }

    private List<String> catalogFenceKeys(String prefix, String slot) {
        catalogPrefixService.requirePrefix(prefix);
        validateSlot(slot);
        return new ArrayList<>(List.of(buildLockKey(prefix), metadataKey(prefix, slot),
                activeKey(prefix), maintenanceLockKey(prefix)));
    }

    public void writeCatalogBatch(String prefix, String slot, String buildId, Map<String, String> ids,
                                  Map<Long, Set<String>> motifs, int maxFanout) {
        if (ids.isEmpty() || motifs.isEmpty() || maxFanout < 1) throw new IllegalArgumentException("invalid catalog batch");
        List<String> keys = catalogFenceKeys(prefix, slot);
        String base = dataPrefix(prefix, slot);
        keys.add(base + "variant:ids");
        List<String> args = new ArrayList<>();
        args.add(buildId);
        args.add(slot);
        args.add(Integer.toString(ids.size()));
        args.add(Integer.toString(maxFanout));
        for (Map.Entry<String, String> entry : ids.entrySet()) {
            args.add(entry.getKey());
            args.add(entry.getValue());
        }
        for (Map.Entry<Long, Set<String>> entry : motifs.entrySet()) {
            if (entry.getValue().isEmpty()) throw new IllegalArgumentException("empty motif mapping");
            keys.add(base + "variant:exact:m:" + entry.getKey());
            args.add(Integer.toString(entry.getValue().size()));
            args.addAll(entry.getValue());
        }
        Long result = geneRedis.execute(WRITE_CATALOG_BATCH_SCRIPT, keys, args.toArray());
        if (Long.valueOf(-2L).equals(result)) throw new IllegalArgumentException("duplicate target ID");
        if (Long.valueOf(-3L).equals(result)) throw new InputLimitException("catalog motif exceeds " + maxFanout + " allele mappings");
        if (!Long.valueOf(1L).equals(result)) throw new LockOwnershipLostException("catalog build lease lost before batch write");
    }

    public void writeCatalogValue(String prefix, String slot, String buildId, String suffix, String value) {
        if (!"variant:count".equals(suffix) && !"variant:bucket-presence".equals(suffix)) {
            throw new IllegalArgumentException("invalid catalog metadata key");
        }
        List<String> keys = catalogFenceKeys(prefix, slot);
        keys.add(dataPrefix(prefix, slot) + suffix);
        Long result = geneRedis.execute(WRITE_CATALOG_VALUE_SCRIPT, keys, buildId, slot, value);
        if (!Long.valueOf(1L).equals(result)) throw new LockOwnershipLostException("catalog build lease lost before metadata write");
    }

    public void completeBuild(String prefix, String slot, String buildId) {
        validateSlot(slot);
        Long result = geneRedis.execute(COMPLETE_BUILD_SCRIPT,
                List.of(buildLockKey(prefix), readyKey(prefix, slot), metadataKey(prefix, slot),
                        activeKey(prefix), maintenanceLockKey(prefix)),
                buildId, String.valueOf(System.currentTimeMillis()), slot);
        if (!Long.valueOf(1L).equals(result)) throw new LockOwnershipLostException("cannot complete build: build lock was lost");
    }

    public long activateBuiltSlot(String prefix, String slot, String buildId) {
        catalogPrefixService.requirePrefix(prefix);
        validateSlot(slot);
        Long result = geneRedis.execute(ACTIVATE_BUILT_SCRIPT,
                List.of(buildLockKey(prefix), readyKey(prefix, slot), maintenanceLockKey(prefix),
                        activeKey(prefix), generationKey(prefix), metadataKey(prefix, slot)), buildId, slot);
        if (result == null || result < 0) {
            if (Long.valueOf(-3L).equals(result)) throw new DatabaseVersionNotReadyException("built database slot is not READY");
            if (Long.valueOf(-2L).equals(result)) throw new ResourceLockedException("database slot is under maintenance");
            throw new LockOwnershipLostException("cannot activate built slot: build lock was lost");
        }
        return result;
    }

    public void failBuild(String prefix, String slot, String buildId) {
        if (slot == null) { releaseBuild(prefix, buildId); return; }
        try {
            geneRedis.execute(FAIL_BUILD_SCRIPT,
                    List.of(buildLockKey(prefix), readyKey(prefix, slot), metadataKey(prefix, slot), activeKey(prefix)),
                    buildId, String.valueOf(System.currentTimeMillis()), slot);
        } catch (Exception e) {
            log.warn("could not mark failed build for {}; slot remains non-READY and build lock expires by TTL", prefix, e);
        }
    }

    public boolean isReady(String prefix, String slot) {
        validateSlot(slot);
        return "READY".equals(geneRedis.opsForValue().get(readyKey(prefix, slot)));
    }

    public Map<String, String> getSlotMetadata(String prefix, String slot) {
        validateSlot(slot);
        Map<Object, Object> raw = geneRedis.opsForHash().entries(metadataKey(prefix, slot));
        if (raw == null || raw.isEmpty()) return Map.of();
        java.util.HashMap<String, String> result = new java.util.HashMap<>();
        raw.forEach((key, value) -> result.put(String.valueOf(key), String.valueOf(value)));
        return Map.copyOf(result);
    }

    public void invalidateSlotReadiness(String prefix, String slot) {
        validateSlot(slot);
        String owner = slot + ":" + UUID.randomUUID();
        Long acquired = geneRedis.execute(ACQUIRE_MAINTENANCE_SCRIPT,
                List.of(maintenanceLockKey(prefix), buildLockKey(prefix)),
                owner, String.valueOf(MAINTENANCE_LOCK_TTL.toMillis()), "");
        if (!Long.valueOf(1L).equals(acquired)) throw new ResourceLockedException("database slot is under maintenance");
        try {
            if (hasReaders(prefix, slot)) {
                throw new DatabaseVersionInUseException("cannot rewrite bootstrap slot while analysis sessions still use it");
            }
            invalidateSlotMetadata(prefix, slot, owner);
        } finally {
            try {
                geneRedis.execute(COMPARE_DELETE_SCRIPT, List.of(maintenanceLockKey(prefix)), owner);
            } catch (Exception e) {
                log.warn("could not release bootstrap readiness lock for {}; it will expire by TTL", prefix, e);
            }
        }
    }

    public VersionSnapshot acquireReadLease(String prefix, String sessionId, String leaseToken, Duration ttl) {

        for (int attempt = 0; attempt < 4; attempt++) {
            VersionSnapshot snapshot = snapshot(prefix);
            Long result = geneRedis.execute(ACQUIRE_READER_SCRIPT,
                    List.of(maintenanceLockKey(prefix), activeKey(prefix), generationKey(prefix),
                            readerKey(prefix, snapshot.slot(), sessionId), readyKey(prefix, snapshot.slot())),
                    snapshot.slot(), String.valueOf(snapshot.generation()), leaseToken,
                    String.valueOf(ttl.toMillis()));
            if (Long.valueOf(1L).equals(result)) return snapshot;
            if (Long.valueOf(-1L).equals(result) || Long.valueOf(-2L).equals(result)) continue;
            if (Long.valueOf(-3L).equals(result)) {
                throw new DatabaseVersionNotReadyException("active database slot is not READY");
            }
            throw new ResourceLockedException("database version is under maintenance; retry the request");
        }
        throw new ResourceLockedException("database version changed repeatedly while opening analysis session; retry the request");
    }

    public boolean renewReadLease(VersionSnapshot snapshot, String sessionId, String token, Duration ttl) {
        return Long.valueOf(1L).equals(geneRedis.execute(COMPARE_RENEW_SCRIPT,
                List.of(readerKey(snapshot.prefix(), snapshot.slot(), sessionId)),
                token, String.valueOf(ttl.toMillis())));
    }

    public void releaseReadLease(VersionSnapshot snapshot, String sessionId, String token) {
        try {
            geneRedis.execute(COMPARE_DELETE_SCRIPT,
                    List.of(readerKey(snapshot.prefix(), snapshot.slot(), sessionId)), token);
        } catch (Exception e) {
            log.warn("could not release reader lease for session {}; it will expire by TTL", sessionId, e);
        }
    }

    public ReadLeaseHeartbeat heartbeatReadLease(VersionSnapshot snapshot, String sessionId,
                                                   String token, Duration ttl, Duration interval) {
        return new ReadLeaseHeartbeat(snapshot, sessionId, token, ttl, interval);
    }

    public final class ReadLeaseHeartbeat implements AutoCloseable {
        private final AtomicBoolean lost = new AtomicBoolean(false);
        private final ScheduledExecutorService scheduler;

        private final VersionSnapshot snapshot;
        private final String sessionId;
        private final String token;
        private final Duration ttl;

        private ReadLeaseHeartbeat(VersionSnapshot snapshot, String sessionId, String token,
                                   Duration ttl, Duration interval) {
            this.snapshot = snapshot;
            this.sessionId = sessionId;
            this.token = token;
            this.ttl = ttl;
            scheduler = Executors.newSingleThreadScheduledExecutor(r -> {
                Thread t = new Thread(r, "db-reader-lease-heartbeat");
                t.setDaemon(true);
                return t;
            });
            long delay = Math.max(1000L, interval.toMillis());
            scheduler.scheduleAtFixedRate(() -> {
                try {
                    if (!renewReadLease(snapshot, sessionId, token, ttl)) lost.set(true);
                } catch (Exception e) {
                    lost.set(true);
                }
            }, delay, delay, TimeUnit.MILLISECONDS);
        }

        public void assertHeld() {
            if (lost.get()) throw new LockOwnershipLostException("database reader lease was lost during analysis");
        }

        public void verifyHeld() {
            assertHeld();
            if (!renewReadLease(snapshot, sessionId, token, ttl)) lost.set(true);
            assertHeld();
        }

        @Override public void close() { scheduler.shutdownNow(); }
    }

    public String switchActive(String prefix) {
        VersionSnapshot current = snapshot(prefix);
        String target = BLUE.equals(current.slot()) ? GREEN : BLUE;
        switchActive(prefix, current.slot(), target, current.generation());
        return target;
    }

    public long switchActive(String prefix, String expectedSlot, String targetSlot, long expectedGeneration) {
        catalogPrefixService.requirePrefix(prefix);
        validateSlot(expectedSlot);
        validateSlot(targetSlot);
        Long result = geneRedis.execute(SWITCH_SCRIPT,
                List.of(activeKey(prefix), readyKey(prefix, targetSlot), generationKey(prefix),
                        maintenanceLockKey(prefix), buildLockKey(prefix)),
                expectedSlot, targetSlot, String.valueOf(expectedGeneration));
        if (result == null || result < 0) {
            if (Long.valueOf(-5L).equals(result)) throw new DatabaseVersionNotReadyException("target database slot is not READY");
            if (Long.valueOf(-3L).equals(result)) throw new ResourceLockedException("database slot is under maintenance");
            if (Long.valueOf(-6L).equals(result)) throw new ResourceLockedException("database index is being updated");
            throw new ResourceLockedException("database active version changed; refresh status and retry");
        }
        return result;
    }

    public void setActiveSlot(String prefix, String slot) {
        catalogPrefixService.requirePrefix(prefix);
        validateSlot(slot);
        Long result = geneRedis.execute(SET_ACTIVE_BOOTSTRAP_SCRIPT,
                List.of(activeKey(prefix), generationKey(prefix), maintenanceLockKey(prefix), buildLockKey(prefix)), slot);
        if (result == null || result < 0) {
            throw new ResourceLockedException("cannot change active slot while database is being built or maintained");
        }
    }

    public long activateReadySlot(String prefix, String slot) {
        validateSlot(slot);
        VersionSnapshot current = snapshot(prefix);
        if (current.slot().equals(slot)) {
            if (!isReady(prefix, slot)) throw new DatabaseVersionNotReadyException("active database slot is not READY");
            return current.generation();
        }
        if (!isReady(prefix, slot)) throw new DatabaseVersionNotReadyException("target database slot is not READY");
        return switchActive(prefix, current.slot(), slot, current.generation());
    }

    public long clearSlot(String prefix, String slot) { return clearSlotInternal(prefix, slot, null, false); }

    public long clearSlotForBuild(String prefix, String slot, String buildId) {
        if (!buildId.equals(geneRedis.opsForValue().get(buildLockKey(prefix)))) {
            throw new LockOwnershipLostException("database build lock was lost before slot cleanup");
        }
        return clearSlotInternal(prefix, slot, buildId, false);
    }

    public long clearSlotForBootstrap(String prefix, String slot, String buildId) {
        if (!buildId.equals(geneRedis.opsForValue().get(buildLockKey(prefix)))) {
            throw new LockOwnershipLostException("bootstrap build lock was lost before slot cleanup");
        }
        return clearSlotInternal(prefix, slot, buildId, true);
    }

    private long clearSlotInternal(String prefix, String slot, String buildId, boolean allowActiveSlot) {
        catalogPrefixService.requirePrefix(prefix);
        validateSlot(slot);
        String active = geneRedis.opsForValue().get(activeKey(prefix));
        if (!allowActiveSlot && slot.equals(active)) throw new DatabaseVersionInUseException("cannot clear the active database slot");
        String currentBuild = geneRedis.opsForValue().get(buildLockKey(prefix));
        if (currentBuild != null && !currentBuild.equals(buildId)) {
            throw new ResourceLockedException("database index is being updated");
        }
        String owner = slot + ":" + UUID.randomUUID();
        Long acquired = geneRedis.execute(ACQUIRE_MAINTENANCE_SCRIPT,
                List.of(maintenanceLockKey(prefix), buildLockKey(prefix)),
                owner, String.valueOf(MAINTENANCE_LOCK_TTL.toMillis()), buildId == null ? "" : buildId);
        if (!Long.valueOf(1L).equals(acquired)) throw new ResourceLockedException("database slot is already under maintenance or being built");
        MaintenanceHeartbeat heartbeat = new MaintenanceHeartbeat(prefix, owner);
        try {
            String activeAfterLock = geneRedis.opsForValue().get(activeKey(prefix));
            if (!allowActiveSlot && slot.equals(activeAfterLock)) throw new DatabaseVersionInUseException("cannot clear the active database slot");
            if (hasReaders(prefix, slot)) throw new DatabaseVersionInUseException("database slot is still used by active analysis sessions");
            heartbeat.assertHeld();
            invalidateSlotMetadata(prefix, slot, owner);
            long deleted = deleteSlotKeys(prefix, slot, owner);
            heartbeat.assertHeld();
            return deleted;
        } finally {
            heartbeat.close();
            try {
                geneRedis.execute(COMPARE_DELETE_SCRIPT, List.of(maintenanceLockKey(prefix)), owner);
            } catch (Exception e) {
                log.warn("could not release maintenance lock for {}; it will expire by TTL", prefix, e);
            }
        }
    }

    private boolean hasReaders(String prefix, String slot) {
        ScanOptions options = ScanOptions.scanOptions().match(readersPattern(prefix, slot)).count(500).build();
        try (Cursor<String> cursor = geneRedis.scan(options)) {
            return cursor.hasNext();
        }
    }

    private long deleteSlotKeys(String prefix, String slot, String maintenanceOwner) {
        long deleted = 0;
        ScanOptions options = ScanOptions.scanOptions().match(prefix + ":" + slot + ":*").count(1000).build();
        try (Cursor<String> cursor = geneRedis.scan(options)) {
            List<String> batch = new ArrayList<>(DELETE_BATCH_SIZE);
            while (cursor.hasNext()) {
                batch.add(cursor.next());
                if (batch.size() >= DELETE_BATCH_SIZE) {
                    renewMaintenance(prefix, maintenanceOwner);
                    deleted += deleteBatch(prefix, maintenanceOwner, batch);
                    batch.clear();
                }
            }
            if (!batch.isEmpty()) {
                renewMaintenance(prefix, maintenanceOwner);
                deleted += deleteBatch(prefix, maintenanceOwner, batch);
            }
        }
        renewMaintenance(prefix, maintenanceOwner);
        return deleted;
    }

    private void invalidateSlotMetadata(String prefix, String slot, String owner) {
        Long result = geneRedis.execute(INVALIDATE_SLOT_SCRIPT,
                List.of(maintenanceLockKey(prefix), readyKey(prefix, slot), metadataKey(prefix, slot)), owner);
        if (result == null || result < 0) {
            throw new LockOwnershipLostException("maintenance lock was lost before slot invalidation");
        }
    }

    private long deleteBatch(String prefix, String owner, List<String> batch) {
        List<String> keys = new ArrayList<>(batch.size() + 1);
        keys.add(maintenanceLockKey(prefix));
        keys.addAll(batch);
        Long result = geneRedis.execute(DELETE_BATCH_SCRIPT, keys, owner);
        if (result == null || result < 0) {
            throw new LockOwnershipLostException("maintenance lock was lost before slot deletion");
        }
        return result;
    }

    private final class MaintenanceHeartbeat implements AutoCloseable {
        private final AtomicBoolean lost = new AtomicBoolean(false);
        private final ScheduledExecutorService scheduler;

        private MaintenanceHeartbeat(String prefix, String owner) {
            scheduler = Executors.newSingleThreadScheduledExecutor(r -> {
                Thread t = new Thread(r, "db-maintenance-heartbeat");
                t.setDaemon(true);
                return t;
            });
            scheduler.scheduleAtFixedRate(() -> {
                try {
                    renewMaintenance(prefix, owner);
                } catch (Exception e) {
                    lost.set(true);
                }
            }, 30, 30, TimeUnit.SECONDS);
        }

        private void assertHeld() {
            if (lost.get()) throw new LockOwnershipLostException("database maintenance lock was lost during cleanup");
        }

        @Override public void close() { scheduler.shutdownNow(); }
    }

    private void renewMaintenance(String prefix, String owner) {
        Long renewed = geneRedis.execute(COMPARE_RENEW_SCRIPT,
                List.of(maintenanceLockKey(prefix)), owner, String.valueOf(MAINTENANCE_LOCK_TTL.toMillis()));
        if (!Long.valueOf(1L).equals(renewed)) throw new LockOwnershipLostException("database maintenance lock was lost during cleanup");
    }

    public DbStatus status(String prefix) {
        VersionSnapshot snapshot = snapshot(prefix);
        return new DbStatus(prefix, snapshot.slot(), countKeys(prefix, BLUE), countKeys(prefix, GREEN),
                snapshot.generation(), isReady(prefix, BLUE), isReady(prefix, GREEN));
    }

    private long countKeys(String prefix, String slot) {
        long count = 0;
        ScanOptions options = ScanOptions.scanOptions().match(prefix + ":" + slot + ":*").count(1000).build();
        try (Cursor<String> cursor = geneRedis.scan(options)) {
            while (cursor.hasNext()) { cursor.next(); count++; }
        }
        return count;
    }

    public record VersionSnapshot(String prefix, String slot, long generation, String dataPrefix) {}

    public record DbStatus(String prefix, String activeSlot, long blueKeyCount, long greenKeyCount,
                           long generation, boolean blueReady, boolean greenReady) {
        public DbStatus(String prefix, String activeSlot, long blueKeyCount, long greenKeyCount) {
            this(prefix, activeSlot, blueKeyCount, greenKeyCount, 0L, false, false);
        }
    }
}
