package by.vs.sequanom.config;

import org.springframework.beans.factory.annotation.Value;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.stereotype.Component;

@Component
public record InputLimits(
        @Value("${SEQUANOM_LIMIT_SCAN_BYTES:2147483648}") long scanBytes,
        @Value("${SEQUANOM_LIMIT_CATALOG_BYTES:268435456}") long catalogBytes,
        @Value("${SEQUANOM_LIMIT_READS:2000000}") long reads,
        @Value("${SEQUANOM_LIMIT_TARGETS:250000}") long targets,
        @Value("${SEQUANOM_LIMIT_READ_LENGTH:10000}") int readLength,
        @Value("${SEQUANOM_LIMIT_FASTQ_METADATA_LENGTH:8192}") int metadataLength,
        @Value("${SEQUANOM_LIMIT_CATALOG_LINE_LENGTH:4096}") int catalogLineLength,
        @Value("${SEQUANOM_LIMIT_CONCURRENT_SCANS:4}") int concurrentScans,
        @Value("${SEQUANOM_LIMIT_PRINCIPAL_SCANS:2}") int principalScans,
        @Value("${SEQUANOM_LIMIT_SCAN_SECONDS:900}") long scanSeconds,
        @Value("${SEQUANOM_LIMIT_UPLOAD_IDLE_SECONDS:30}") int uploadIdleSeconds,
        @Value("${SEQUANOM_LIMIT_BUCKET_MEMBERS:4096}") int bucketMembers,
        @Value("${SEQUANOM_LIMIT_BATCH_CANDIDATES:100000}") int batchCandidates,
        @Value("${SEQUANOM_LIMIT_TOTAL_CANDIDATES:20000000}") long totalCandidates,
        @Value("${SEQUANOM_LIMIT_EVIDENCE:50000}") int evidence) {

    @Autowired
    public InputLimits {
        if (scanBytes < 1 || catalogBytes < 1 || reads < 1 || targets < 1 || readLength < 1 ||
                metadataLength < 1 || catalogLineLength < 1 || concurrentScans < 1 ||
                principalScans < 1 || principalScans > 100 || scanSeconds < 1 || scanSeconds > 86400 ||
                uploadIdleSeconds < 1 || uploadIdleSeconds > 600 || bucketMembers < 1 || bucketMembers > 4096 ||
                batchCandidates < 1 || batchCandidates > 100000 || totalCandidates < 1 ||
                evidence < 1 || evidence > 50000)
            throw new IllegalArgumentException("all input limits must be positive");
    }

    public InputLimits(long scanBytes, long catalogBytes, long reads, long targets, int readLength,
                       int metadataLength, int catalogLineLength, int concurrentScans) {
        this(scanBytes, catalogBytes, reads, targets, readLength, metadataLength, catalogLineLength,
                concurrentScans, 2, 900, 30, 4096, 100000, 20000000L, 50000);
    }

    public static InputLimits defaults() {
        return new InputLimits(2147483648L, 268435456L, 2000000L, 250000L, 10000, 8192, 4096, 4);
    }
}
