package by.vs.sequanom.io;

import by.vs.sequanom.exception.InputLimitException;
import org.junit.jupiter.api.Test;

import java.io.ByteArrayInputStream;
import java.nio.charset.StandardCharsets;

import static org.junit.jupiter.api.Assertions.*;

class BoundedLineReaderTest {

    @Test
    void boundsLinesAcrossBufferBoundary() throws Exception {
        String line = "A".repeat(8192);
        try (var reader = reader(line + "\r\nB\rC\n")) {
            assertEquals(line, reader.readLine(8192));
            assertEquals("B", reader.readLine(1));
            assertEquals("C", reader.readLine(1));
            assertNull(reader.readLine(1));
        }
        try (var reader = reader(line + "B")) {
            assertThrows(InputLimitException.class, () -> reader.readLine(8192));
        }
    }

    @Test
    void rejectsMalformedUtf8() throws Exception {
        try (var reader = new BoundedLineReader(new ByteArrayInputStream(new byte[]{(byte) 0xf0}), StandardCharsets.UTF_8)) {
            assertThrows(IllegalArgumentException.class, () -> reader.readLine(100));
        }
    }

    @Test
    void countsRawBytesEvenWhenDecodedLengthIsShorter() throws Exception {
        try (var reader = new BoundedLineReader(new LimitedInputStream(
                new ByteArrayInputStream("é".getBytes(StandardCharsets.UTF_8)), 1), StandardCharsets.UTF_8)) {
            assertThrows(InputLimitException.class, () -> reader.readLine(100));
        }
    }

    private static BoundedLineReader reader(String data) {
        return new BoundedLineReader(new ByteArrayInputStream(data.getBytes(StandardCharsets.UTF_8)), StandardCharsets.UTF_8);
    }
}
