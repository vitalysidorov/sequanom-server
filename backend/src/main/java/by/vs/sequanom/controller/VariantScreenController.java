package by.vs.sequanom.controller;

import by.vs.sequanom.service.VariantScreenService;
import by.vs.sequanom.io.FramedFastqInputStream;
import by.vs.sequanom.io.DeadlineInputStream;
import by.vs.sequanom.config.InputLimits;
import by.vs.sequanom.exception.InputLimitException;
import org.springframework.beans.factory.annotation.Autowired;
import jakarta.servlet.http.HttpServletRequest;
import org.springframework.http.MediaType;
import org.springframework.web.bind.annotation.*;

import java.io.IOException;
import java.util.Set;

@RestController
@RequestMapping("/api/v1/variants")
public class VariantScreenController {

    private final VariantScreenService service;

    private final InputLimits limits;

    public VariantScreenController(VariantScreenService service) {
        this(service, InputLimits.defaults());
    }

    @Autowired
    public VariantScreenController(VariantScreenService service, InputLimits limits) {
        this.service = service;
        this.limits = limits;
    }

    private void validateQuery(HttpServletRequest request, Set<String> allowed) {
        if (!allowed.containsAll(request.getParameterMap().keySet())) throw new IllegalArgumentException("unsupported query parameter");
    }

    private void validateBody(HttpServletRequest request, long maxBytes) {
        if (request.getContentLengthLong() > maxBytes)
            throw new InputLimitException("request body exceeds " + maxBytes + " bytes");
        String encoding = request.getHeader("Content-Encoding");
        if (encoding != null && !encoding.equalsIgnoreCase("identity"))
            throw new IllegalArgumentException("unsupported Content-Encoding; send uncompressed input");
    }

    @PostMapping(value = "/index", consumes = MediaType.APPLICATION_OCTET_STREAM_VALUE)
    public VariantScreenService.BuildResult index(HttpServletRequest request) throws IOException {
        validateQuery(request, Set.of());
        validateBody(request, limits.catalogBytes());
        return service.build(request.getInputStream());
    }

    @PostMapping(value = "/screen-files", consumes = MediaType.APPLICATION_OCTET_STREAM_VALUE)
    public VariantScreenService.ScreenResult screenFiles(
            HttpServletRequest request,
            @RequestParam(defaultValue = "true") boolean usePresence) throws IOException {
        validateQuery(request, Set.of("usePresence"));
        validateBody(request, limits.scanBytes());
        try (var input = new FramedFastqInputStream(
                new DeadlineInputStream(request.getInputStream(), limits.scanSeconds()), limits.scanBytes())) {
            return service.scan(input, usePresence);
        }
    }

    @PostMapping(value = "/screen", consumes = MediaType.APPLICATION_OCTET_STREAM_VALUE)
    public VariantScreenService.ScreenResult screen(
            HttpServletRequest request,
            @RequestParam(defaultValue = "true") boolean usePresence) throws IOException {
        validateQuery(request, Set.of("usePresence"));
        validateBody(request, limits.scanBytes());
        return service.scan(request.getInputStream(), usePresence);
    }
}
