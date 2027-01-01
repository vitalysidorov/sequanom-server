package by.vs.sequanom.io;

import by.vs.sequanom.config.InputLimits;
import by.vs.sequanom.exception.InputLimitException;
import org.junit.jupiter.api.Test;

import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.DataOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.Random;
import java.util.zip.GZIPOutputStream;

import static org.junit.jupiter.api.Assertions.*;

class FramedFastqInputStreamTest {

    private record File(int flag, byte[] bytes) {}

    private static byte[] raw(String text) {
        return text.getBytes(StandardCharsets.US_ASCII);
    }

    private static byte[] gzip(byte[] bytes) throws IOException {
        var encoded = new ByteArrayOutputStream();
        try (var gzip = new GZIPOutputStream(encoded)) {
            gzip.write(bytes);
        }
        return encoded.toByteArray();
    }

    private static byte[] join(byte[] a, byte[] b) throws IOException {
        var out = new ByteArrayOutputStream();
        out.write(a);
        out.write(b);
        return out.toByteArray();
    }

    private static byte[] framed(File... files) throws IOException {
        var out = new ByteArrayOutputStream();
        try (var data = new DataOutputStream(out)) {
            data.write(raw("SQF1"));
            for (File file : files) {
                data.writeByte(file.flag());
                data.writeLong(file.bytes().length);
                data.write(file.bytes());
            }
            data.writeByte(255);
        }
        return out.toByteArray();
    }

    private static byte[] decode(byte[] input) throws IOException {
        try (var stream = new FramedFastqInputStream(new ByteArrayInputStream(input), 1024 * 1024)) {
            return stream.readAllBytes();
        }
    }

    @Test
    void combinesRawAndConcatenatedGzipFilesWithBoundaryNewlines() throws Exception {
        byte[] first = raw("@a\nACGT\n+\nIIII"), second = raw("@b\r\nCATT\r\n+\r\nIIII\r\n");
        byte[] third = raw("@c\nTTTT\n+\nIIII");
        byte[] compressed = join(gzip(Arrays.copyOfRange(second, 0, 7)),
                gzip(Arrays.copyOfRange(second, 7, second.length)));
        byte[] upload = framed(new File(0, first), new File(1, compressed),
                new File(0, third));
        try (var stream = new FramedFastqInputStream(new ByteArrayInputStream(upload), upload.length)) {
            List<StreamingFastqReader.Record> records = new ArrayList<>();
            new StreamingFastqReader(stream).forEach(records::add);
            assertEquals(List.of("a", "b", "c"), records.stream().map(StreamingFastqReader.Record::header).toList());
        }
        assertArrayEquals(join(join(join(first, raw("\n")), second), join(third, raw("\n"))), decode(upload));
    }

    @Test
    void inflatesIncompressibleBlocksAcrossBufferBoundaries() throws Exception {
        Random random = new Random(12);
        StringBuilder text = new StringBuilder();
        for (int i = 0; i < 1000; i++) {
            text.append("@r").append(i).append('\n');
            for (int j = 0; j < 100; j++) text.append("ACGT".charAt(random.nextInt(4)));
            text.append("\n+\n");
            for (int j = 0; j < 100; j++) text.append((char) (33 + random.nextInt(94)));
            text.append('\n');
        }
        byte[] bytes = raw(text.toString());
        byte[] expected = bytes;
        assertArrayEquals(expected, decode(framed(new File(1, gzip(bytes)))));
    }

    @Test
    void rejectsMalformedFramesAndTrailingData() throws Exception {
        byte[] valid = framed(new File(0, raw("@a\nA\n+\nI\n")));
        byte[] magic = valid.clone();
        magic[0] = 0;
        assertThrows(IllegalArgumentException.class, () -> decode(magic));
        assertThrows(IllegalArgumentException.class, () -> decode(framed()));
        assertThrows(IllegalArgumentException.class, () -> decode(framed(new File(0, new byte[0]))));
        assertThrows(IllegalArgumentException.class, () -> decode(framed(new File(2, raw("A")))));
        assertThrows(IllegalArgumentException.class, () -> decode(Arrays.copyOf(valid, 8)));
        assertThrows(IllegalArgumentException.class, () -> decode(Arrays.copyOf(valid, 13)));
        assertThrows(IllegalArgumentException.class, () -> decode(Arrays.copyOf(valid, valid.length - 1)));
        assertThrows(IllegalArgumentException.class, () -> decode(join(valid, raw("trailing"))));
    }

