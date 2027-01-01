package by.vs.sequanom.config;

import org.slf4j.LoggerFactory;
import by.vs.sequanom.service.AuditLog;
import org.springframework.security.web.access.ExceptionTranslationFilter;
import org.springframework.security.web.header.writers.StaticHeadersWriter;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.http.HttpMethod;
import org.springframework.security.config.annotation.web.builders.HttpSecurity;
import org.springframework.security.config.annotation.web.configuration.EnableWebSecurity;
import org.springframework.security.config.annotation.web.configurers.AbstractHttpConfigurer;
import org.springframework.security.config.http.SessionCreationPolicy;
import org.springframework.security.core.GrantedAuthority;
import org.springframework.security.core.authority.SimpleGrantedAuthority;
import org.springframework.security.oauth2.core.DelegatingOAuth2TokenValidator;
import org.springframework.security.oauth2.core.OAuth2Error;
import org.springframework.security.oauth2.core.OAuth2TokenValidator;
import org.springframework.security.oauth2.core.OAuth2TokenValidatorResult;
import org.springframework.security.oauth2.jwt.Jwt;
import org.springframework.security.oauth2.jwt.JwtDecoder;
import org.springframework.security.oauth2.jwt.JwtValidators;
import org.springframework.security.oauth2.jwt.NimbusJwtDecoder;
import org.springframework.security.oauth2.server.resource.authentication.JwtAuthenticationConverter;
import org.springframework.security.web.SecurityFilterChain;

import java.net.URI;
import java.time.Instant;
import java.util.Collection;
import java.util.List;
import java.util.Map;
import java.util.Set;

@Configuration
@EnableWebSecurity
public class SecurityConfig {

    private static final String INDEX = "/api/v1/variants/index";
    private static final String SCREEN = "/api/v1/variants/screen";
    private static final String SCREEN_FILES = "/api/v1/variants/screen-files";
    private static final String[] UI_PATHS = {"/ui", "/ui/", "/ui/index.html", "/ui/styles.css",
            "/ui/app.js", "/ui/core.js", "/ui/config.json"};
    private static final Set<String> ROLES = Set.of("researcher", "catalog-admin");

    @Bean
    SecurityFilterChain apiSecurity(HttpSecurity http,
                                    @Value("${sequanom.auth.enabled:true}") boolean enabled,
                                    @Value("${sequanom.auth.issuer-uri:}") String issuer,
                                    @Value("${sequanom.auth.jwk-set-uri:}") String jwkSetUri,
                                    @Value("${sequanom.auth.audience:sequanom-api}") String audience,
                                    @Value("${sequanom.auth.mode:production}") String mode,
                                    @Value("${server.port:8080}") int serverPort,
                                    @Value("${management.server.port:0}") int managementPort) throws Exception {
        validateDeployment(mode, enabled, issuer, jwkSetUri, audience);
        http.csrf(AbstractHttpConfigurer::disable)
                .httpBasic(AbstractHttpConfigurer::disable)
                .formLogin(AbstractHttpConfigurer::disable)
                .logout(AbstractHttpConfigurer::disable)
                .requestCache(AbstractHttpConfigurer::disable)
                .sessionManagement(session -> session.sessionCreationPolicy(SessionCreationPolicy.STATELESS))
                .headers(headers -> headers.contentSecurityPolicy(csp -> csp.policyDirectives(contentSecurityPolicy(enabled, issuer)))
                        .addHeaderWriter(new StaticHeadersWriter("Referrer-Policy", "no-referrer"))
                        .addHeaderWriter(new StaticHeadersWriter("Permissions-Policy", "camera=(), microphone=(), geolocation=()")))
                .addFilterBefore(new AuditLog.RequestAuditFilter(), ExceptionTranslationFilter.class)
                .authorizeHttpRequests(authorize -> {
                    authorize.requestMatchers(HttpMethod.GET, UI_PATHS).permitAll()
                            .requestMatchers(HttpMethod.HEAD, UI_PATHS).permitAll();
                    if (managementPort > 0 && managementPort != serverPort) {
                        authorize.requestMatchers(request -> request.getLocalPort() == managementPort
                                && "GET".equals(request.getMethod())
                                && "/actuator/prometheus".equals(request.getRequestURI())).permitAll();
                    }
                    authorize.requestMatchers(HttpMethod.GET, "/actuator/health", "/actuator/health/liveness",
                            "/actuator/health/readiness").permitAll();
                    if (enabled) {
                        authorize.requestMatchers(HttpMethod.POST, INDEX).hasRole("catalog-admin")
                                .requestMatchers(HttpMethod.POST, SCREEN, SCREEN_FILES).hasAnyRole("researcher", "catalog-admin");
                    } else {
                        authorize.requestMatchers(HttpMethod.POST, INDEX, SCREEN, SCREEN_FILES).permitAll();
                    }
                    authorize.anyRequest().denyAll();
                });
        if (enabled) {
            http.oauth2ResourceServer(resource -> resource.jwt(jwt -> jwt
                    .decoder(jwtDecoder(issuer, jwkSetUri, audience))
                    .jwtAuthenticationConverter(authenticationConverter())));
        } else {
            LoggerFactory.getLogger(SecurityConfig.class).warn("Authentication is DISABLED; use only for isolated local tests.");
        }
        return http.build();
    }

