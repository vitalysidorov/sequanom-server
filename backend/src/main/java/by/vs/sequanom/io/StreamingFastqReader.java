package by.vs.sequanom.io;

import by.vs.sequanom.config.InputLimits;
import by.vs.sequanom.exception.InputLimitException;

import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.util.Iterator;
import java.util.NoSuchElementException;

public final class StreamingFastqReader implements Iterable<StreamingFastqReader.Record> {

    public record Record(String header, String sequence, String quality) { }

    private final BoundedLineReader reader;
    private final InputLimits limits;
    private boolean iteratorCreated;

    public StreamingFastqReader(InputStream input) {
        this(input, InputLimits.defaults());
    }

    public StreamingFastqReader(InputStream input, InputLimits limits) {
        this.limits = limits;
        this.reader = new BoundedLineReader(new LimitedInputStream(input, limits.scanBytes()), StandardCharsets.US_ASCII);
    }

    private static boolean metadataValid(String text) {
        return text.chars().allMatch(c -> c == '\t' || c >= 32 && c <= 126);
    }

    @Override
    public Iterator<Record> iterator() {
        if (iteratorCreated) throw new IllegalStateException("FASTQ stream can be iterated only once");
        iteratorCreated = true;
        return new Iterator<>() {
            private Record next;
            private long recordNumber;

            @Override
            public boolean hasNext() {
                if (next == null) next = readRecord();
                return next != null;
            }

            @Override
            public Record next() {
                if (!hasNext()) throw new NoSuchElementException();
                Record current = next;
                next = null;
                return current;
            }

            private Record readRecord() {
                try {
                    String header = reader.readLine(limits.metadataLength());
                    while (header != null && header.isBlank()) header = reader.readLine(limits.metadataLength());
                    if (header == null) return null;
                    recordNumber++;
                    if (recordNumber > limits.reads())
                        throw new InputLimitException("FASTQ exceeds " + limits.reads() + " records");
                    if (!header.startsWith("@")) throw invalid("header must start with '@'");
                    String sequence = reader.readLine(limits.readLength());
                    String separator = reader.readLine(limits.metadataLength());
                    String quality = reader.readLine(limits.readLength());
                    if (sequence == null || separator == null || quality == null) throw invalid("truncated record");
                    if (!separator.startsWith("+")) throw invalid("separator line must start with '+'");
                    if (header.substring(1).isBlank()) throw invalid("empty read identifier");
                    if (!metadataValid(header) || !metadataValid(separator))
                        throw invalid("invalid metadata character");
                    if (sequence.isEmpty() || sequence.length() != quality.length())
                        throw invalid("empty sequence or sequence/quality length mismatch");
                    if (!sequence.chars().allMatch(c -> c >= 'A' && c <= 'Z' || c >= 'a' && c <= 'z'))
                        throw invalid("invalid sequence character");
                    if (!quality.chars().allMatch(c -> c >= 33 && c <= 126))
                        throw invalid("invalid quality character");
                    return new Record(header.substring(1), sequence, quality);
                } catch (IOException e) {
                    throw new IllegalArgumentException("could not read FASTQ input", e);
                }
            }

            private IllegalArgumentException invalid(String reason) {
                return new IllegalArgumentException("invalid FASTQ record #" + recordNumber + ": " + reason);
            }
        };
    }
}
