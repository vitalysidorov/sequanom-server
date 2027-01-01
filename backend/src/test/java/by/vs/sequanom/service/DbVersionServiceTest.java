package by.vs.sequanom.service;

import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.mockito.Mock;
import org.mockito.junit.jupiter.MockitoExtension;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.data.redis.core.ValueOperations;
import org.springframework.data.redis.core.script.RedisScript;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;

@ExtendWith(MockitoExtension.class)
class DbVersionServiceTest {

    private static final String PREFIX = "test-catalog";
    private static final String ACTIVE_KEY = "db:test-catalog:active";

    @Mock private StringRedisTemplate geneRedis;
    @Mock private ValueOperations<String, String> valueOps;
    private DbVersionService service;

    @BeforeEach
    void setUp() {
        lenient().when(geneRedis.opsForValue()).thenReturn(valueOps);
        service = new DbVersionService(geneRedis, new CatalogPrefixService());
    }

    @Test
    void defaults_to_blue_when_redis_empty() {
        when(valueOps.get(ACTIVE_KEY)).thenReturn(null, DbVersionService.BLUE, DbVersionService.BLUE, DbVersionService.BLUE, DbVersionService.BLUE);
        assertEquals(DbVersionService.BLUE, service.getActiveSlot(PREFIX));
        assertEquals("test-catalog:blue:", service.activeDataPrefix(PREFIX));
        assertEquals(DbVersionService.GREEN, service.getInactiveSlot(PREFIX));
    }

    @Test
    void uses_green_when_set_in_redis() {
        when(valueOps.get(ACTIVE_KEY)).thenReturn(DbVersionService.GREEN, DbVersionService.GREEN);
        assertEquals(DbVersionService.GREEN, service.getActiveSlot(PREFIX));
        assertEquals(DbVersionService.BLUE, service.getInactiveSlot(PREFIX));
    }

    @Test
    void invalid_redis_value_is_not_silently_replaced() {
        when(valueOps.get(ACTIVE_KEY)).thenReturn("yellow");
        assertThrows(IllegalArgumentException.class, () -> service.getActiveSlot(PREFIX));
    }

    @Test
    void setActiveSlot_rejects_invalid() {
        assertThrows(IllegalArgumentException.class, () -> service.setActiveSlot(PREFIX, "red"));
        verify(valueOps, never()).set(anyString(), anyString());
    }

    @Test
    void setActiveSlot_updates_active_and_generation() {
        org.mockito.Mockito.doReturn(1L).when(geneRedis)
                .execute(any(RedisScript.class), anyList(), any(Object[].class));
        service.setActiveSlot(PREFIX, DbVersionService.GREEN);
        verify(geneRedis).execute(any(RedisScript.class), anyList(), any(Object[].class));
    }

    @Test
    void does_not_cache_active_slot_between_calls() {
        when(valueOps.get(ACTIVE_KEY)).thenReturn(DbVersionService.BLUE, DbVersionService.GREEN);
        assertEquals(DbVersionService.BLUE, service.getActiveSlot(PREFIX));
        assertEquals(DbVersionService.GREEN, service.getActiveSlot(PREFIX));
        verify(valueOps, times(2)).get(ACTIVE_KEY);
    }

    @Test
    void blank_prefix_rejected() {
        assertThrows(IllegalArgumentException.class, () -> service.getActiveSlot(" "));
        assertThrows(IllegalArgumentException.class, () -> service.getActiveSlot(null));
    }
}
