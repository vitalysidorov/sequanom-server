package by.vs.sequanom.exception;

import by.vs.sequanom.dto.ApiError;
import jakarta.servlet.http.HttpServletRequest;
import org.junit.jupiter.api.BeforeEach;
import org.springframework.web.method.annotation.MethodArgumentTypeMismatchException;
import ch.qos.logback.classic.Logger;
import ch.qos.logback.core.read.ListAppender;
import ch.qos.logback.classic.spi.ILoggingEvent;
import org.slf4j.LoggerFactory;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.mockito.Mock;
import org.mockito.junit.jupiter.MockitoExtension;
import org.springframework.data.redis.RedisConnectionFailureException;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.MissingServletRequestParameterException;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.Mockito.when;

@ExtendWith(MockitoExtension.class)
class GlobalExceptionHandlerTest {

    @Mock
    private HttpServletRequest request;

    private GlobalExceptionHandler handler;

    @BeforeEach
    void setUp() {
        handler = new GlobalExceptionHandler();
        when(request.getRequestURI()).thenReturn("/api/v1/variants/screen");
    }

    @Test
    void illegalArgument_returns_400() {
        ResponseEntity<ApiError> resp = handler.handleBadRequest(
                new IllegalArgumentException("bad slot"), request);

        assertEquals(HttpStatus.BAD_REQUEST, resp.getStatusCode());
        assertNotNull(resp.getBody());
        assertEquals(400, resp.getBody().status());
        assertEquals("bad slot", resp.getBody().message());
        assertEquals("/api/v1/variants/screen", resp.getBody().path());
    }

    @Test
    void missingParam_returns_400() {
        ResponseEntity<ApiError> resp = handler.handleMissingParam(
                new MissingServletRequestParameterException("requiredParam", "String"), request);

        assertEquals(HttpStatus.BAD_REQUEST, resp.getStatusCode());
        assertTrue(resp.getBody().message().contains("requiredParam"));
    }

    @Test
    void databaseVersionInUse_returns_409() {
        ResponseEntity<ApiError> resp = handler.handleConflict(
                new DatabaseVersionInUseException("database version in use"), request);

        assertEquals(HttpStatus.CONFLICT, resp.getStatusCode());
        assertEquals(409, resp.getBody().status());
    }

    @Test
    void redisDown_returns_503() {
        ResponseEntity<ApiError> resp = handler.handleRedisDown(
                new RedisConnectionFailureException("connection refused"), request);

        assertEquals(HttpStatus.SERVICE_UNAVAILABLE, resp.getStatusCode());
        assertEquals(503, resp.getBody().status());
    }

    @Test
    void injectedParameterNeverAppearsInLogOrResponse() {
        Logger logger = (Logger) LoggerFactory.getLogger(GlobalExceptionHandler.class);
        var capture = new ListAppender<ILoggingEvent>();
        capture.start();
        logger.addAppender(capture);
        try {
            var error = new MethodArgumentTypeMismatchException("invalid\nAUDIT_MARKER", Boolean.class, "usePresence", null, new IllegalArgumentException("invalid"));
            var response = handler.handleTypeMismatch(error, request);
            assertEquals(400, response.getStatusCode().value());
            assertFalse(response.getBody().message().contains("AUDIT_MARKER"));
            assertFalse(capture.list.stream().anyMatch(event -> event.getFormattedMessage().contains("AUDIT_MARKER")));
        } finally {
            logger.detachAppender(capture);
            capture.stop();
        }
    }

    @Test
    void generic_returns_500() {
        ResponseEntity<ApiError> resp = handler.handleGeneral(
                new RuntimeException("boom"), request);

        assertEquals(HttpStatus.INTERNAL_SERVER_ERROR, resp.getStatusCode());
        assertEquals("internal server error", resp.getBody().message());
    }
}
