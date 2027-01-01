package by.vs.sequanom.service;

import by.vs.sequanom.exception.InputLimitException;
import by.vs.sequanom.exception.LockOwnershipLostException;
import by.vs.sequanom.exception.ResourceLockedException;
import by.vs.sequanom.support.RedisContainerSupport;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.condition.EnabledIf;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.testcontainers.containers.GenericContainer;
import org.testcontainers.junit.jupiter.Container;
import org.testcontainers.junit.jupiter.Testcontainers;

import java.time.Duration;
import java.util.Map;
import java.util.Set;

import static org.junit.jupiter.api.Assertions.*;

@Testcontainers(disabledWithoutDocker = true)
@EnabledIf("by.vs.sequanom.support.RedisContainerSupport#dockerAvailable")
class DbVersionServiceIT {

    private static final String PREFIX = "test-catalog";

    @Container
    static GenericContainer<?> redis = RedisContainerSupport.createRedisContainer();

    private StringRedisTemplate geneRedis;
    private DbVersionService service;

    @BeforeEach
    void setUp() {
        geneRedis = RedisContainerSupport.createTemplate(redis);
        geneRedis.getConnectionFactory().getConnection().serverCommands().flushAll();
        service = new DbVersionService(geneRedis, new CatalogPrefixService());
    }

    @Test
    void defaults_to_blue_and_persists_switch() {
        assertEquals(DbVersionService.BLUE, service.getActiveSlot(PREFIX));
        assertEquals("test-catalog:blue:", service.activeDataPrefix(PREFIX));

        String buildId = "test-build";
        assertEquals(DbVersionService.GREEN, service.acquireBuild(PREFIX, buildId));
        service.beginBuild(PREFIX, DbVersionService.GREEN, buildId);
        service.completeBuild(PREFIX, DbVersionService.GREEN, buildId);
        service.releaseBuild(PREFIX, buildId);
        String next = service.switchActive(PREFIX);
        assertEquals(DbVersionService.GREEN, next);

        DbVersionService fresh = new DbVersionService(geneRedis, new CatalogPrefixService());
        assertEquals(DbVersionService.GREEN, fresh.getActiveSlot(PREFIX));
        assertEquals(DbVersionService.BLUE, fresh.getInactiveSlot(PREFIX));
    }

    @Test
    void setActiveSlot_roundtrip() {
        service.setActiveSlot(PREFIX, DbVersionService.GREEN);
        assertEquals("test-catalog:green:", service.activeDataPrefix(PREFIX));
        assertEquals("test-catalog:blue:", service.inactiveDataPrefix(PREFIX));
    }

    @Test
    void clearSlot_removes_keys_with_prefix() {
        service.setActiveSlot(PREFIX, DbVersionService.GREEN);
        geneRedis.opsForValue().set("test-catalog:blue:variant:meta:test1", "x");
        geneRedis.opsForValue().set("test-catalog:blue:variant:exact:m:1", "y");
        geneRedis.opsForValue().set("test-catalog:green:variant:meta:keep", "z");

        long deleted = service.clearSlot(PREFIX, DbVersionService.BLUE);
        assertTrue(deleted >= 2);
        assertNull(geneRedis.opsForValue().get("test-catalog:blue:variant:meta:test1"));
        assertEquals("z", geneRedis.opsForValue().get("test-catalog:green:variant:meta:keep"));
    }

    @Test
    void status_reports_key_counts_per_slot() {
        service.setActiveSlot(PREFIX, DbVersionService.BLUE);
        geneRedis.opsForValue().set("test-catalog:blue:a", "1");
        geneRedis.opsForValue().set("test-catalog:blue:b", "2");
        geneRedis.opsForValue().set("test-catalog:green:c", "3");

        DbVersionService.DbStatus status = service.status(PREFIX);
        assertEquals(PREFIX, status.prefix());
        assertEquals(DbVersionService.BLUE, status.activeSlot());
        assertEquals(2L, status.blueKeyCount());
        assertEquals(1L, status.greenKeyCount());
    }