    @Test
    void rejectsGzipTruncationCorruptTrailerAndTrailingGarbage() throws Exception {
        byte[] gz = gzip(raw("@a\nA\n+\nI\n"));
        byte[] corrupt = gz.clone();
        corrupt[corrupt.length - 8] ^= 1;
        byte[] wrongSize = gz.clone();
        wrongSize[wrongSize.length - 4] ^= 1;
        for (byte[] bytes : List.of(raw("not gzip"), Arrays.copyOf(gz, gz.length - 1),
                corrupt, wrongSize, join(gz, raw("x")), join(gz, new byte[] {0}),
                join(gz, new byte[] {0x1f, (byte) 0x8b}))) {
            assertThrows(IllegalArgumentException.class, () -> decode(framed(new File(1, bytes))));
        }
    }

    @Test
    void enforcesFileCountRawBytesAndDecompressedBytes() throws Exception {
        File[] files = new File[33];
        Arrays.fill(files, new File(0, raw("@a\nA\n+\nI\n")));
        assertThrows(InputLimitException.class, () -> decode(framed(files)));
        byte[] upload = framed(new File(0, raw("@r\nA\n+\nI\n")));
        try (var stream = new FramedFastqInputStream(new ByteArrayInputStream(upload), upload.length - 1)) {
            assertThrows(InputLimitException.class, stream::readAllBytes);
        }
        byte[] declared = upload.clone();
        declared[5] = (byte) 0x80;
        assertThrows(InputLimitException.class, () -> decode(declared));
        byte[] large = framed(new File(1, gzip(raw("@a\n" + "A".repeat(256) + "\n+\n" + "I".repeat(256)))));
        try (var stream = new FramedFastqInputStream(new ByteArrayInputStream(large), large.length)) {
            InputLimits limits = new InputLimits(100, 100, 1, 1, 1000, 100, 100, 1);
            assertThrows(InputLimitException.class, () -> new StreamingFastqReader(stream, limits).forEach(r -> {}));
        }
    }

    @Test
    void rejectsRecordFragmentsAcrossFileBoundariesInAllCombinations() throws Exception {
        byte[] prefix = raw("@a\nACGT\n"), suffix = raw("+\nIIII\n"),
                valid = raw("@b\nTGCA\n+\nIIII\n");
        for (int firstFlag = 0; firstFlag <= 1; firstFlag++) {
            for (int secondFlag = 0; secondFlag <= 1; secondFlag++) {
                File first = file(firstFlag, prefix), second = file(secondFlag, suffix);
                assertThrows(IllegalArgumentException.class, () -> decode(framed(first, second)));
                File good = file(firstFlag, valid), damaged = file(secondFlag, prefix);
                assertThrows(IllegalArgumentException.class, () -> decode(framed(good, damaged)));
            }
        }
        assertThrows(IllegalArgumentException.class, () -> decode(framed(new File(1, gzip(new byte[0])))));
        assertThrows(IllegalArgumentException.class, () -> decode(framed(new File(0, raw("  \n\t\r\n")))));
    }

    @Test
    void acceptsCompleteFilesWithBlankSeparatorsCrLfAndOptionalFinalNewline() throws Exception {
        byte[] a = raw("@a\nA\n+\nI"), b = raw("\r\n@b\rC\r+\rI\r"),
                c = raw("@c\r\nT\r\n+\r\nI\r\n\t");
        byte[] payload = framed(file(0, a), file(1, b), file(1, c));
        try (var stream = new FramedFastqInputStream(new ByteArrayInputStream(payload), payload.length)) {
            List<StreamingFastqReader.Record> records = new ArrayList<>();
            new StreamingFastqReader(stream).forEach(records::add);
            assertEquals(List.of("a", "b", "c"), records.stream().map(StreamingFastqReader.Record::header).toList());
        }
    }

    private static File file(int flag, byte[] data) throws IOException {
        return new File(flag, flag == 0 ? data : gzip(data));
    }

    @Test
    void defersReadsAndClosesSourceOnCancellation() throws Exception {
        byte[] data = framed(new File(1, gzip(raw("@r\nA\n+\nI\n"))));
        boolean[] state = new boolean[2];
        try (var stream = new FramedFastqInputStream(new InputStream() {
            private final ByteArrayInputStream delegate = new ByteArrayInputStream(data);
            @Override
            public int read() {
                state[0] = true;
                return delegate.read();
            }
            @Override
            public void close() {
                state[1] = true;
            }
        }, data.length)) {
            assertFalse(state[0]);
            assertEquals('@', stream.read());
            assertTrue(state[0]);
        }
        assertTrue(state[1]);
    }
}
