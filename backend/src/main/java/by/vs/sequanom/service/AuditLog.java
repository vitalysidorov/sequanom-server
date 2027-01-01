package by.vs.sequanom.service;

import jakarta.servlet.FilterChain;
import jakarta.servlet.ServletException;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.slf4j.MDC;
import org.springframework.security.core.Authentication;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.security.oauth2.server.resource.authentication.JwtAuthenticationToken;
import org.springframework.web.filter.OncePerRequestFilter;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.HexFormat;
import java.util.UUID;

public final class AuditLog {

    private static final Logger LOG = LoggerFactory.getLogger("sequanom.audit");

    private AuditLog() { }

    public static String subject(Authentication authentication) {
        if (authentication instanceof JwtAuthenticationToken jwt && jwt.isAuthenticated()) {
            String issuer = jwt.getToken().getClaimAsString("iss");
            String subject = jwt.getToken().getSubject();
            if (issuer != null && subject != null) {
                try {
                    return HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256")
                            .digest((issuer + '\0' + subject).getBytes(StandardCharsets.UTF_8)));
                } catch (NoSuchAlgorithmException e) {
                    throw new IllegalStateException("SHA-256 unavailable", e);
                }
            }
        }
        return "anonymous-or-isolated-benchmark";
    }

    public static void catalogPublished(String subject, VariantScreenService.BuildResult result, String hash) {
        if (hash == null || !hash.matches("[0-9a-f]{64}")) throw new IllegalArgumentException("invalid catalog checksum");
        LOG.info("event=catalog_published subject_hash={} catalog_sha256={} generation={} slot={} targets={} request_id={}",
                subject, hash, result.databaseGeneration(), result.databaseSlot(), result.targets(), MDC.get("requestId"));
    }

    public static final class RequestAuditFilter extends OncePerRequestFilter {
        @Override
        protected void doFilterInternal(HttpServletRequest request, HttpServletResponse response, FilterChain chain)
                throws ServletException, IOException {
            String operation = switch (request.getRequestURI()) {
                case "/api/v1/variants/index" -> "catalog_publish";
                case "/api/v1/variants/screen", "/api/v1/variants/screen-files" -> "analysis";
                default -> null;
            };
            if (operation == null || !"POST".equals(request.getMethod())) {
                chain.doFilter(request, response);
                return;
            }
            String id = UUID.randomUUID().toString();
            String actor = subject(SecurityContextHolder.getContext().getAuthentication());
            long start = System.nanoTime();
            response.setHeader("X-Request-ID", id);
            boolean completed = false;
            try (MDC.MDCCloseable ignored = MDC.putCloseable("requestId", id)) {
                chain.doFilter(request, response);
                completed = true;
            } finally {
                LOG.info("event=request_end operation={} subject_hash={} status={} duration_ms={} request_id={}",
                        operation, actor, completed ? response.getStatus() : 500,
                        (System.nanoTime() - start) / 1_000_000L, id);
            }
        }
    }
}