    @Test
    void reader_lease_prevents_clearing_previous_active_slot_after_switch() {
        service.snapshot(PREFIX);
        String first = "first-build";
        assertEquals(DbVersionService.GREEN, service.acquireBuild(PREFIX, first));
        service.beginBuild(PREFIX, DbVersionService.GREEN, first);
        geneRedis.opsForValue().set("test-catalog:green:variant:exact:m:1", "x");
        service.completeBuild(PREFIX, DbVersionService.GREEN, first);
        service.activateBuiltSlot(PREFIX, DbVersionService.GREEN, first);
        service.releaseBuild(PREFIX, first);

        String sessionId = "session-lease-test";
        String token = "lease-owner";
        DbVersionService.VersionSnapshot pinned = service.acquireReadLease(
                PREFIX, sessionId, token, java.time.Duration.ofMinutes(5));

        String buildId = "build-blue";
        assertEquals(DbVersionService.BLUE, service.acquireBuild(PREFIX, buildId));
        service.beginBuild(PREFIX, DbVersionService.BLUE, buildId);
        geneRedis.opsForValue().set("test-catalog:blue:variant:exact:m:2", "y");
        service.completeBuild(PREFIX, DbVersionService.BLUE, buildId);
        service.releaseBuild(PREFIX, buildId);
        assertEquals(DbVersionService.BLUE, service.switchActive(PREFIX));

        assertThrows(by.vs.sequanom.exception.DatabaseVersionInUseException.class,
                () -> service.clearSlot(PREFIX, DbVersionService.GREEN));

        service.releaseReadLease(pinned, sessionId, token);
        assertTrue(service.clearSlot(PREFIX, DbVersionService.GREEN) >= 1);
    }

    @Test
    void staleBuildCannotCorruptReplacementOrPublishedCatalog() {
        service.snapshot(PREFIX);
        String baseline = "baseline-build";
        String firstSlot = service.acquireBuild(PREFIX, baseline);
        service.clearSlotForBuild(PREFIX, firstSlot, baseline);
        service.beginBuild(PREFIX, firstSlot, baseline);
        service.writeCatalogBatch(PREFIX, firstSlot, baseline,
                Map.of("baseline", "1"), Map.of(1L, Set.of("Rbaseline")), 10);
        service.writeCatalogValue(PREFIX, firstSlot, baseline, "variant:count", "1");
        service.completeBuild(PREFIX, firstSlot, baseline);
        long generation = service.activateBuiltSlot(PREFIX, firstSlot, baseline);
        service.releaseBuild(PREFIX, baseline);

        String stale = "stale-build";
        String target = service.acquireBuild(PREFIX, stale);
        service.clearSlotForBuild(PREFIX, target, stale);
        service.beginBuild(PREFIX, target, stale);
        service.writeCatalogBatch(PREFIX, target, stale,
                Map.of("old", "1"), Map.of(2L, Set.of("Rold")), 10);
        String lockKey = "db:" + PREFIX + ":build-lock";
        String base = DbVersionService.dataPrefix(PREFIX, target);
        assertTrue(geneRedis.expire(lockKey, Duration.ZERO));
        assertFalse(service.renewBuild(PREFIX, stale, Duration.ofMinutes(5)));
        assertThrows(LockOwnershipLostException.class, () -> service.writeCatalogBatch(PREFIX, target, stale,
                Map.of("after-expiry", "1"), Map.of(3L, Set.of("Rafter-expiry")), 10));
        assertThrows(LockOwnershipLostException.class, () -> service.writeCatalogValue(PREFIX, target, stale,
                "variant:count", "999"));
        assertThrows(LockOwnershipLostException.class, () -> service.completeBuild(PREFIX, target, stale));
        assertFalse(Boolean.TRUE.equals(geneRedis.hasKey(base + "variant:exact:m:3")));
        assertEquals(firstSlot, service.getActiveSlot(PREFIX));
        assertEquals(generation, service.snapshot(PREFIX).generation());

        String replacement = "replacement-build";
        assertEquals(target, service.acquireBuild(PREFIX, replacement));
        assertThrows(LockOwnershipLostException.class, () -> service.completeBuild(PREFIX, target, replacement));
        service.clearSlotForBuild(PREFIX, target, replacement);
        service.beginBuild(PREFIX, target, replacement);
        service.writeCatalogBatch(PREFIX, target, replacement,
                Map.of("new", "1"), Map.of(2L, Set.of("Rnew")), 10);
        service.writeCatalogValue(PREFIX, target, replacement, "variant:count", "1");
        service.writeCatalogValue(PREFIX, target, replacement, "variant:bucket-presence", "new-filter");
        assertThrows(LockOwnershipLostException.class, () -> service.writeCatalogBatch(PREFIX, target, stale,
                Map.of("old-late", "1"), Map.of(2L, Set.of("Rold-late"), 4L, Set.of("Aold-late")), 10));
        assertThrows(LockOwnershipLostException.class, () -> service.writeCatalogValue(PREFIX, target, stale,
                "variant:bucket-presence", "stale-filter"));
        service.failBuild(PREFIX, target, stale);
        service.releaseBuild(PREFIX, stale);
        assertEquals(replacement, geneRedis.opsForValue().get(lockKey));
        assertEquals("BUILDING", service.getSlotMetadata(PREFIX, target).get("status"));
        assertEquals(Set.of("Rnew"), geneRedis.opsForSet().members(base + "variant:exact:m:2"));
        assertNull(geneRedis.opsForHash().get(base + "variant:ids", "old-late"));
        assertFalse(Boolean.TRUE.equals(geneRedis.hasKey(base + "variant:exact:m:4")));
        assertEquals("new-filter", geneRedis.opsForValue().get(base + "variant:bucket-presence"));
        service.completeBuild(PREFIX, target, replacement);
        assertThrows(LockOwnershipLostException.class, () -> service.activateBuiltSlot(PREFIX, target, stale));
        assertThrows(LockOwnershipLostException.class, () -> service.writeCatalogValue(PREFIX, target, replacement,
                "variant:count", "2"));
        assertEquals(generation + 1, service.activateBuiltSlot(PREFIX, target, replacement));
        service.failBuild(PREFIX, target, replacement);
        assertThrows(LockOwnershipLostException.class, () -> service.writeCatalogValue(PREFIX, target, stale,
                "variant:count", "1000"));
        service.releaseBuild(PREFIX, replacement);
        assertEquals(target, service.getActiveSlot(PREFIX));
        assertEquals(generation + 1, service.snapshot(PREFIX).generation());
        assertTrue(service.isReady(PREFIX, target));
        assertEquals("1", geneRedis.opsForValue().get(base + "variant:count"));
        assertEquals("new-filter", geneRedis.opsForValue().get(base + "variant:bucket-presence"));
    }