    static void validateDeployment(String mode, boolean enabled, String issuer, String jwkSetUri, String audience) {
        if (!Set.of("production", "local", "benchmark").contains(mode)) {
            throw new IllegalStateException("SEQUANOM_AUTH_MODE must be production, local or benchmark");
        }
        if ("benchmark".equals(mode)) {
            if (enabled) throw new IllegalStateException("benchmark mode must explicitly disable authentication");
            return;
        }
        if (!enabled || issuer.isBlank() || audience.isBlank()) {
            throw new IllegalStateException("authentication and issuer/audience are required outside isolated benchmarks");
        }
        validateUri(issuer, "local".equals(mode), true);
        if (!jwkSetUri.isBlank()) validateUri(jwkSetUri, "local".equals(mode), false);
    }

    private static void validateUri(String value, boolean local, boolean issuer) {
        URI uri = URI.create(value);
        if (uri.getHost() == null || uri.getRawUserInfo() != null || uri.getRawFragment() != null || uri.getRawQuery() != null) {
            throw new IllegalStateException("invalid authentication URI");
        }
        if ("https".equals(uri.getScheme())) return;
        Set<String> loopback = Set.of("localhost", "127.0.0.1", "[::1]");
        if (!local || !"http".equals(uri.getScheme()) ||
                !(loopback.contains(uri.getHost()) || (!issuer && (Set.of("keycloak", "host.k3d.internal").contains(uri.getHost()) || privateIpv4(uri.getHost()))))) {
            throw new IllegalStateException("HTTPS issuer and JWKS required in production; HTTP limited to local dev endpoints");
        }
    }

    private static boolean privateIpv4(String host) {
        if (!host.matches("[0-9]{1,3}(\\.[0-9]{1,3}){3}")) return false;
        String[] parts = host.split("\\.");
        int a = Integer.parseInt(parts[0]), b = Integer.parseInt(parts[1]);
        for (String part : parts) if (Integer.parseInt(part) > 255) return false;
        return a == 10 || (a == 172 && b >= 16 && b <= 31) || (a == 192 && b == 168);
    }

    private String contentSecurityPolicy(boolean enabled, String issuer) {
        String issuerOrigin = "";
        if (enabled && !issuer.isBlank()) {
            URI uri = URI.create(issuer);
            if (uri.getHost() == null || uri.getRawUserInfo() != null || uri.getRawFragment() != null
                    || uri.getRawQuery() != null || !Set.of("https", "http").contains(uri.getScheme())) {
                throw new IllegalStateException("SEQUANOM_AUTH_ISSUER_URI must be an absolute HTTP(S) issuer URI");
            }
            issuerOrigin = " " + uri.getScheme() + "://" + uri.getRawAuthority();
        }
        return "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
                + "font-src 'self'; connect-src 'self'" + issuerOrigin + "; form-action 'self'" + issuerOrigin
                + "; base-uri 'none'; object-src 'none'; frame-ancestors 'none'";
    }

    private JwtDecoder jwtDecoder(String issuer, String jwkSetUri, String audience) {
        if (issuer.isBlank() || audience.isBlank()) {
            throw new IllegalStateException("SEQUANOM_AUTH_ISSUER_URI and SEQUANOM_AUTH_AUDIENCE are required");
        }
        NimbusJwtDecoder decoder = jwkSetUri.isBlank()
                ? NimbusJwtDecoder.withIssuerLocation(issuer).build()
                : NimbusJwtDecoder.withJwkSetUri(jwkSetUri).build();
        var audienceValidator = (OAuth2TokenValidator<Jwt>) jwt ->
                jwt.getAudience() != null && jwt.getAudience().contains(audience)
                        ? OAuth2TokenValidatorResult.success()
                        : OAuth2TokenValidatorResult.failure(new OAuth2Error("invalid_token", "Invalid audience", null));
        var expirationValidator = (OAuth2TokenValidator<Jwt>) jwt ->
                jwt.getExpiresAt() != null && jwt.getExpiresAt().isAfter(Instant.now())
                        ? OAuth2TokenValidatorResult.success()
                        : OAuth2TokenValidatorResult.failure(new OAuth2Error("invalid_token", "Expired or missing expiration", null));
        var accessTokenValidator = (OAuth2TokenValidator<Jwt>) jwt ->
                "Bearer".equals(jwt.getClaims().get("typ")) && jwt.getSubject() != null && !jwt.getSubject().isBlank()
                        ? OAuth2TokenValidatorResult.success()
                        : OAuth2TokenValidatorResult.failure(new OAuth2Error("invalid_token", "Keycloak access token required", null));
        decoder.setJwtValidator(new DelegatingOAuth2TokenValidator<>(JwtValidators.createDefaultWithIssuer(issuer),
                audienceValidator, expirationValidator, accessTokenValidator));
        return decoder;
    }

    private JwtAuthenticationConverter authenticationConverter() {
        var converter = new JwtAuthenticationConverter();
        converter.setJwtGrantedAuthoritiesConverter(jwt -> {
            if (!(jwt.getClaims().get("realm_access") instanceof Map<?, ?> realm)
                    || !(realm.get("roles") instanceof Collection<?> roles)) {
                return List.of();
            }
            return roles.stream()
                    .filter(String.class::isInstance)
                    .map(String.class::cast)
                    .filter(ROLES::contains)
                    .distinct()
                    .<GrantedAuthority>map(role -> new SimpleGrantedAuthority("ROLE_" + role))
                    .toList();
        });
        return converter;
    }
}
