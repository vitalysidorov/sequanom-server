package by.vs.sequanom.service;

import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.*;

class CatalogPrefixServiceTest {

    private final CatalogPrefixService service = new CatalogPrefixService();

    @Test
    void acceptsVariantNamespace() {
        assertDoesNotThrow(() -> service.requirePrefix("human-snv-sequanom-v1"));
    }

    @Test
    void rejectsUnsafeNamespaces() {
        for (String p : new String[]{null, "", " ", "../x", "x:y", "a*b", "42abc", "x".repeat(33)}) {
            assertThrows(IllegalArgumentException.class, () -> service.requirePrefix(p));
        }
    }
}
