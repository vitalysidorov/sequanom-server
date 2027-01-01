package by.vs.sequanom.exception;

public class DatabaseVersionInUseException extends RuntimeException {
    public DatabaseVersionInUseException(String message) { super(message); }
}
