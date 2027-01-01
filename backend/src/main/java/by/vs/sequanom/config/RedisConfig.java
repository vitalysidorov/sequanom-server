package by.vs.sequanom.config;

import io.lettuce.core.ClientOptions;
import io.lettuce.core.SslOptions;
import io.lettuce.core.api.StatefulConnection;
import org.apache.commons.pool2.impl.GenericObjectPoolConfig;
import org.springframework.beans.factory.annotation.Qualifier;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.data.redis.connection.RedisStandaloneConfiguration;
import org.springframework.data.redis.connection.lettuce.LettuceClientConfiguration;
import org.springframework.data.redis.connection.lettuce.LettuceConnectionFactory;
import org.springframework.data.redis.connection.lettuce.LettucePoolingClientConfiguration;
import org.springframework.data.redis.core.StringRedisTemplate;

import java.io.File;
import java.time.Duration;

@Configuration
public class RedisConfig {

    @Bean
    public LettuceConnectionFactory geneRedisConnectionFactory(
            @Value("${spring.data.redis.gene.lettuce.pool.max-idle}") int maxIdle,
            @Value("${spring.data.redis.gene.lettuce.pool.min-idle}") int minIdle,
            @Value("${spring.data.redis.gene.lettuce.pool.max-total}") int maxTotal,
            @Value("${spring.data.redis.gene.host}") String host,
            @Value("${spring.data.redis.gene.port}") int port,
            @Value("${spring.data.redis.gene.username:}") String username,
            @Value("${spring.data.redis.gene.password:}") String password,
            @Value("${spring.data.redis.gene.database:0}") int database,
            @Value("${spring.data.redis.gene.timeout:10s}") Duration timeout,
            @Value("${spring.data.redis.gene.tls.enabled:false}") boolean tlsEnabled,
            @Value("${spring.data.redis.gene.tls.ca:}") String tlsCa,
            @Value("${spring.data.redis.gene.tls.cert:}") String tlsCert,
            @Value("${spring.data.redis.gene.tls.key:}") String tlsKey,
            @Value("${sequanom.auth.mode:production}") String authMode) {

        if ("production".equalsIgnoreCase(authMode)
                && (!tlsEnabled || username == null || username.isBlank() || password == null || password.isBlank())) {
            throw new IllegalStateException("Production Redis requires mutual TLS and named ACL credentials");
        }

        RedisStandaloneConfiguration conf = new RedisStandaloneConfiguration(host, port);
        conf.setDatabase(database);
        if (username != null && !username.isBlank()) {
            if (password == null || password.isBlank()) {
                throw new IllegalStateException("Redis ACL username requires a password");
            }
            conf.setUsername(username);
        }
        if (password != null && !password.isBlank()) {
            conf.setPassword(password);
        }

        GenericObjectPoolConfig<StatefulConnection<?, ?>> pool = new GenericObjectPoolConfig<>();
        pool.setMinIdle(minIdle);
        pool.setMaxIdle(maxIdle);
        pool.setMaxTotal(maxTotal);

        ClientOptions.Builder options = ClientOptions.builder().autoReconnect(true);
        var builder = LettucePoolingClientConfiguration.builder()
                .poolConfig(pool)
                .commandTimeout(timeout);
        if (tlsEnabled) {
            SslOptions sslOptions = SslOptions.builder()
                    .jdkSslProvider()
                    .protocols("TLSv1.3", "TLSv1.2")
                    .trustManager(tlsFile(tlsCa, "CA"))
                    .keyManager(tlsFile(tlsCert, "certificate"), tlsFile(tlsKey, "private key"), null)
                    .build();
            options.sslOptions(sslOptions);
            builder.useSsl();
        }
        LettuceClientConfiguration clientConfig = builder.clientOptions(options.build()).build();

        LettuceConnectionFactory factory = new LettuceConnectionFactory(conf, clientConfig);
        factory.afterPropertiesSet();
        return factory;
    }

    private File tlsFile(String path, String description) {
        File file = new File(path);
        if (path.isBlank() || !file.isFile() || !file.canRead()) {
            throw new IllegalStateException("Redis TLS " + description + " must be a readable file");
        }
        return file;
    }

    @Bean
    @Qualifier("geneRedisTemplate")
    public StringRedisTemplate geneRedisTemplate(
            @Qualifier("geneRedisConnectionFactory") LettuceConnectionFactory factory) {
        StringRedisTemplate template = new StringRedisTemplate();
        template.setConnectionFactory(factory);
        template.afterPropertiesSet();
        return template;
    }
}
