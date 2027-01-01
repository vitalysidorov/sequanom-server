package by.vs.sequanom.io;

import by.vs.sequanom.exception.OperationDeadlineExceededException;

import java.io.FilterInputStream;
import java.io.InputStream;
import java.io.IOException;
import java.net.SocketTimeoutException;
import java.util.concurrent.TimeUnit;

public final class DeadlineInputStream extends FilterInputStream {

    private final Runnable check;

    public DeadlineInputStream(InputStream input, long seconds) {
        this(input, createCheck(seconds));
    }

    public DeadlineInputStream(InputStream input, Runnable check) {
        super(input);
        this.check = check;
    }

    private static Runnable createCheck(long seconds) {
        long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(seconds);
        return () -> {
            if (System.nanoTime() - deadline >= 0 || Thread.currentThread().isInterrupted())
                throw new OperationDeadlineExceededException();
        };
    }

    @Override
    public int read() throws IOException {
        check.run();
        try {
            int value = in.read();
            check.run();
            return value;
        } catch (IOException e) {
            throwIfSocketTimeout(e);
            throw e;
        }
    }

    @Override
    public int read(byte[] b, int off, int len) throws IOException {
        check.run();
        try {
            int count = in.read(b, off, len);
            check.run();
            return count;
        } catch (IOException e) {
            throwIfSocketTimeout(e);
            throw e;
        }
    }

    private void throwIfSocketTimeout(IOException e) {
        for (Throwable cause = e; cause != null; cause = cause.getCause())
            if (cause instanceof SocketTimeoutException) throw new OperationDeadlineExceededException();
        check.run();
    }
}
