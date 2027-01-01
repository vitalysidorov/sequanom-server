package by.vs.sequanom.controller;

import by.vs.sequanom.config.InputLimits;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.http.CacheControl;
import org.springframework.http.ResponseEntity;
import org.springframework.stereotype.Controller;
import org.springframework.web.bind.annotation.GetMapping;

@Controller
public class WebUiController {

    private final InputLimits limits;
    private final boolean authEnabled;
    private final String issuer;

    public WebUiController(InputLimits limits,
                           @Value("${sequanom.auth.enabled:true}") boolean authEnabled,
                           @Value("${sequanom.auth.issuer-uri:}") String issuer) {
        this.limits = limits;
        this.authEnabled = authEnabled;
        this.issuer = issuer;
    }

    @GetMapping("/ui")
    public String redirect() {
        return "redirect:/ui/";
    }

    @GetMapping("/ui/")
    public String ui() {
        return "forward:/ui/index.html";
    }

    @GetMapping("/ui/config.json")
    public ResponseEntity<Configuration> configuration() {
        return ResponseEntity.ok().cacheControl(CacheControl.noStore())
                .body(new Configuration(authEnabled, authEnabled ? issuer : "", "sequanom-web", limits));
    }

    public record Configuration(boolean authEnabled, String issuer, String clientId, InputLimits limits) {}
}
