package by.vs.sequanom.io;

import by.vs.sequanom.exception.InputLimitException;

import java.io.BufferedInputStream;
import java.io.IOException;
import java.io.InputStream;
import java.util.Objects;

public final class FramedFastqInputStream extends InputStream {

    private static final int MAX_FILES = 32;
    private static final int RAW = 0, GZIP = 1, END = 255;

    private final InputStream input;
    private final long maxBytes;
    private final byte[] one = new byte[1];
    private InputStream file;
    private FastqFileBoundary boundary;
    private int files, lastByte = -1;
    private boolean started, ended, closed;

    public FramedFastqInputStream(InputStream input, long maxBytes) {
        this.input = new BufferedInputStream(new LimitedInputStream(input, maxBytes), 32768);
        this.maxBytes = maxBytes;
    }

    @Override
    public int read() throws IOException {
        return read(one, 0, 1) < 0 ? -1 : one[0] & 255;
    }

    @Override
    public int read(byte[] b, int off, int len) throws IOException {
        Objects.checkFromIndexSize(off, len, b.length);
        if (closed) throw new IOException("file upload stream closed");
        if (len == 0) return 0;
        if (!started) {
            started = true;
            for (int expected : new int[]{'S', 'Q', 'F', '1'})
                if (input.read() != expected) throw invalid("invalid upload signature");
        }
        while (!ended) {
            if (file == null && !nextFile()) break;
            int n = file.read(b, off, len);
            if (n > 0) {
                boundary.accept(b, off, n);
                lastByte = b[off + n - 1] & 255;
                return n;
            }
            if (n == 0) continue;
            boundary.endFile();
            file.close();
            file = null;
            boolean needsNewline = lastByte != -1 && lastByte != '\n';
            lastByte = -1;
            if (needsNewline) {
                b[off] = '\n';
                return 1;
            }
        }
        return -1;
    }

    private boolean nextFile() throws IOException {
        int flag = input.read();
        if (flag == END) {
            if (files == 0) throw invalid("at least one file is required");
            if (input.read() != -1) throw invalid("unexpected bytes after end marker");
            ended = true;
            return false;
        }
        if (flag != RAW && flag != GZIP) throw invalid("missing or invalid file flag");
        if (++files > MAX_FILES) throw new InputLimitException("upload exceeds " + MAX_FILES + " files");
        long size = 0;
        for (int i = 0; i < 8; i++) {
            int value = input.read();
            if (value < 0) throw invalid("truncated file size");
            if (i == 0 && value >= 128)
                throw new InputLimitException("file exceeds upload size limit");
            size = (size << 8) | value;
        }
        if (size == 0) throw invalid("file length must be positive");
        if (size > maxBytes) throw new InputLimitException("file exceeds upload size limit");
        InputStream frame = new FrameInputStream(input, size);
        file = flag == RAW ? frame : new StrictGzipInputStream(frame);
        boundary = new FastqFileBoundary();
        return true;
    }

    private static IllegalArgumentException invalid(String reason) {
        return new IllegalArgumentException("invalid file upload: " + reason);
    }

    @Override
    public void close() throws IOException {
        if (closed) return;
        closed = true;
        try {
            if (file != null) file.close();
        } finally {
            input.close();
        }
    }

    private static final class FastqFileBoundary {

        private int lineInRecord;
        private boolean blank = true, startedLine, skipLf, hasRecord;

        private void accept(byte[] bytes, int off, int len) {
            for (int i = off; i < off + len; i++) {
                int value = bytes[i] & 255;
                if (skipLf) {
                    skipLf = false;
                    if (value == '\n') continue;
                }
                if (value == '\n' || value == '\r') {
                    finishLine();
                    skipLf = value == '\r';
                } else {
                    startedLine = true;
                    if (lineInRecord == 0 && !Character.isWhitespace(value)) blank = false;
                }
            }
        }

        private void finishLine() {
            if (lineInRecord != 0 || !blank) {
                lineInRecord = (lineInRecord + 1) % 4;
                if (lineInRecord == 0) hasRecord = true;
            }
            blank = true;
            startedLine = false;
        }

        private void endFile() {
            if (startedLine) finishLine();
            if (lineInRecord != 0) throw invalid("truncated FASTQ record at file boundary");
            if (!hasRecord) throw invalid("empty FASTQ file");
        }
    }

    private static final class FrameInputStream extends InputStream {

        private final InputStream input;
        private long remaining;

        private FrameInputStream(InputStream input, long length) {
            this.input = input;
            remaining = length;
        }

        @Override
        public int read() throws IOException {
            if (remaining == 0) return -1;
            int value = input.read();
            if (value < 0) throw invalid("truncated file payload");
            remaining--;
            return value;
        }

        @Override
        public int read(byte[] b, int off, int len) throws IOException {
            Objects.checkFromIndexSize(off, len, b.length);
            if (len == 0) return 0;
            if (remaining == 0) return -1;
            int n = input.read(b, off, (int) Math.min(len, remaining));
            if (n < 0) throw invalid("truncated file payload");
            remaining -= n;
            return n;
        }

        @Override
        public int available() throws IOException {
            return (int) Math.min(remaining, input.available());
        }

        @Override
        public void close() { }
    }
}
