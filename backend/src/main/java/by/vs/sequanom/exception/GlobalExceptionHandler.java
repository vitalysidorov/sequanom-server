package by.vs.sequanom.exception;

import by.vs.sequanom.dto.ApiError;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.validation.ConstraintViolationException;
import lombok.extern.slf4j.Slf4j;
import org.springframework.data.redis.RedisConnectionFailureException;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.validation.BindException;
import org.springframework.validation.FieldError;
import org.springframework.web.bind.MethodArgumentNotValidException;
import org.springframework.web.bind.MissingServletRequestParameterException;
import org.springframework.web.HttpMediaTypeNotSupportedException;
import org.springframework.web.bind.annotation.ExceptionHandler;
import org.springframework.web.bind.annotation.RestControllerAdvice;
import org.springframework.web.context.request.async.AsyncRequestTimeoutException;
import org.springframework.web.method.annotation.MethodArgumentTypeMismatchException;

import io.lettuce.core.RedisCommandTimeoutException;
import org.springframework.web.servlet.resource.NoResourceFoundException;

import java.net.SocketTimeoutException;
import java.util.concurrent.TimeoutException;
import java.util.stream.Collectors;

@Slf4j
@RestControllerAdvice
public class GlobalExceptionHandler {

    @ExceptionHandler(InputLimitException.class)
    public ResponseEntity<ApiError> handleLimit(InputLimitException ex, HttpServletRequest request) {
        return build(HttpStatus.PAYLOAD_TOO_LARGE, ex.getMessage(), request);
    }

    @ExceptionHandler(CapacityExceededException.class)
    public ResponseEntity<ApiError> handleCapacity(CapacityExceededException ex, HttpServletRequest request) {
        return build(HttpStatus.TOO_MANY_REQUESTS, ex.getMessage(), request);
    }

    @ExceptionHandler(IllegalArgumentException.class)
    public ResponseEntity<ApiError> handleBadRequest(
            IllegalArgumentException ex, HttpServletRequest request) {
        log.warn("invalid request");
        return build(HttpStatus.BAD_REQUEST, ex.getMessage(), request);
    }

    @ExceptionHandler(MissingServletRequestParameterException.class)
    public ResponseEntity<ApiError> handleMissingParam(
            MissingServletRequestParameterException ex, HttpServletRequest request) {
        String msg = "missing required parameter: " + ex.getParameterName();
        log.warn("invalid request parameter");
        return build(HttpStatus.BAD_REQUEST, msg, request);
    }

    @ExceptionHandler(MethodArgumentTypeMismatchException.class)
    public ResponseEntity<ApiError> handleTypeMismatch(
            MethodArgumentTypeMismatchException ex, HttpServletRequest request) {
        String msg = "invalid request parameter";
        log.warn("invalid request parameter");
        return build(HttpStatus.BAD_REQUEST, msg, request);
    }

    @ExceptionHandler(MethodArgumentNotValidException.class)
    public ResponseEntity<ApiError> handleMethodArgumentNotValid(
            MethodArgumentNotValidException ex, HttpServletRequest request) {
        String msg = ex.getBindingResult().getFieldErrors().stream()
                .map(this::formatFieldError)
                .collect(Collectors.joining("; "));
        log.warn("validation failed");
        return build(HttpStatus.BAD_REQUEST, msg.isEmpty() ? "validation failed" : msg, request);
    }

    @ExceptionHandler(BindException.class)
    public ResponseEntity<ApiError> handleBindException(
            BindException ex, HttpServletRequest request) {
        String msg = ex.getFieldErrors().stream()
                .map(this::formatFieldError)
                .collect(Collectors.joining("; "));
        log.warn("binding validation failed");
        return build(HttpStatus.BAD_REQUEST, msg.isEmpty() ? "validation failed" : msg, request);
    }

    @ExceptionHandler(ConstraintViolationException.class)
    public ResponseEntity<ApiError> handleConstraintViolation(
            ConstraintViolationException ex, HttpServletRequest request) {
        String msg = ex.getConstraintViolations().stream()
                .map(v -> v.getPropertyPath() + ": " + v.getMessage())
                .collect(Collectors.joining("; "));
        log.warn("constraint violation");
        return build(HttpStatus.BAD_REQUEST, msg, request);
    }

    @ExceptionHandler({
            ResourceLockedException.class,
            DatabaseVersionInUseException.class,
            DatabaseVersionNotReadyException.class,
            LockOwnershipLostException.class
    })
    public ResponseEntity<ApiError> handleConflict(
            RuntimeException ex, HttpServletRequest request) {
        log.info("conflict type={}", ex.getClass().getSimpleName());
        return build(HttpStatus.CONFLICT, ex.getMessage(), request);
    }

    @ExceptionHandler({
            RedisCommandTimeoutException.class,
            SocketTimeoutException.class,
            TimeoutException.class,
            AsyncRequestTimeoutException.class,
            OperationDeadlineExceededException.class
    })
    public ResponseEntity<ApiError> handleTimeout(
            Exception ex, HttpServletRequest request) {
        log.warn("request timeout type={}", ex.getClass().getSimpleName());
        return build(HttpStatus.GATEWAY_TIMEOUT,
                "request timed out. try a smaller file or retry later.", request);
    }

    @ExceptionHandler(RedisConnectionFailureException.class)
    public ResponseEntity<ApiError> handleRedisDown(
            RedisConnectionFailureException ex, HttpServletRequest request) {
        log.error("redis unavailable");
        return build(HttpStatus.SERVICE_UNAVAILABLE,
                "redis temporarily unavailable", request);
    }

    @ExceptionHandler(HttpMediaTypeNotSupportedException.class)
    public ResponseEntity<ApiError> handleMediaType(HttpMediaTypeNotSupportedException ex, HttpServletRequest request) {
        return build(HttpStatus.UNSUPPORTED_MEDIA_TYPE, "application/octet-stream required", request);
    }

    @ExceptionHandler(NoResourceFoundException.class)
    public ResponseEntity<ApiError> handleNotFound(
            NoResourceFoundException ex, HttpServletRequest request) {
        log.debug("not found");
        return build(HttpStatus.NOT_FOUND, "not found", request);
    }

    @ExceptionHandler(Exception.class)
    public ResponseEntity<ApiError> handleGeneral(
            Exception ex, HttpServletRequest request) {
        log.error("unhandled error type={}", ex.getClass().getSimpleName());
        return build(HttpStatus.INTERNAL_SERVER_ERROR,
                "internal server error", request);
    }

    private static String boundedMessage(String value) {
        if (value == null) return "invalid request";
        StringBuilder safe = new StringBuilder();
        value.codePoints().limit(256).forEach(c -> safe.appendCodePoint(Character.isISOControl(c) || Character.getType(c) == Character.FORMAT ? '?' : c));
        return safe.toString();
    }

    private String formatFieldError(FieldError fe) {
        return fe.getField() + ": " + fe.getDefaultMessage();
    }

    private ResponseEntity<ApiError> build(HttpStatus status, String message,
                                           HttpServletRequest request) {
        return ResponseEntity.status(status).body(
                ApiError.of(
                        status.value(),
                        status.getReasonPhrase(),
                        boundedMessage(message),
                        boundedMessage(request.getRequestURI())
                )
        );
    }
}
