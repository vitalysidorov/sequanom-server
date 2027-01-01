package by.vs.sequanom.config;

import com.nimbusds.jose.JWSAlgorithm;
import com.nimbusds.jose.JWSHeader;
import com.nimbusds.jose.crypto.RSASSASigner;
import com.nimbusds.jose.jwk.JWKSet;
import com.nimbusds.jose.jwk.RSAKey;
import com.nimbusds.jose.jwk.gen.RSAKeyGenerator;
import com.nimbusds.jwt.JWTClaimsSet;
import com.nimbusds.jwt.SignedJWT;
import com.sun.net.httpserver.HttpServer;
import by.vs.sequanom.controller.WebUiController;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.test.context.DynamicPropertyRegistry;
import org.springframework.test.context.DynamicPropertySource;
import org.springframework.test.context.junit.jupiter.SpringJUnitConfig;
import org.springframework.test.context.web.WebAppConfiguration;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RestController;
import org.springframework.web.context.WebApplicationContext;
import org.springframework.web.servlet.config.annotation.EnableWebMvc;
import org.springframework.web.servlet.config.annotation.ResourceHandlerRegistry;
import org.springframework.web.servlet.config.annotation.WebMvcConfigurer;

import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.time.Instant;
import java.util.Date;
import java.util.List;
import java.util.Map;

import static org.springframework.security.test.web.servlet.setup.SecurityMockMvcConfigurers.springSecurity;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.head;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.*;
import static org.hamcrest.Matchers.containsString;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertDoesNotThrow;
import static org.hamcrest.Matchers.not;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.setup.MockMvcBuilders.webAppContextSetup;

@SpringJUnitConfig({SecurityConfig.class, SecurityConfigTest.WebConfig.class})
@WebAppConfiguration
class SecurityConfigTest {

    private static final String SCREEN = "/api/v1/variants/screen";
    private static final String SCREEN_FILES = "/api/v1/variants/screen-files";
    private static final String INDEX = "/api/v1/variants/index";
    private static final String ISSUER = "https://issuer.example/realms/sequanom";
    private static final String AUDIENCE = "sequanom-api";
    private static final RSAKey KEY = generateKey();
    private static final HttpServer JWKS = startJwks();

    @Autowired
    private WebApplicationContext context;
    private MockMvc mvc;

    @BeforeEach
    void setUp() {
        mvc = webAppContextSetup(context).apply(springSecurity()).build();
    }

    @DynamicPropertySource
    static void properties(DynamicPropertyRegistry registry) {
        registry.add("sequanom.auth.enabled", () -> "true");
        registry.add("sequanom.auth.mode", () -> "local");
        registry.add("sequanom.auth.issuer-uri", () -> ISSUER);
        registry.add("sequanom.auth.jwk-set-uri", () -> "http://127.0.0.1:" + JWKS.getAddress().getPort() + "/certs");
        registry.add("sequanom.auth.audience", () -> AUDIENCE);
    }

    @AfterAll
    static void stopServer() {
        JWKS.stop(0);
    }

    @Test
    void deploymentModeFailsClosed() {
        assertThrows(IllegalStateException.class, () -> SecurityConfig.validateDeployment("production", false, "", "", AUDIENCE));
        assertThrows(IllegalStateException.class, () -> SecurityConfig.validateDeployment("production", true, "http://example.test/realms/a", "", AUDIENCE));
        assertThrows(IllegalStateException.class, () -> SecurityConfig.validateDeployment("production", true, ISSUER, "http://example.test/keys", AUDIENCE));
        assertThrows(IllegalStateException.class, () -> SecurityConfig.validateDeployment("local", false, "", "", AUDIENCE));
        assertThrows(IllegalStateException.class, () -> SecurityConfig.validateDeployment("local", true, "http://example.test/realms/a", "", AUDIENCE));
        assertThrows(IllegalStateException.class, () -> SecurityConfig.validateDeployment("benchmark", true, ISSUER, "", AUDIENCE));
        assertDoesNotThrow(() -> SecurityConfig.validateDeployment("production", true, ISSUER, "", AUDIENCE));
        assertDoesNotThrow(() -> SecurityConfig.validateDeployment("local", true, "http://127.0.0.1:18090/realms/sequanom", "http://keycloak:8080/keys", AUDIENCE));
        assertDoesNotThrow(() -> SecurityConfig.validateDeployment("benchmark", false, "", "", AUDIENCE));
    }

