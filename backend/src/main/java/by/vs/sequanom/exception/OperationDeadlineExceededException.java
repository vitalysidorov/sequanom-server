package by.vs.sequanom.exception;

public class OperationDeadlineExceededException extends RuntimeException {
    public OperationDeadlineExceededException() {
        super("operation deadline exceeded");
    }
}
