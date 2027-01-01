package by.vs.sequanom.io;

import by.vs.sequanom.exception.InputLimitException;

import java.io.Closeable;
import java.io.IOException;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.nio.charset.CharacterCodingException;
import java.nio.charset.Charset;
import java.nio.charset.CodingErrorAction;

public final class BoundedLineReader implements Closeable {

    private final InputStreamReader reader;
    private final char[] buffer = new char[8192];
    private int current, available;
    private boolean skipLf;

    public BoundedLineReader(InputStream input, Charset charset) {
        reader = new InputStreamReader(input, charset.newDecoder()
                .onMalformedInput(CodingErrorAction.REPORT)
                .onUnmappableCharacter(CodingErrorAction.REPORT));
    }

    public String readLine(int maxLength) throws IOException {
        StringBuilder line = null;
        while (true) {
            if (current == available && !refill()) return line == null ? null : line.toString();
            if (skipLf) {
                skipLf = false;
                if (buffer[current] == '\n') {
                    current++;
                    continue;
                }
            }
            int start = current;
            while (current < available && buffer[current] != '\r' && buffer[current] != '\n') current++;
            int length = current - start;
            if (length > maxLength - (line == null ? 0 : line.length()))
                throw new InputLimitException("input line exceeds " + maxLength + " characters");
            if (current < available) {
                skipLf = buffer[current++] == '\r';
                if (line == null) return new String(buffer, start, length);
                return line.append(buffer, start, length).toString();
            }
            if (line == null) line = new StringBuilder(length);
            line.append(buffer, start, length);
        }
    }

    private boolean refill() throws IOException {
        int n;
        try {
            n = reader.read(buffer);
        } catch (CharacterCodingException e) {
            throw new IllegalArgumentException("invalid input character encoding");
        }
        current = 0;
        available = Math.max(0, n);
        return n > 0;
    }

    @Override
    public void close() throws IOException {
        reader.close();
    }
}
