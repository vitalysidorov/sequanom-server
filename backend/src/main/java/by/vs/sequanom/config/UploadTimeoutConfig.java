package by.vs.sequanom.config;

import org.springframework.boot.tomcat.servlet.TomcatServletWebServerFactory;
import org.springframework.boot.web.server.WebServerFactoryCustomizer;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;

@Configuration
public class UploadTimeoutConfig {

    @Bean
    WebServerFactoryCustomizer<TomcatServletWebServerFactory> uploadTimeout(InputLimits limits) {
        return factory -> factory.addConnectorCustomizers(connector -> {
            connector.setProperty("disableUploadTimeout", "false");
            connector.setProperty("connectionUploadTimeout", Integer.toString(limits.uploadIdleSeconds() * 1000));
            connector.setProperty("connectionTimeout", Integer.toString(limits.uploadIdleSeconds() * 1000));
        });
    }
}
