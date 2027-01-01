package by.vs.sequanom.exception;

public class DatabaseVersionNotReadyException extends RuntimeException {
    public DatabaseVersionNotReadyException(String message) { super(message); }
}
