package by.vs.sequanom.service;

import by.vs.sequanom.config.InputLimits;
import by.vs.sequanom.exception.CapacityExceededException;
import org.slf4j.LoggerFactory;
import org.springframework.data.redis.core.StringRedisTemplate;
import org.springframework.data.redis.core.script.DefaultRedisScript;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.security.oauth2.server.resource.authentication.JwtAuthenticationToken;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.HexFormat;
import java.util.List;
import java.util.UUID;

final class PrincipalScanLease implements AutoCloseable {

    private static final DefaultRedisScript<Long> ACQUIRE = new DefaultRedisScript<>("""
            local t = redis.call('TIME')
            local now = tonumber(t[1]) * 1000 + math.floor(tonumber(t[2]) / 1000)
            redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', now)
            if redis.call('ZCARD', KEYS[1]) >= tonumber(ARGV[2]) then return 0 end
            redis.call('ZADD', KEYS[1], now + tonumber(ARGV[3]), ARGV[1])
            redis.call('PEXPIRE', KEYS[1], tonumber(ARGV[3]))
            return 1
            """, Long.class);
    private final StringRedisTemplate redis;
    private final String key, id;

    private PrincipalScanLease(StringRedisTemplate redis, String key, String id) {
        this.redis = redis;
        this.key = key;
        this.id = id;
    }

    static PrincipalScanLease acquireCurrent(StringRedisTemplate redis, InputLimits limits) {
        var authentication = SecurityContextHolder.getContext().getAuthentication();
        if (!(authentication instanceof JwtAuthenticationToken token) || !token.isAuthenticated())
            return new PrincipalScanLease(null, null, null);
        return acquire(redis, token.getToken().getClaimAsString("iss"), token.getToken().getSubject(), limits);
    }

    static PrincipalScanLease acquire(StringRedisTemplate redis, String issuer, String subject, InputLimits limits) {
        String key = VariantScreenService.PREFIX + ":principal:" + hash(issuer + "\u0000" + subject);
        String id = UUID.randomUUID().toString();
        long ttlMs = (limits.scanSeconds() + limits.uploadIdleSeconds() + 120) * 1000L;
        Long acquired = redis.execute(ACQUIRE, List.of(key), id, Integer.toString(limits.principalScans()), Long.toString(ttlMs));
        if (Long.valueOf(0L).equals(acquired))
            throw new CapacityExceededException("too many concurrent scans for this user; retry later");
        if (!Long.valueOf(1L).equals(acquired))
            throw new IllegalStateException("principal scan quota unavailable");
        return new PrincipalScanLease(redis, key, id);
    }

    private static String hash(String value) {
        try {
            return HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(value.getBytes(StandardCharsets.UTF_8)));
        } catch (NoSuchAlgorithmException e) {
            throw new IllegalStateException(e);
        }
    }

    @Override
    public void close() {
        if (redis == null) return;
        try {
            redis.opsForZSet().remove(key, id);
        } catch (RuntimeException e) {
            LoggerFactory.getLogger(PrincipalScanLease.class).warn("could not release principal scan lease; it will expire");
        }
    }
}
