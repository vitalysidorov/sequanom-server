package by.vs.sequanom.io;

import java.io.IOException;
import java.io.InputStream;
import java.io.PushbackInputStream;
import java.util.Objects;
import java.util.zip.CRC32;
import java.util.zip.DataFormatException;
import java.util.zip.Inflater;

final class StrictGzipInputStream extends InputStream {

    private static final int BUFFER_SIZE = 8192, MAX_HEADER_BYTES = 262144;

    private final PushbackInputStream input;
    private final Inflater inflater = new Inflater(true);
    private final CRC32 crc = new CRC32();
    private final byte[] compressed = new byte[BUFFER_SIZE], one = new byte[1];
    private int lastInput, headerBytes;
    private boolean member, ended, closed;

    StrictGzipInputStream(InputStream input) {
        this.input = new PushbackInputStream(input, BUFFER_SIZE);
    }

    @Override
    public int read() throws IOException {
        return read(one, 0, 1) < 0 ? -1 : one[0] & 255;
    }

    @Override
    public int read(byte[] b, int off, int len) throws IOException {
        Objects.checkFromIndexSize(off, len, b.length);
        if (closed) throw new IOException("gzip stream closed");
        if (len == 0) return 0;
        while (!ended) {
            if (!member) beginMember();
            if (ended) return -1;
            if (inflater.finished()) {
                finishMember();
                continue;
            }
            if (inflater.needsInput()) {
                lastInput = input.read(compressed);
                if (lastInput < 0) throw invalid();
                if (lastInput == 0) continue;
                inflater.setInput(compressed, 0, lastInput);
            }
            int n;
            try {
                n = inflater.inflate(b, off, len);
            } catch (DataFormatException e) {
                throw invalid();
            }
            if (n > 0) {
                crc.update(b, off, n);
                return n;
            }
            if (inflater.needsDictionary() || (!inflater.finished() && !inflater.needsInput()))
                throw invalid();
        }
        return -1;
    }

    private void beginMember() throws IOException {
        int first = input.read();
        if (first < 0) {
            ended = true;
            return;
        }
        headerBytes = 1;
        crc.reset();
        crc.update(first);
        if (first != 0x1f || headerByte() != 0x8b || headerByte() != 8) throw invalid();
        int flags = headerByte();
        if ((flags & 0xe0) != 0) throw invalid();
        for (int i = 0; i < 6; i++) headerByte();
        if ((flags & 4) != 0) {
            int extraLength = headerByte() | (headerByte() << 8);
            for (int i = 0; i < extraLength; i++) headerByte();
        }
        if ((flags & 8) != 0) while (headerByte() != 0) { }
        if ((flags & 16) != 0) while (headerByte() != 0) { }
        if ((flags & 2) != 0) {
            long expected = crc.getValue() & 0xffffL;
            int actual = byteRequired() | (byteRequired() << 8);
            if (actual != expected) throw invalid();
        }
        crc.reset();
        inflater.reset();
        member = true;
        lastInput = 0;
    }

    private void finishMember() throws IOException {
        int remaining = inflater.getRemaining();
        if (remaining > 0) input.unread(compressed, lastInput - remaining, remaining);
        long checksum = unsignedInt(), size = unsignedInt();
        if (checksum != crc.getValue() || size != (inflater.getBytesWritten() & 0xffffffffL))
            throw invalid();
        member = false;
    }

    private long unsignedInt() throws IOException {
        long value = 0;
        for (int i = 0; i < 4; i++) value |= (long) byteRequired() << (8 * i);
        return value;
    }

    private int headerByte() throws IOException {
        if (++headerBytes > MAX_HEADER_BYTES) throw invalid();
        int b = byteRequired();
        crc.update(b);
        return b;
    }

    private int byteRequired() throws IOException {
        int b = input.read();
        if (b < 0) throw invalid();
        return b;
    }

    private static IllegalArgumentException invalid() {
        return new IllegalArgumentException("invalid gzip file (header, compressed data or trailer)");
    }

    @Override
    public void close() throws IOException {
        if (closed) return;
        closed = true;
        inflater.end();
        input.close();
    }
}