    @Test
    void fanoutAndDuplicateRejectionsLeaveEntireCatalogBatchUnwritten() {
        service.snapshot(PREFIX);
        String build = "limit-build";
        String slot = service.acquireBuild(PREFIX, build);
        service.clearSlotForBuild(PREFIX, slot, build);
        service.beginBuild(PREFIX, slot, build);
        String base = DbVersionService.dataPrefix(PREFIX, slot);
        service.writeCatalogBatch(PREFIX, slot, build,
                Map.of("first", "1"), Map.of(1L, Set.of("Rfirst")), 1);
        assertThrows(InputLimitException.class, () -> service.writeCatalogBatch(PREFIX, slot, build,
                Map.of("overflow", "1"), Map.of(1L, Set.of("Roverflow"), 2L, Set.of("Aoverflow")), 1));
        assertNull(geneRedis.opsForHash().get(base + "variant:ids", "overflow"));
        assertFalse(Boolean.TRUE.equals(geneRedis.hasKey(base + "variant:exact:m:2")));
        assertEquals(Set.of("Rfirst"), geneRedis.opsForSet().members(base + "variant:exact:m:1"));
        assertThrows(IllegalArgumentException.class, () -> service.writeCatalogBatch(PREFIX, slot, build,
                Map.of("first", "1", "duplicate-batch-other", "1"), Map.of(3L, Set.of("Rfirst")), 1));
        assertNull(geneRedis.opsForHash().get(base + "variant:ids", "duplicate-batch-other"));
        assertFalse(Boolean.TRUE.equals(geneRedis.hasKey(base + "variant:exact:m:3")));
        service.failBuild(PREFIX, slot, build);
    }

    @Test
    void readerLeaseIsVerifiedSynchronouslyAfterForcedExpiryAndCannotBeOverwritten() {
        service.snapshot(PREFIX);
        String build = "reader-build";
        String slot = service.acquireBuild(PREFIX, build);
        service.beginBuild(PREFIX, slot, build);
        service.completeBuild(PREFIX, slot, build);
        service.activateBuiltSlot(PREFIX, slot, build);
        service.releaseBuild(PREFIX, build);
        Duration ttl = Duration.ofMinutes(5);
        DbVersionService.VersionSnapshot pinned = service.acquireReadLease(PREFIX, "session", "token", ttl);
        assertThrows(ResourceLockedException.class, () -> service.acquireReadLease(PREFIX, "session", "other", ttl));
        try (DbVersionService.ReadLeaseHeartbeat heartbeat = service.heartbeatReadLease(pinned,
                "session", "token", ttl, Duration.ofHours(1))) {
            heartbeat.verifyHeld();
            String readerKey = "db:" + PREFIX + ":readers:" + slot + ":session";
            assertTrue(geneRedis.expire(readerKey, Duration.ZERO));
            assertThrows(LockOwnershipLostException.class, heartbeat::verifyHeld);
        }
        service.releaseReadLease(pinned, "session", "token");
    }
}
