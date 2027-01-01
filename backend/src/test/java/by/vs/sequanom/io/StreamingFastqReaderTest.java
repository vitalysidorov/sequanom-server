package by.vs.sequanom.io;

import org.junit.jupiter.api.Test;
import by.vs.sequanom.config.InputLimits;
import by.vs.sequanom.exception.InputLimitException;

import java.io.ByteArrayInputStream;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.List;

import static org.junit.jupiter.api.Assertions.*;

class StreamingFastqReaderTest {

    private static List<StreamingFastqReader.Record> readAll(String text) {
        List<StreamingFastqReader.Record> out = new ArrayList<>();
        new StreamingFastqReader(new ByteArrayInputStream(text.getBytes(StandardCharsets.US_ASCII))).forEach(out::add);
        return out;
    }

    @Test
    void readsRecordsInOrder() {
        List<StreamingFastqReader.Record> r = readAll("@r1/1\nACGT\n+\nIIII\n@r2\nGGCC\n+r2\n####\n");
        assertEquals(2, r.size());
        assertEquals("r1/1", r.get(0).header());
        assertEquals("ACGT", r.get(0).sequence());
        assertEquals("IIII", r.get(0).quality());
        assertEquals("GGCC", r.get(1).sequence());
    }

    @Test
    void toleratesCrLfAndTrailingBlankLines() {
        List<StreamingFastqReader.Record> r = readAll("@a\r\nAC\r\n+\r\nII\r\n\r\n\n");
        assertEquals(1, r.size());
        assertEquals("AC", r.get(0).sequence());
        assertEquals("II", r.get(0).quality());
    }

    @Test
    void rejectsMalformedRecords() {
        assertThrows(IllegalArgumentException.class, () -> readAll("ACGT\nACGT\n+\nIIII\n"));
        assertThrows(IllegalArgumentException.class, () -> readAll("@a\nACGT\nIIII\n"));
        assertThrows(IllegalArgumentException.class, () -> readAll("@a\nACGT\n+\n"));
    }

    @Test
    void rejectsInvalidReadData() {
        assertThrows(IllegalArgumentException.class, () -> readAll("@r\nACGT\n+\nIII\n"));
        assertThrows(IllegalArgumentException.class, () -> readAll("@r\nAC-T\n+\nIIII\n"));
        assertThrows(IllegalArgumentException.class, () -> readAll("@r\nACGT\n+\nII I\n"));
        assertThrows(IllegalArgumentException.class, () -> readAll("@r\n\n+\n\n"));
    }

    @Test
    void boundsRawBytesRecordCountAndLineLengths() {
        InputLimits limits = new InputLimits(100, 100, 1, 1, 4, 8, 8, 1);
        assertThrows(InputLimitException.class, () -> limited("@r\nACGTA\n+\nIIIII\n", limits));
        assertThrows(InputLimitException.class, () -> limited("@123456789\nA\n+\nI\n", limits));
        assertThrows(InputLimitException.class, () -> limited("@r\nA\n+\nI\n@r\nC\n+\nI\n", limits));
        InputLimits bytes = new InputLimits(8, 100, 1, 1, 4, 8, 8, 1);
        limited("@r\nA\n+\nI", new InputLimits(8, 100, 1, 1, 4, 8, 8, 1));
        assertThrows(InputLimitException.class, () -> limited("@r\nA\n+\nI\n", bytes));
    }

    private static void limited(String text, InputLimits limits) {
        new StreamingFastqReader(new ByteArrayInputStream(text.getBytes(StandardCharsets.US_ASCII)), limits)
                .forEach(r -> {});
    }

    @Test
    void doesNotLoadWholeStreamIntoMemory() {
        byte[] rec = "@r\nACGTACGTAC\n+\nIIIIIIIIII\n".getBytes(StandardCharsets.US_ASCII);
        InputStream endless = new InputStream() {
            private int pos;
            @Override public int read() { int b = rec[pos]; pos = (pos + 1) % rec.length; return b; }
        };
        int n = 0;
        for (StreamingFastqReader.Record ignored : new StreamingFastqReader(endless)) {
            if (++n == 100_000) break;
        }
        assertEquals(100_000, n);
    }
}
