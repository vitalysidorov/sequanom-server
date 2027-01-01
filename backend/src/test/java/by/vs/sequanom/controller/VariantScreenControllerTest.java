package by.vs.sequanom.controller;

import by.vs.sequanom.exception.GlobalExceptionHandler;
import by.vs.sequanom.config.InputLimits;
import by.vs.sequanom.exception.InputLimitException;
import by.vs.sequanom.exception.CapacityExceededException;
import by.vs.sequanom.service.VariantScreenService;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.http.MediaType;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.test.web.servlet.setup.MockMvcBuilders;

import java.io.InputStream;
import java.io.ByteArrayOutputStream;
import java.io.DataOutputStream;
import java.nio.charset.StandardCharsets;

import static org.junit.jupiter.api.Assertions.assertArrayEquals;
import java.util.List;

import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.*;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.*;

class VariantScreenControllerTest {

    private VariantScreenService service;
    private MockMvc mvc;

    @BeforeEach
    void setUp() {
        service = mock(VariantScreenService.class);
        mvc = MockMvcBuilders.standaloneSetup(new VariantScreenController(service))
                .setControllerAdvice(new GlobalExceptionHandler()).build();
    }

    @Test
    void indexReturnsCatalogWithoutSelector() throws Exception {
        when(service.build(any(InputStream.class))).thenReturn(
                new VariantScreenService.BuildResult("blue", 1, 2, 3, 31, 256, 4, 4, 64, 3, 0.01));
        mvc.perform(post("/api/v1/variants/index").contentType(MediaType.APPLICATION_OCTET_STREAM).content("tsv"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.targets").value(2))
                .andExpect(jsonPath("$.algorithm").doesNotExist());
        verify(service).build(any(InputStream.class));
    }

    @Test
    void screenRetainsPresenceToggleWithoutSelector() throws Exception {
        when(service.scan(any(InputStream.class), anyBoolean())).thenAnswer(invocation ->
                new VariantScreenService.ScreenResult("blue", 1, 2, 3, 3, 1, 1,
                        invocation.getArgument(1), 64, 3, "v3", 5, 3, 25, 128, 4, "research", List.of()));
        mvc.perform(post("/api/v1/variants/screen").contentType(MediaType.APPLICATION_OCTET_STREAM).content("fastq"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.bucketPrecheckEnabled").value(true))
                .andExpect(jsonPath("$.algorithm").doesNotExist());
        mvc.perform(post("/api/v1/variants/screen").param("usePresence", "false")
                        .contentType(MediaType.APPLICATION_OCTET_STREAM).content("fastq"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.bucketPrecheckEnabled").value(false))
                .andExpect(jsonPath("$.algorithm").doesNotExist());
        verify(service).scan(any(InputStream.class), eq(true));
        verify(service).scan(any(InputStream.class), eq(false));
    }

    @Test
    void screenFilesPassesDecodedFastqToExistingScanAndRejectsBadFraming() throws Exception {
        byte[] fastq = "@r\nA\n+\nI".getBytes(StandardCharsets.US_ASCII);
        var bytes = new ByteArrayOutputStream();
        try (var out = new DataOutputStream(bytes)) {
            out.writeBytes("SQF1");
            out.writeByte(0);
            out.writeLong(fastq.length);
            out.write(fastq);
            out.writeByte(255);
        }
        when(service.scan(any(InputStream.class), anyBoolean())).thenAnswer(invocation -> {
            InputStream input = invocation.getArgument(0);
            assertArrayEquals("@r\nA\n+\nI\n".getBytes(StandardCharsets.US_ASCII), input.readAllBytes());
            return new VariantScreenService.ScreenResult("blue", 1, 2, 1, 0, 0, 0,
                    invocation.getArgument(1), 64, 3, "v3", 5, 3, 25, 128, 4, "research", List.of());
        });
        mvc.perform(post("/api/v1/variants/screen-files?usePresence=false")
                        .contentType(MediaType.APPLICATION_OCTET_STREAM).content(bytes.toByteArray()))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.readsProcessed").value(1))
                .andExpect(jsonPath("$.bucketPrecheckEnabled").value(false));
        mvc.perform(post("/api/v1/variants/screen-files")
                        .contentType(MediaType.APPLICATION_OCTET_STREAM).content("bad"))
                .andExpect(status().isBadRequest());
        verify(service).scan(any(InputStream.class), eq(false));
    }

    @Test
    void rejectsDeclaredOversizeAndEncodedBodiesBeforeProcessing() throws Exception {
        mvc = MockMvcBuilders.standaloneSetup(new VariantScreenController(service,
                        new InputLimits(4, 4, 1, 1, 10, 10, 10, 1)))
                .setControllerAdvice(new GlobalExceptionHandler()).build();
        for (String endpoint : List.of("index", "screen", "screen-files")) {
            mvc.perform(post("/api/v1/variants/" + endpoint).contentType(MediaType.APPLICATION_OCTET_STREAM)
                            .content("12345")).andExpect(status().isPayloadTooLarge());
            mvc.perform(post("/api/v1/variants/" + endpoint).contentType(MediaType.APPLICATION_OCTET_STREAM)
                            .header("Content-Encoding", "gzip").content("123"))
                    .andExpect(status().isBadRequest());
        }
        verifyNoInteractions(service);
    }

    @Test
    void reportsStreamAndCapacityLimits() throws Exception {
        when(service.scan(any(InputStream.class), anyBoolean()))
                .thenThrow(new InputLimitException("request body too large"))
                .thenThrow(new CapacityExceededException("too many scans"));
        mvc.perform(post("/api/v1/variants/screen").contentType(MediaType.APPLICATION_OCTET_STREAM)
                        .content("fastq")).andExpect(status().isPayloadTooLarge());
        mvc.perform(post("/api/v1/variants/screen").contentType(MediaType.APPLICATION_OCTET_STREAM)
                        .content("fastq")).andExpect(status().isTooManyRequests());
    }

    @Test
    void removedSelectorAndUnexpectedParametersAreRejectedBeforeProcessing() throws Exception {
        for (String endpoint : List.of("index", "screen", "screen-files")) {
            for (String parameter : List.of("algorithm", "unexpected")) {
                mvc.perform(post("/api/v1/variants/" + endpoint).param(parameter, "sequanom")
                                .contentType(MediaType.APPLICATION_OCTET_STREAM).content("input"))
                        .andExpect(status().isBadRequest());
            }
        }
        verifyNoInteractions(service);
    }
}