    @Test
    void anonymousEndpointAccessRequiresBearerToken() throws Exception {
        mvc.perform(post(SCREEN)).andExpect(status().isUnauthorized());
        mvc.perform(post(INDEX)).andExpect(status().isUnauthorized());
        mvc.perform(post(SCREEN_FILES)).andExpect(status().isUnauthorized());
        mvc.perform(post(SCREEN).header("Authorization", "Basic dXNlcjpwYXNz"))
                .andExpect(status().isUnauthorized());
    }

    @Test
    void researcherCanScanButCannotUpdateCatalog() throws Exception {
        String token = token(List.of("researcher"));
        mvc.perform(post(SCREEN).header("Authorization", token)).andExpect(status().isOk());
        mvc.perform(post(SCREEN_FILES).header("Authorization", token)).andExpect(status().isOk());
        mvc.perform(post(INDEX).header("Authorization", token)).andExpect(status().isForbidden());
    }

    @Test
    void catalogAdminCanScanAndUpdateCatalog() throws Exception {
        String token = token(List.of("catalog-admin"));
        mvc.perform(post(SCREEN).header("Authorization", token)).andExpect(status().isOk());
        mvc.perform(post(SCREEN_FILES).header("Authorization", token)).andExpect(status().isOk());
        mvc.perform(post(INDEX).header("Authorization", token)).andExpect(status().isOk());
    }

    @Test
    void unrelatedRealmRoleAndScopeDoNotAuthorizeOperations() throws Exception {
        String token = token(List.of("other", "ROLE_catalog-admin"));
        mvc.perform(post(SCREEN).header("Authorization", token)).andExpect(status().isForbidden());
        mvc.perform(post(SCREEN_FILES).header("Authorization", token)).andExpect(status().isForbidden());
        mvc.perform(post(INDEX).header("Authorization", token)).andExpect(status().isForbidden());
    }

    @Test
    void onlyHealthProbesArePublic() throws Exception {
        mvc.perform(get("/actuator/health")).andExpect(status().isOk());
        mvc.perform(get("/actuator/health/liveness")).andExpect(status().isOk());
        mvc.perform(get("/actuator/health/readiness")).andExpect(status().isOk());
        mvc.perform(get("/actuator/info")).andExpect(status().isUnauthorized());
        mvc.perform(get("/actuator/prometheus").header("Authorization", token(List.of("catalog-admin"))))
                .andExpect(status().isForbidden());
        mvc.perform(get(SCREEN).header("Authorization", token(List.of("researcher"))))
                .andExpect(status().isForbidden());
    }

    @Test
    void publicWebUiAndConfigurationHaveRestrictedAccess() throws Exception {
        mvc.perform(get("/ui")).andExpect(status().is3xxRedirection())
                .andExpect(redirectedUrl("/ui/"));
        mvc.perform(get("/ui/").param("code", "example").param("state", "example"))
                .andExpect(status().isOk()).andExpect(forwardedUrl("/ui/index.html"));
        for (String file : List.of("index.html", "styles.css", "app.js", "core.js")) {
            mvc.perform(get("/ui/" + file)).andExpect(status().isOk());
            mvc.perform(head("/ui/" + file)).andExpect(status().isOk());
        }
        mvc.perform(get("/ui/config.json"))
                .andExpect(status().isOk())
                .andExpect(header().string("Cache-Control", containsString("no-store")))
                .andExpect(header().string("Content-Security-Policy", containsString("connect-src 'self' https://issuer.example")))
                .andExpect(header().string("Content-Security-Policy", not(containsString("unsafe-inline"))))
                .andExpect(header().string("Content-Security-Policy", not(containsString("unsafe-eval"))))
                .andExpect(jsonPath("$.authEnabled").value(true))
                .andExpect(jsonPath("$.issuer").value(ISSUER))
                .andExpect(jsonPath("$.clientId").value("sequanom-web"))
                .andExpect(jsonPath("$.limits.scanBytes").value(2147483648L))
                .andExpect(jsonPath("$.jwkSetUri").doesNotExist());
        mvc.perform(head("/ui/config.json")).andExpect(status().isOk());
        mvc.perform(post("/ui/config.json")).andExpect(status().isUnauthorized());
        mvc.perform(get("/ui/nonexistent.js")).andExpect(status().isUnauthorized());
    }

