package by.vs.sequanom.service;

import org.springframework.stereotype.Service;

import java.util.Locale;
import java.util.regex.Pattern;

@Service
public class CatalogPrefixService {

    private static final Pattern SAFE_PREFIX = Pattern.compile("[a-z][a-z0-9_-]{0,31}");

    public void requirePrefix(String prefix) {
        if (prefix == null || prefix.isBlank()) throw new IllegalArgumentException("prefix must be non-blank");
        if (!SAFE_PREFIX.matcher(prefix.toLowerCase(Locale.ROOT)).matches()) throw new IllegalArgumentException("prefix must match [a-z][a-z0-9_-]{0,31}");
    }
}
