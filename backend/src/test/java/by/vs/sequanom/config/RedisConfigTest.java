package by.vs.sequanom.config;

import org.junit.jupiter.api.Test;

import java.time.Duration;

import static org.junit.jupiter.api.Assertions.assertThrows;

class RedisConfigTest {
    private final RedisConfig config = new RedisConfig();

    @Test
    void productionRejectsPlaintextRedis() {
        assertThrows(IllegalStateException.class, () -> config.geneRedisConnectionFactory(
                4, 2, 8, "redis", 6379, "sequanom-app", "example", 0,
                Duration.ofSeconds(1), false, "", "", "", "production"));
    }

    @Test
    void productionRejectsUnnamedAclCredentials() {
        assertThrows(IllegalStateException.class, () -> config.geneRedisConnectionFactory(
                4, 2, 8, "redis", 6379, "", "example", 0,
                Duration.ofSeconds(1), true, "", "", "", "production"));
    }

    @Test
    void namedAclUserWithoutPasswordFailsClosedEvenLocally() {
        assertThrows(IllegalStateException.class, () -> config.geneRedisConnectionFactory(
                4, 2, 8, "redis", 6379, "sequanom-app", "", 0,
                Duration.ofSeconds(1), false, "", "", "", "local"));
    }
}