    @Test
    void invalidJwtIsRejected() throws Exception {
        mvc.perform(post(SCREEN).header("Authorization", "Bearer invalid.token"))
                .andExpect(status().isUnauthorized());
        reject(token(KEY, "https://different.example/realms/not-sequanom", AUDIENCE, Instant.now().plusSeconds(120), "Bearer", List.of("researcher")));
        reject(token(KEY, ISSUER, "another-api", Instant.now().plusSeconds(120), "Bearer", List.of("researcher")));
        reject(token(KEY, ISSUER, null, Instant.now().plusSeconds(120), "Bearer", List.of("researcher")));
        reject(token(KEY, ISSUER, AUDIENCE, Instant.now().minusSeconds(1), "Bearer", List.of("researcher")));
        reject(token(KEY, ISSUER, AUDIENCE, null, "Bearer", List.of("researcher")));
        reject(token(KEY, ISSUER, AUDIENCE, Instant.now().plusSeconds(120), "ID", List.of("catalog-admin")));
        reject(token(KEY, ISSUER, AUDIENCE, Instant.now().plusSeconds(120), null, List.of("researcher")));
        reject(token(generateKey(), ISSUER, AUDIENCE, Instant.now().plusSeconds(120), "Bearer", List.of("catalog-admin")));
    }

    private void reject(String bearerToken) throws Exception {
        mvc.perform(post(SCREEN).header("Authorization", bearerToken)).andExpect(status().isUnauthorized());
    }

    private static String token(List<String> roles) throws Exception {
        return token(KEY, ISSUER, AUDIENCE, Instant.now().plusSeconds(120), "Bearer", roles);
    }

    private static String token(RSAKey key, String issuer, String audience, Instant expiration, String typ,
                                List<String> roles) throws Exception {
        var builder = new JWTClaimsSet.Builder().issuer(issuer).subject("test-user")
                .issueTime(Date.from(Instant.now().minusSeconds(60)))
                .claim("realm_access", Map.of("roles", roles))
                .claim("scope", "catalog-admin");
        if (audience != null) {
            builder.audience(audience);
        }
        if (expiration != null) {
            builder.expirationTime(Date.from(expiration));
        }
        if (typ != null) {
            builder.claim("typ", typ);
        }
        var jwt = new SignedJWT(new JWSHeader.Builder(JWSAlgorithm.RS256).keyID(KEY.getKeyID()).build(), builder.build());
        jwt.sign(new RSASSASigner(key));
        return "Bearer " + jwt.serialize();
    }

    private static RSAKey generateKey() {
        try {
            return new RSAKeyGenerator(2048).keyID("test").generate();
        } catch (Exception e) {
            throw new IllegalStateException(e);
        }
    }

    private static HttpServer startJwks() {
        try {
            var server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
            byte[] content = new JWKSet(KEY.toPublicJWK()).toString().getBytes(StandardCharsets.UTF_8);
            server.createContext("/certs", exchange -> {
                exchange.getResponseHeaders().set("Content-Type", "application/json");
                exchange.sendResponseHeaders(200, content.length);
                try (var body = exchange.getResponseBody()) {
                    body.write(content);
                }
            });
            server.start();
            return server;
        } catch (Exception e) {
            throw new IllegalStateException(e);
        }
    }

    @Configuration
    @EnableWebMvc
    static class WebConfig implements WebMvcConfigurer {
        @Bean
        WebUiController webUiController() {
            return new WebUiController(InputLimits.defaults(), true, ISSUER);
        }

        @Override
        public void addResourceHandlers(ResourceHandlerRegistry registry) {
            registry.addResourceHandler("/ui/**").addResourceLocations("classpath:/static/ui/");
        }

        @Bean
        Endpoints endpoints() {
            return new Endpoints();
        }
    }

    @RestController
    static class Endpoints {
        @PostMapping({SCREEN, INDEX, SCREEN_FILES})
        String postEndpoint() {
            return "ok";
        }

        @GetMapping({"/actuator/health", "/actuator/health/liveness", "/actuator/health/readiness"})
        String health() {
            return "ok";
        }
    }
}
