package by.vs.sequanom.io;

import by.vs.sequanom.exception.InputLimitException;

import java.io.FilterInputStream;
import java.io.IOException;
import java.io.InputStream;
import java.util.Objects;

public final class LimitedInputStream extends FilterInputStream {

    private final long limit;
    private long remaining;

    public LimitedInputStream(InputStream in, long limit) {
        super(in);
        this.limit = limit;
        this.remaining = limit;
    }

    @Override
    public int read() throws IOException {
        int value = in.read();
        if (value >= 0) consume(1);
        return value;
    }

    @Override
    public int read(byte[] b, int off, int len) throws IOException {
        Objects.checkFromIndexSize(off, len, b.length);
        if (len == 0) return 0;
        int n = in.read(b, off, remaining < len ? (int) remaining + 1 : len);
        if (n > 0) consume(n);
        return n;
    }

    @Override
    public long skip(long n) throws IOException {
        if (n <= 0) return 0;
        long skipped = in.skip(Math.min(n, remaining));
        consume(skipped);
        if (skipped < n && remaining == 0 && read() != -1) throw exceeded();
        return skipped;
    }

    @Override
    public int available() throws IOException {
        return (int) Math.min(remaining, in.available());
    }

    @Override
    public boolean markSupported() {
        return false;
    }

    @Override
    public synchronized void mark(int readlimit) { }

    @Override
    public synchronized void reset() throws IOException {
        throw new IOException("mark/reset not supported");
    }

    private void consume(long n) {
        if (n > remaining) throw exceeded();
        remaining -= n;
    }

    private InputLimitException exceeded() {
        return new InputLimitException("request body exceeds " + limit + " bytes");
    }
}
